"""CampusFest Growth Center - dependency-free server (gc_server.py; not named server.py so Vercel does not mistake it for the app entry) (Python 3.9+ standard library only).

Run:  python server.py            -> http://localhost:8000
Env:  PORT, ANTHROPIC_API_KEY / GEMINI_API_KEY (optional, see .env.example)
"""
import json
import mimetypes
import os
import re
import sys
import traceback
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

import analytics as A
import db
import llm
import store
import tools

STATIC = os.path.join(os.path.dirname(os.path.abspath(__file__)), "public")
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


class ApiError(Exception):
    def __init__(self, msg, code=400):
        super().__init__(msg)
        self.code = code


def need(body, *keys):
    for k in keys:
        if body.get(k) in (None, ""):
            raise ApiError(f"'{k}' is required")


def num(v, name, lo=None, hi=None):
    try:
        x = float(v)
    except (TypeError, ValueError):
        raise ApiError(f"'{name}' must be a number")
    if lo is not None and x < lo:
        raise ApiError(f"'{name}' must be >= {lo}")
    if hi is not None and x > hi:
        raise ApiError(f"'{name}' must be <= {hi}")
    return x


def date_arg(v, name):
    if not isinstance(v, str) or not DATE_RE.match(v):
        raise ApiError(f"'{name}' must be YYYY-MM-DD")
    try:
        datetime.strptime(v, "%Y-%m-%d")
    except ValueError:
        raise ApiError(f"'{name}' is not a valid date")
    return v


# ----------------------------------------------------------------------------- handlers
def h_meta(con, q, body):
    b = A.bounds(con)
    return {"bounds": b, "default_asof": A.clamp_asof(con, None), "campaigns": db.rows(con, "SELECT campaign_id, campaign_name, channel, owner_id, owner_name, status, budget_inr FROM campaigns ORDER BY campaign_id"),
            "owners": db.rows(con, "SELECT * FROM owners ORDER BY owner_id"), "llm_mode": llm.provider(),
            "settings": {r["key"]: r["value"] for r in db.rows(con, "SELECT * FROM settings")}}


def asof_of(con, q):
    return A.clamp_asof(con, (q.get("asof") or [None])[0])


def h_overview(con, q, body):
    return A.overview(con, asof_of(con, q))


def h_campaigns(con, q, body):
    a = asof_of(con, q)
    return {"asof": a, "campaigns": A.campaign_metrics(con, a), "event_started": A.event_started(con, a)}


def h_weekly(con, q, body):
    cid = (q.get("campaign_id") or [None])[0]
    return A.weekly_registrations(con, asof_of(con, q), cid)


def h_recs(con, q, body):
    return A.recommendations(con, asof_of(con, q))


def h_simulate(con, q, body):
    preset = body.get("preset")
    spend = body.get("spend_by_campaign") or {}
    if preset in ("base", "stretch"):
        col = "base_spend" if preset == "base" else "stretch_spend"
        spend = {r["campaign_id"]: r[col] for r in db.rows(con, f"SELECT campaign_id, {col} FROM plan_channels")}
    spend = {k: num(v, f"spend {k}", 0, 5_000_000) for k, v in spend.items()}
    scenario = body.get("scenario") or preset or "last_year"
    if scenario not in ("last_year", "base", "stretch"):
        raise ApiError("scenario must be last_year, base or stretch")
    return A.simulate(con, spend, scenario)


def h_patch_campaign(con, q, body, cid):
    c = db.one(con, "SELECT * FROM campaigns WHERE campaign_id=?", (cid,))
    if not c:
        raise ApiError("campaign not found", 404)
    sets, args = [], []
    if "status" in body:
        if body["status"] not in ("active", "paused", "stopped"):
            raise ApiError("status must be active, paused or stopped")
        sets.append("status=?"); args.append(body["status"])
    if "budget_inr" in body:
        sets.append("budget_inr=?"); args.append(num(body["budget_inr"], "budget_inr", 0, 5_000_000))
    if "owner_id" in body:
        o = db.one(con, "SELECT * FROM owners WHERE owner_id=?", (body["owner_id"],))
        if not o:
            raise ApiError("unknown owner_id")
        sets += ["owner_id=?", "owner_name=?"]; args += [o["owner_id"], o["owner_name"]]
    if not sets:
        raise ApiError("nothing to update")
    con.execute(f"UPDATE campaigns SET {', '.join(sets)} WHERE campaign_id=?", args + [cid])
    db.audit(con, "ai-confirmed" if body.get("via") == "ai" else "user", "campaign_update", f"{cid}: { {k: v for k, v in body.items() if k != 'via'} }")
    return db.one(con, "SELECT * FROM campaigns WHERE campaign_id=?", (cid,))


