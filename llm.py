"""Chat orchestration.

Provider order: Anthropic (ANTHROPIC_API_KEY) -> Gemini (GEMINI_API_KEY) -> offline analyst (no key).
All providers use the SAME tools (tools.py), so answers are grounded in live app data. If a provider call fails,
the chat degrades to the offline analyst and says so - it never fabricates an answer.
"""
import json
import os
import re
import time
import urllib.error
import urllib.request

import offline
import tools

ANTHROPIC_URL = os.environ.get("ANTHROPIC_BASE_URL", "https://api.anthropic.com") + "/v1/messages"
GEMINI_BASE = os.environ.get("GEMINI_BASE_URL", "https://generativelanguage.googleapis.com")
MAX_STEPS = 8


def load_env():
    p = os.path.join(os.path.dirname(os.path.abspath(__file__)), ".env")
    if os.path.exists(p):
        for line in open(p, encoding="utf8"):
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))


def provider():
    if os.environ.get("GC_FORCE_OFFLINE") == "1":        # demos / UI tests without spending LLM quota
        return "offline"
    if os.environ.get("ANTHROPIC_API_KEY"):
        return "anthropic"
    if os.environ.get("GEMINI_API_KEY"):
        return "gemini"
    return "offline"


_COOL = {}  # model -> unix time until which it is skipped (quota hit / overloaded / retired)


def _post(url, body, headers, timeout=25):
    req = urllib.request.Request(url, data=json.dumps(body).encode("utf8"), headers={"content-type": "application/json", **headers}, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read().decode("utf8"))
    except urllib.error.HTTPError as e:
        raise RuntimeError(f"HTTP {e.code}: {e.read().decode('utf8', 'ignore')[:400]}")


def _trace(name, args, result):
    return {"tool": name, "args": args, "result_preview": tools._short(result, 500), "error": result.get("error") if isinstance(result, dict) else None}


# ------------------------------------------------------------------ Anthropic
def run_anthropic(messages, ctx):
    model = os.environ.get("ANTHROPIC_MODEL", "claude-sonnet-5-5")
    msgs = [{"role": m["role"], "content": m["content"]} for m in messages]
    trace = []
    for _ in range(MAX_STEPS):
        resp = _post(ANTHROPIC_URL, {"model": model, "max_tokens": 900, "temperature": 0.2, "system": tools.system_prompt(ctx["asof"]), "messages": msgs,
                                     "tools": tools.TOOLS},
                     {"x-api-key": os.environ["ANTHROPIC_API_KEY"], "anthropic-version": "2023-06-01"})
        blocks = resp.get("content", [])
        uses = [b for b in blocks if b.get("type") == "tool_use"]
        if resp.get("stop_reason") != "tool_use" or not uses:
            return "".join(b.get("text", "") for b in blocks if b.get("type") == "text").strip(), trace
        msgs.append({"role": "assistant", "content": blocks})
        results = []
        for u in uses:
            res = tools.run_tool(u["name"], u.get("input", {}), ctx)
            trace.append(_trace(u["name"], u.get("input", {}), res))
            results.append({"type": "tool_result", "tool_use_id": u["id"], "content": tools._short(res, 24000), "is_error": bool(isinstance(res, dict) and res.get("error"))})
        msgs.append({"role": "user", "content": results})
    return "I could not finish the analysis within the tool-call budget. Please narrow the question.", trace


# ------------------------------------------------------------------ Gemini
def _gemini_schema(s):
    """Gemini function declarations use an OpenAPI subset: drop additionalProperties."""
    if isinstance(s, dict):
        return {k: _gemini_schema(v) for k, v in s.items() if k != "additionalProperties"}
    return s


def gemini_models():
    """Preferred model first, then aliases/stable fallbacks (free-tier model names get retired; aliases track the current one)."""
    pref = [os.environ.get("GEMINI_MODEL")] if os.environ.get("GEMINI_MODEL") else []
    out = []
    for m in pref + ["gemini-3.5-flash", "gemini-flash-lite-latest", "gemini-flash-latest", "gemini-3.8-flash"]:
        if m and m not in out:
            out.append(m)
    return out


def run_gemini(messages, ctx, model):
    url =f"{GEMINI_BASE}/v1beta/models/{model}:generateContent?key={os.environ['GEMINI_API_KEY']}"
    decls = []
    for t in tools.TOOLS:
        d = {"name": t["name"], "description": t["description"]}
        props = t["input_schema"].get("properties")
        if props:
            d["parameters"] = _gemini_schema(t["input_schema"])
        decls.append(d)
    contents = [{"role": "model" if m["role"] == "assistant" else "user", "parts": [{"text": m["content"]}]} for m in messages]
    trace = []
    for _ in range(MAX_STEPS):
        resp = _post(url, {"systemInstruction": {"parts": [{"text": tools.system_prompt(ctx["asof"])}]}, "contents": contents,
                           "tools": [{"functionDeclarations": decls}],
                           "generationConfig": {"temperature": 0.2, "maxOutputTokens": 900}}, {})
        cand = (resp.get("candidates") or [{}])[0]
        parts = (cand.get("content") or {}).get("parts", [])
        calls = [p["functionCall"] for p in parts if "functionCall" in p]
        if not calls:
            return "".join(p.get("text", "") for p in parts).strip(), trace
        contents.append({"role": "model", "parts": parts})
        out = []
        for c in calls:
            res = tools.run_tool(c["name"], c.get("args", {}), ctx)
            trace.append(_trace(c["name"], c.get("args", {}), res))
            s = json.dumps(res, default=str)
            payload = json.loads(s) if len(s) <= 24000 else {"truncated_preview": s[:20000]}
            out.append({"functionResponse": {"name": c["name"], "response": {"result": payload}}})
        contents.append({"role": "user", "parts": out})
    return "I could not finish the analysis within the tool-call budget. Please narrow the question.", trace