def h_threshold(con, q, body, cid):
    r = db.one(con, "SELECT * FROM rules WHERE campaign_id=?", (cid,))
    if not r:
        raise ApiError("rule not found", 404)
    new = {k: num(body.get(k, r[k]), k, 0, 10_000_000) for k in ("scale_max", "stop_min", "showup_min", "optout_max")}
    if new["scale_max"] >= new["stop_min"]:
        raise ApiError("scale_max must be below stop_min")
    con.execute("UPDATE rules SET scale_max=?, stop_min=?, showup_min=?, optout_max=? WHERE campaign_id=?",
                (new["scale_max"], new["stop_min"], new["showup_min"], new["optout_max"], cid))
    db.audit(con, "user", "rule_update", f"{cid}: {new}")
    return {"campaign_id": cid, **new}


def h_rules(con, q, body):
    return {"rules": db.rows(con, "SELECT r.*, c.campaign_name FROM rules r JOIN campaigns c USING(campaign_id) ORDER BY campaign_id")}


TASK_STATUS = ("todo", "doing", "done")
TASK_PRIO = ("low", "medium", "high")


def task_fields(con, body, partial=False):
    out = {}
    if "title" in body or not partial:
        need(body, "title"); out["title"] = str(body["title"]).strip()[:200]
    for k in ("description", "evidence"):
        if k in body:
            out[k] = str(body[k] or "")[:2000]
    if "campaign_id" in body:
        cid = body["campaign_id"] or None
        if cid and not db.one(con, "SELECT 1 x FROM campaigns WHERE campaign_id=?", (cid,)):
            raise ApiError("unknown campaign_id")
        out["campaign_id"] = cid
    if "owner_id" in body:
        oid = body["owner_id"] or None
        if oid and not db.one(con, "SELECT 1 x FROM owners WHERE owner_id=?", (oid,)):
            raise ApiError("unknown owner_id")
        out["owner_id"] = oid
    if "due_date" in body:
        out["due_date"] = date_arg(body["due_date"], "due_date") if body["due_date"] else None
    if "priority" in body:
        if body["priority"] not in TASK_PRIO:
            raise ApiError("priority must be low, medium or high")
        out["priority"] = body["priority"]
    if "status" in body:
        if body["status"] not in TASK_STATUS:
            raise ApiError("status must be todo, doing or done")
        out["status"] = body["status"]
    if "source" in body and body["source"] in ("manual", "ai", "rule", "plan"):
        out["source"] = body["source"]
    return out


def h_tasks_list(con, q, body):
    a = asof_of(con, q)
    sql, args = "SELECT t.*, o.owner_name, c.campaign_name FROM tasks t LEFT JOIN owners o ON o.owner_id=t.owner_id LEFT JOIN campaigns c ON c.campaign_id=t.campaign_id WHERE 1=1", []
    for k in ("status", "campaign_id", "owner_id"):
        v = (q.get(k) or [None])[0]
        if v:
            sql += f" AND t.{k}=?"; args.append(v)
    res = db.rows(con, sql + " ORDER BY CASE t.status WHEN 'done' THEN 2 ELSE 1 END, t.due_date", args)
    for t in res:
        t["overdue"] = bool(t["due_date"] and t["due_date"] < a and t["status"] != "done")
    return {"asof": a, "tasks": res}


def h_task_create(con, q, body):
    f = task_fields(con, body)
    f.setdefault("status", "todo"); f.setdefault("priority", "medium"); f.setdefault("source", "manual")
    now = db.now_str(); f["created_at"] = f["updated_at"] = now
    cols = ", ".join(f); ph = ", ".join("?" for _ in f)
    cur = con.execute(f"INSERT INTO tasks({cols}) VALUES ({ph})", list(f.values()))
    db.audit(con, "ai-confirmed" if f.get("source") == "ai" else "user", "task_create", f["title"])
    return db.one(con, "SELECT * FROM tasks WHERE task_id=?", (cur.lastrowid,))


def h_task_patch(con, q, body, tid):
    if not db.one(con, "SELECT 1 x FROM tasks WHERE task_id=?", (tid,)):
        raise ApiError("task not found", 404)
    f = task_fields(con, body, partial=True)
    if not f:
        raise ApiError("nothing to update")
    f["updated_at"] = db.now_str()
    con.execute(f"UPDATE tasks SET {', '.join(k + '=?' for k in f)} WHERE task_id=?", list(f.values()) + [tid])
    db.audit(con, "ai-confirmed" if body.get("via") == "ai" else "user", "task_update", f"{tid}: {f}")
    return db.one(con, "SELECT * FROM tasks WHERE task_id=?", (tid,))