# ------------------------------------------------------------------ follow-up suggestions
def suggest_followups(reply, trace, proposals):
    """Context-aware next questions (shown as chips). Heuristic on the tools used and campaigns mentioned - no extra model call."""
    import db
    low = (reply or "").lower()
    used = [t.get("tool") for t in trace]
    try:
        con = db.connect()
        names = [r["campaign_name"] for r in db.rows(con, "SELECT campaign_name FROM campaigns ORDER BY campaign_id")]
        con.close()
    except Exception:
        names = []
    mentioned = [n for n in names if n.lower() in low]
    out = []
    if any(w in low for w in ("can't answer", "cannot answer", "data can't", "not in the dataset", "no data on")):
        out.append("What can the data show instead?")
    if proposals:
        out.append("What else should we do about it?")
    if "diagnose_campaign" in used and mentioned:
        n = mentioned[0]
        out += [f"What should we do about {n}?", f"Pause {n}" if ("stop" in low or "cut" in low) else f"Compare {n} with the best channel"]
    elif "get_recommendations" in used:
        out += ["Create a task for the top action", "What if we move 20k from the weakest to the strongest channel?"]
    elif "simulate_reallocation" in used:
        out += ["Create a task to make this budget move", "Which channel has the most headroom?"]
    elif "get_overview" in used:
        out += ["Where is the biggest bottleneck?", "Which channels should we scale or stop?"]
    elif mentioned:
        out += [f"Why is {mentioned[0]} performing like this?", f"What should we do about {mentioned[0]}?"]
    out += ["How are we doing vs targets?", "Which channels should we scale or stop?"]
    seen, res = set(), []
    for q in out:
        if q not in seen:
            seen.add(q); res.append(q)
    return res[:3]


# ------------------------------------------------------------------ grounding check
_DATE = re.compile(r"\b\d{4}-\d{2}-\d{2}\b|\b20\d\d\b")
_NUM = re.compile(r"(?<![\w.])(\d[\d,]*(?:\.\d+)?)(\s?%|\s?k\b|\s?x\b)?", re.I)


def check_numbers(reply, evidence):
    """Return figures in the reply that do not appear in any tool output (derived or unverified). Soft check, shown to the user."""
    ev = set()
    for blob in evidence:
        for m in re.finditer(r"-?\d+(?:\.\d+)?", blob):
            ev.add(float(m.group()))
    if not ev:
        return []
    text = _DATE.sub(" ", reply or "")
    bad = []
    for m in _NUM.finditer(text):
        raw, suffix = m.group(1), (m.group(2) or "").strip().lower()
        if suffix in ("k", "x"):
            continue
        try:
            x = float(raw.replace(",", ""))
        except ValueError:
            continue
        pct = suffix == "%"
        if not pct and "." not in raw and x < 100:
            continue                                   # small counts / list numbers
        tol = max(0.51, abs(x) * 0.0006)
        ok = any(abs(e - x) <= tol for e in ev)
        if not ok and pct:
            ok = any(abs(e * 100 - x) <= 0.6 for e in ev)
        if not ok and not pct:
            ok = any(abs(e - x / 100) <= 0.006 for e in ev) and False
        if not ok and raw not in bad:
            bad.append(raw + ("%" if pct else ""))
    return bad[:8]


# ------------------------------------------------------------------ entry point
def chat(messages, asof):
    ctx = {"asof": asof, "proposals": []}
    mode, note, model_used = provider(), None, None
    reply, trace = None, []
    if mode == "anthropic":
        try:
            reply, trace = run_anthropic(messages, ctx)
        except Exception as e:
            note = f"Anthropic call failed ({e}); answered by the offline analyst instead."
    elif mode == "gemini":
        errors = []
        t_start = time.time()
        budget = float(os.environ.get("CHAT_BUDGET_S", "45" if os.environ.get("VERCEL") else "120"))   # serverless functions have a hard time limit
        for mdl in gemini_models():
            if time.time() - t_start > budget:
                errors.append("time budget exhausted")
                break
            if _COOL.get(mdl, 0) > time.time():
                errors.append(f"{mdl}: cooling down after a recent failure")
                continue
            for attempt in (1, 2):                      # one quick retry on a transient 503, then move to the next model
                try:
                    ctx["proposals"] = []
                    reply, trace = run_gemini(messages, ctx, mdl)
                    model_used = mdl
                    break
                except Exception as e:
                    s = str(e)
                    errors.append(f"{mdl}: {s[:140]}")
                    if attempt == 1 and "503" in s:
                        time.sleep(1)
                        continue
                    # remember failures so the next question does not wait on a dead/limited model again
                    _COOL[mdl] = time.time() + (3600 if "404" in s else 90 if "429" in s else 60)
                    break
            if reply is not None:
                break
        if reply is None:
            note = "Gemini call failed on all models (" + " | ".join(errors) + "); answered by the offline analyst instead."
    if reply is None:
        ctx["proposals"] = []
        reply, trace = offline.answer(messages, ctx)
        used = "offline"
    else:
        used = mode
    if used == "anthropic":
        model_used = os.environ.get("ANTHROPIC_MODEL", "claude-sonnet-5-5")
    unverified = check_numbers(reply, ctx.get("evidence", [])) if used != "offline" else []
    return {"reply": reply, "mode": used, "model": model_used, "note": note, "tool_trace": trace, "proposals": ctx["proposals"], "unverified_numbers": unverified, "followups": suggest_followups(reply, trace, ctx["proposals"]), "asof": asof}