def h_task_delete(con, q, body, tid):
    con.execute("DELETE FROM tasks WHERE task_id=?", (tid,))
    db.audit(con, "user", "task_delete", str(tid))
    return {"deleted": tid}


# ---- data editing: every change flows straight into the analytics --------------------------------
def h_add_spend(con, q, body):
    need(body, "campaign_id", "date")
    cid = body["campaign_id"]
    if not db.one(con, "SELECT 1 x FROM campaigns WHERE campaign_id=?", (cid,)):
        raise ApiError("unknown campaign_id")
    d = date_arg(body["date"], "date")
    vals = {k: num(body.get(k, 0), k, -5_000_000 if k == "marketing_spend_inr" else 0, 100_000_000) for k in
            ("marketing_spend_inr", "impressions", "clicks", "reported_reach", "landing_page_sessions", "registration_starts")}
    aid = f"AD-USER-{cid}-{db.now_dt().strftime('%Y%m%d%H%M%S%f')}"
    con.execute("INSERT INTO daily_marketing(activity_id,campaign_id,activity_date,impressions,clicks,reported_reach,landing_page_sessions,registration_starts,marketing_spend_inr,platform) VALUES (?,?,?,?,?,?,?,?,?,?)",
                (aid, cid, d, vals["impressions"], vals["clicks"], vals["reported_reach"], vals["landing_page_sessions"], vals["registration_starts"], vals["marketing_spend_inr"], "user entry"))
    db.audit(con, "user", "add_spend", f"{cid} {d} {vals}")
    return {"activity_id": aid}


def h_add_regs(con, q, body):
    need(body, "campaign_id", "count", "date")
    cid = body["campaign_id"]
    c = db.one(con, "SELECT * FROM campaigns WHERE campaign_id=?", (cid,))
    if not c:
        raise ApiError("unknown campaign_id")
    n = int(num(body["count"], "count", 1, 2000)); d = date_arg(body["date"], "date")
    status = body.get("status", "confirmed")
    if status not in ("interested", "confirmed", "waitlisted", "cancelled"):
        raise ApiError("bad status")
    seq = con.execute("SELECT COUNT(*) FROM people WHERE person_id LIKE 'EU%'").fetchone()[0]
    stamp = db.now_dt().strftime("%H%M%S%f")
    for i in range(n):
        pid, rid = f"EU{seq + i + 1:05d}", f"RU{seq + i + 1:05d}"
        con.execute("INSERT INTO people VALUES (?,?,?,?,?,?,?)", (pid, f"Added person {seq + i + 1}", "external", f"{d} 09:00:00", "campaign", cid, c["owner_id"]))
        con.execute("INSERT INTO registrations VALUES (?,?,?,?)", (rid, pid, cid, f"{d} 10:00:00"))
        con.execute("INSERT INTO reg_history VALUES (?,?,?,?,?,?)", (f"RHU{stamp}{i}a", rid, pid, cid, f"{d} 10:00:00", "interested"))
        if status != "interested":
            con.execute("INSERT INTO reg_history VALUES (?,?,?,?,?,?)", (f"RHU{stamp}{i}b", rid, pid, cid, f"{d} 11:00:00", status))
    db.audit(con, "user", "add_registrations", f"{cid} x{n} on {d} as {status}")
    return {"added": n}


def h_add_attendance(con, q, body):
    need(body, "campaign_id", "count")
    cid = body["campaign_id"]
    n = int(num(body["count"], "count", 1, 2000))
    ev = A.event_info(con)
    day = ev["event_starts_at"][:10]
    rows_ = db.rows(con, """WITH latest AS (SELECT registration_id, status FROM (SELECT h.registration_id, h.status, ROW_NUMBER() OVER
                (PARTITION BY h.registration_id ORDER BY h.effective_at DESC, h.history_id DESC) rn FROM reg_history h) WHERE rn=1)
                SELECT r.registration_id, r.person_id FROM registrations r JOIN latest l USING(registration_id) JOIN people p USING(person_id)
                WHERE r.campaign_id=? AND l.status='confirmed' AND p.person_type='external'
                AND r.person_id NOT IN (SELECT person_id FROM checkins WHERE result='admitted') LIMIT ?""", (cid, n))
    stamp = db.now_dt().strftime("%H%M%S%f")
    for i, r in enumerate(rows_):
        con.execute("INSERT INTO checkins VALUES (?,?,?,?,?,?,?,?)", (f"CHKU{stamp}{i}", r["person_id"], r["registration_id"], cid, f"{day} 12:00:00", "admitted", "verified", "scanner"))
    db.audit(con, "user", "add_attendance", f"{cid} x{len(rows_)}")
    return {"added": len(rows_), "requested": n}


def h_add_targets(con, q, body):
    need(body, "effective_date")
    d = date_arg(body["effective_date"], "effective_date")
    cur = A.targets_at(con, d)
    new = {k: num(body.get(k, cur[k]), k, 0, 100_000_000) for k in
           ("identified_external_people_goal", "registration_goal", "unique_external_visitors_goal", "marketing_budget_inr")}
    con.execute("INSERT OR REPLACE INTO targets VALUES (?,?,?,?,?,?)", (f"{d} 09:00:00", new["identified_external_people_goal"], new["registration_goal"],
                new["unique_external_visitors_goal"], new["marketing_budget_inr"], body.get("target_version") or f"Revised {d}"))
    db.audit(con, "user", "add_targets", f"{d}: {new}")
    return {"effective_at": f"{d} 09:00:00", **new}


def h_reset(con, q, body):
    con.close()
    db.reset_db()          # the shared operation log is cleared by the request core (run_route)
    return {"reset": True}


def h_audit(con, q, body):
    return {"log": db.rows(con, "SELECT * FROM audit_log ORDER BY id DESC LIMIT 50")}


def h_quality(con, q, body):
    """Data-quality panel: what is excluded and why."""
    pt = db.rows(con, "SELECT person_type, COUNT(*) n FROM people GROUP BY person_type")
    chk = db.rows(con, "SELECT result, verification, COUNT(*) n FROM checkins GROUP BY result, verification")
    hist = db.rows(con, "SELECT status, COUNT(*) n FROM reg_history GROUP BY status")
    return {"people_by_type": pt, "checkins_by_result": chk, "history_versions_by_status": hist,
            "rules": ["internal/staff/test people are excluded from every metric", "latest registration status on/before the as-of date is used",
                      "only admitted + verified external check-ins count as attendance; people are counted once",
                      "exact repeated IDs (import retries) were de-duplicated at load", "reach and anonymous counts are not unique people"]}


def h_chat(con, q, body):
    msgs = body.get("messages") or []
    if not msgs or msgs[-1].get("role") != "user" or not str(msgs[-1].get("content", "")).strip():
        raise ApiError("messages must end with a non-empty user message")
    msgs = [{"role": "assistant" if m.get("role") == "assistant" else "user", "content": str(m.get("content", ""))[:4000]} for m in msgs[-14:]]
    # Anthropic requires the first message to be 'user'
    while msgs and msgs[0]["role"] != "user":
        msgs.pop(0)
    asof = A.clamp_asof(con, body.get("asof"))
    con.close()  # tools open their own connections
    return llm.chat(msgs, asof)


# ----------------------------------------------------------------------------- routing
ROUTES = [  # (method, regex, handler, mutates_data)
    ("GET", r"^/api/meta$", h_meta, False), ("GET", r"^/api/overview$", h_overview, False), ("GET", r"^/api/campaigns$", h_campaigns, False),
    ("GET", r"^/api/weekly$", h_weekly, False), ("GET", r"^/api/recommendations$", h_recs, False), ("POST", r"^/api/simulate$", h_simulate, False),
    ("PATCH", r"^/api/campaigns/(\w+)$", h_patch_campaign, True), ("GET", r"^/api/rules$", h_rules, False), ("PATCH", r"^/api/rules/(\w+)$", h_threshold, True),
    ("GET", r"^/api/tasks$", h_tasks_list, False), ("POST", r"^/api/tasks$", h_task_create, True), ("PATCH", r"^/api/tasks/(\d+)$", h_task_patch, True),
    ("DELETE", r"^/api/tasks/(\d+)$", h_task_delete, True),
    ("POST", r"^/api/data/spend$", h_add_spend, True), ("POST", r"^/api/data/registrations$", h_add_regs, True), ("POST", r"^/api/data/attendance$", h_add_attendance, True),
    ("POST", r"^/api/data/targets$", h_add_targets, True), ("POST", r"^/api/data/reset$", h_reset, True), ("GET", r"^/api/audit$", h_audit, False),
    ("GET", r"^/api/quality$", h_quality, False), ("POST", r"^/api/chat$", h_chat, False),
]
HANDLERS = {fn.__name__: fn for _, _, fn, _ in ROUTES}


def J(code, obj):
    return code, "application/json; charset=utf-8", json.dumps(obj, default=str).encode("utf8")


def apply_op(con, op):
    """Replay one logged mutation (used when catching up with the shared operation log). Deterministic: the clock is frozen to the op's time."""
    db.set_clock(datetime.fromisoformat(op["ts"]))
    try:
        HANDLERS[op["h"]](con, op.get("q", {}), op.get("body", {}), *op.get("args", []))
    finally:
        db.clear_clock()


def static_response(path):
    rel = "index.html" if path in ("/", "") else path.lstrip("/")
    full = os.path.normpath(os.path.join(STATIC, rel))
    if not full.startswith(STATIC) or not os.path.isfile(full):
        return J(404, {"error": "not found"})
    with open(full, "rb") as f:
        data = f.read()
    ctype = (mimetypes.guess_type(full)[0] or "application/octet-stream") + ("; charset=utf-8" if full.endswith((".html", ".js", ".css")) else "")
    return 200, ctype, data


def run_route(fn, mut, q, body, groups):
    try:
        if not mut:
            try:
                store.sync(apply_op)
            except Exception as e:                 # shared store unreachable: serve the local copy (possibly stale) instead of failing reads
                print(f"[store] sync failed, serving local copy: {e}", file=sys.stderr)
                db.ensure_db()
            con = db.connect()
            try:
                return J(200, fn(con, q, body, *groups))
            finally:
                con.close()
        with store.LOCK:
            try:
                store.sync(apply_op)
            except Exception as e:
                raise ApiError(f"persistence store unavailable ({type(e).__name__}); change not saved", 503)
            ts = db.now_dt()
            db.set_clock(ts)                       # frozen so the logged op replays to identical rows/ids
            con = db.connect()
            tag = None
            try:
                res = fn(con, q, body, *groups)
                if fn is h_reset:
                    store.clear_log()
                    return J(200, res)
                try:
                    tag = store.record(con, {"h": fn.__name__, "q": q, "body": body, "args": list(groups), "ts": ts.isoformat()})
                except Exception as e:             # not persisted -> do not keep the change either
                    raise ApiError(f"persistence store unavailable ({type(e).__name__}); change not saved", 503)
                con.commit()
            finally:
                db.clear_clock()
                try:
                    con.close()
                except Exception:
                    pass
            if tag and tag[0] != tag[1] + 1:       # another instance appended meanwhile -> rebuild to the log's order
                store.rebuild(apply_op)
            return J(200, res)
    except ApiError as e:
        return J(e.code, {"error": str(e)})
    except Exception as e:
        traceback.print_exc()
        return J(500, {"error": f"{type(e).__name__}: {e}"})


def handle_request(method, raw_path, body_bytes=b""):
    """Framework-free core used by both the local HTTP server and the Vercel WSGI entry. Returns (status, content_type, bytes)."""
    u = urlparse(raw_path)
    if not u.path.startswith("/api/"):
        return static_response(u.path) if method == "GET" else J(405, {"error": "method not allowed"})
    q = parse_qs(u.query)
    body = {}
    if method in ("POST", "PATCH"):
        if len(body_bytes) > 2_000_000:
            return J(413, {"error": "body too large"})
        try:
            body = json.loads(body_bytes.decode("utf8")) if body_bytes else {}
        except ValueError:
            return J(400, {"error": "invalid JSON"})
        if not isinstance(body, dict):
            return J(400, {"error": "JSON body must be an object"})
    for m, pat, fn, mut in ROUTES:
        mt = re.match(pat, u.path)
        if m == method and mt:
            return run_route(fn, mut, q, body, mt.groups())
    return J(404, {"error": "no such endpoint"})


class Handler(BaseHTTPRequestHandler):
    server_version = "GrowthCenter/1.0"

    def log_message(self, fmt, *args):
        if os.environ.get("GC_QUIET") != "1":
            sys.stderr.write("%s - %s\n" % (self.address_string(), fmt % args))

    def _dispatch(self, method):
        n = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(n) if (n and method in ("POST", "PATCH")) else b""
        status, ctype, data = handle_request(method, self.path, raw)
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store" if ctype.startswith("application/json") else "no-cache")
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self): self._dispatch("GET")
    def do_POST(self): self._dispatch("POST")
    def do_PATCH(self): self._dispatch("PATCH")
    def do_DELETE(self): self._dispatch("DELETE")


def main():
    llm.load_env()
    db.ensure_db()
    port = int(os.environ.get("PORT", "8000"))
    srv = ThreadingHTTPServer((os.environ.get("HOST", "127.0.0.1"), port), Handler)
    print(f"Growth Center running on http://localhost:{port}  (copilot mode: {llm.provider()})")
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
