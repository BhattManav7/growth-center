"""Offline analyst: used when no LLM API key is configured (or a provider call fails).

It is NOT canned text: it routes the question to the same live-data tools the LLM uses and writes the answer from the
returned numbers. It understands a limited set of intents and says so when it cannot answer.
"""
import re
from datetime import datetime, timedelta

import tools

CAMP = {"ambassador": "C01", "paid": "C02", "social": "C02", "creator": "C03", "college": "C04", "partnership": "C04",
        "referral": "C05", "organic": "C06", "search": "C06", "community": "C07"}
OWNERS = {"meera": "T03", "arjun": "T04", "nisha": "T05", "dev": "T06"}

CANNOT = [
    (["why do people abandon", "why do users", "why are people", "abandon", "friction", "button", "visually", "ux", "page design", "website", "form design", "load time"],
     "The data cannot tell us WHY people drop off or whether the page/form is the cause: there is no web analytics (clicks on fields, scroll, device, speed) behind the numbers. "
     "What it can show is WHERE the funnel leaks (see below). To find the cause, run an A/B test (e.g. 3-field vs 8-field form) and track start->finish."),
    (["sponsor", "sponsorship", "brand deal"], "This workspace holds attendee-acquisition data only; sponsor data is a separate dataset and is not loaded, so I cannot answer sponsor questions."),
    (["mumbai", "venue", "capacity", "city", "which college", "college name"],
     "The data has no city, venue, capacity or college-level fields. Mumbai audience size and venue capacity are ASSUMPTIONS in the Part-1 plan (400k pool, >=2,500 per day), not data."),
    (["weather", "competitor", "ticket price", "revenue", "profit", "sentiment", "demographic", "age ", "gender"],
     "That information is not in the dataset (no pricing, revenue, demographics, sentiment, competitor or weather fields), so I cannot answer it from data."),
    (["next year", "forecast", "predict"], "I can only project this campaign from current confirmed registrations x expected show-up, or run the what-if model. A future-year forecast would be speculation."),
]


def inr(x):
    return "n/a" if x is None else f"INR {x:,.0f}"


def pct(x):
    return "n/a" if x is None else f"{x:.0%}"


def _trace(name, args, res):
    return {"tool": name, "args": args, "result_preview": tools._short(res, 400), "error": res.get("error") if isinstance(res, dict) else None}


class Run:
    def __init__(self, ctx):
        self.ctx, self.trace = ctx, []

    def t(self, name, **args):
        res = tools.run_tool(name, args, self.ctx)
        self.trace.append(_trace(name, args, res))
        return res


def _camps_in(text):
    found = []
    for k, v in CAMP.items():
        if k in text and v not in found:
            found.append(v)
    return found


def _asof_from(text, default):
    m = re.search(r"(20\d\d-\d\d-\d\d)", text)
    if m:
        return m.group(1)
    if "after the event" in text or "final" in text or "end of campaign" in text:
        return "2025-04-20"
    if "before the event" in text or "pre-event" in text:
        return "2025-04-11"
    return default


def _line(c, started):
    su = f", show-up {pct(c['show_up_rate'])}" if started else f", expected show-up {pct(c['expected_showup'])}"
    return (f"{c['campaign_name']}: {c['registered']:,} registered, {c['confirmed']:,} confirmed, "
            f"{'attended' if started else 'projected'} {c['projected_attendees']:,.0f}, spend {inr(c['spend'])}, "
            f"cost/attendee {inr(c['cost_per_attendee'])}{su} -> {c['decision']['label']}")


def answer(messages, ctx):
    r = Run(ctx)
    q = messages[-1]["content"].lower()
    prev = " ".join(m["content"].lower() for m in messages[:-1] if m["role"] == "user")
    last_user = next((m["content"].lower() for m in reversed(messages[:-1]) if m["role"] == "user"), "")
    asof = _asof_from(q, ctx["asof"])
    ctx = dict(ctx, asof=asof); r.ctx = ctx
    camps = _camps_in(q)
    note = "\n\n_Offline analyst mode (no LLM key set): answers are computed from the live data by fixed logic. Add an API key for open-ended questions._"
    has = lambda *ws: any(w in q for w in ws)

    # follow-ups: short message that only names a campaign -> reuse previous topic keywords
    if camps and len(q.split()) <= 7 and not has("cost", "show", "funnel", "task", "recommend", "why", "target"):
        q = q + " " + prev[-120:]

    # 1) things the data cannot answer
    for kws, msg in CANNOT:
        if has(*kws):
            body = msg
            if has("abandon", "friction", "button", "form", "ux", "why"):
                cm = r.t("get_campaign_metrics", asof=asof)["campaigns"]
                rows = sorted([c for c in cm if c["start_to_registration"] is not None], key=lambda c: c["start_to_registration"])
                body += "\n\nWhat the data does show (anonymous form-start events vs registered people - a rough indicator only):\n" + "\n".join(
                    f"- {c['campaign_name']}: {pct(c['start_to_registration'])} of registration starts became registrations" for c in rows)
            return body + note, r.trace

    # 2) task creation (always a draft -> user confirms)
    if has("create task", "add task", "make a task", "new task", "remind", "assign", "create a task", "add a task"):
        title = re.sub(r"^(please\s+)?(create|add|make)( a| an)?( new)? task( to| for| about|:)?\s*", "", messages[-1]["content"].strip(), flags=re.I) or "Follow up"
        title = title[:120][0].upper() + title[1:]
        owner = next((OWNERS[k] for k in OWNERS if k in q), None)
        tcamps = camps or _camps_in(last_user)          # "its audience" -> the campaign discussed in the previous question
        args = {"title": title, "campaign_id": tcamps[0] if tcamps else None, "owner_id": owner, "priority": "high" if has("urgent", "high", "asap") else "medium"}
        evidence = "Requested by the user in chat."
        if tcamps:
            c = r.t("get_campaign_metrics", asof=asof, campaign_id=tcamps[0])["campaigns"][0]
            evidence = f"{c['campaign_name']} is {c['decision']['label']}: " + "; ".join(c["decision"]["reasons"])
        args["rationale"] = evidence
        res = r.t("propose_task", **args)
        p = res["proposal"]
        return (f"I drafted a task - **not saved yet**. Please confirm it in the card below.\n- Title: {p['title']}\n- Campaign: {p['campaign_id'] or 'general'}\n"
                f"- Owner: {p['owner_id'] or 'unassigned'}\n- Due: {p['due_date']} - Priority: {p['priority']}\n- Evidence: {p['evidence']}"), r.trace

    # 3) task list
    if has("task", "overdue", "to-do", "todo") and has("list", "show", "overdue", "open", "pending", "what", "which", "how many"):
        res = r.t("list_tasks", **({"campaign_id": camps[0]} if camps else {}))
        ts = res["tasks"]
        open_ = [t for t in ts if t["status"] != "done"]
        od = [t for t in open_ if t["overdue"]]
        lines = [f"As of {asof}: {len(ts)} tasks, {len(open_)} open, {len(od)} overdue."]
        lines += [f"- {'OVERDUE ' if t['overdue'] else ''}[{t['status']}] {t['title']} - {t['owner_name'] or 'unassigned'}, due {t['due_date']}" for t in (od or open_)[:8]]
        return "\n".join(lines) + note, r.trace

    # 4) what-if reallocation
    m = re.search(r"(?:move|shift|reallocate|transfer)\s+(?:inr\s*|rs\.?\s*|₹\s*)?(\d+(?:\.\d+)?)\s*(k|lakh|l)?\s*(?:from)\s+(.+?)\s+to\s+(.+?)(?:[?.,]|$)", q)
    if m:
        amt = float(m.group(1)) * (1000 if m.group(2) == "k" else 100000 if m.group(2) in ("lakh", "l") else 1)
        src, dst = _camps_in(m.group(3)), _camps_in(m.group(4))
        if src and dst:
            base = r.t("simulate_reallocation", preset="base")
            spend = {c["campaign_id"]: c["spend"] for c in base["channels"]}
            spend[src[0]] -= amt; spend[dst[0]] += amt
            new = r.t("simulate_reallocation", spend_by_campaign=spend, scenario="base")
            names = {c["campaign_id"]: c["campaign"] for c in new["channels"]}
            d = new["total_attendees"] - base["total_attendees"]
            return (f"What-if (Part-1 model, base-plan allocation as baseline): move {inr(amt)} from {names[src[0]]} to {names[dst[0]]}.\n"
                    f"- Baseline: {base['total_attendees']:,} attendees. After move: {new['total_attendees']:,} ({d:+,}).\n"
                    f"- Formula: attendees = last-year attendees x (spend / last-year spend)^exponent. Exponents are ASSUMPTIONS (0.4-0.85), not fitted from data, "
                    f"so treat the change as indicative, not a forecast."), r.trace

    # 5) recommendations
    if has("recommend", "should we", "scale", "stop", "cut", "prioriti", "double down", "what to do", "next step", "reallocat", "where to"):
        rec = r.t("get_recommendations", asof=asof)
        lines = [f"Recommendations as of {asof} (rules from the decision thresholds; event {'started' if rec['event_started'] else 'not started'}):"]
        for x in rec["recommendations"][:7]:
            lines.append(f"- **{x['action']}** - {x['title']}. _Evidence:_ {x['evidence']}")
        lines.append("\nSay 'create task to ...' and I will draft the action for you to confirm.")
        return "\n".join(lines) + note, r.trace

    # 6) diagnose / bottlenecks
    if has("why", "bottleneck", "leak", "underperform", "worst", "problem", "drop", "low", "weak", "bad", "issue"):
        cm = r.t("get_campaign_metrics", asof=asof)["campaigns"]
        ov = r.t("get_overview", asof=asof)
        started = ov["totals"]["event_started"]
        focus = [c for c in cm if c["campaign_id"] in camps] if camps else sorted([c for c in cm if c["cost_per_attendee"]], key=lambda c: -c["cost_per_attendee"])[:3]
        lines = [f"Diagnosis as of {asof}:"] + [f"- {_line(c, started)}" for c in focus]
        if ov["bottleneck"]:
            lines.append("Largest leaks vs the best channel (people lost relative to best-channel conversion):")
            for b in ov["bottleneck"][:3]:
                lines.append(f"- {b['campaign']}, {b['stage']}: {pct(b['rate'])} vs best {pct(b['best_rate'])} -> about {b['people_lost_vs_best']} people")
        lines.append("Caveat: these are associations in the data. The data cannot say why a channel converts worse.")
        return "\n".join(lines) + note, r.trace

    # 7) cost / efficiency
    if has("cost", "cpa", "cheap", "expensive", "efficien", "per attendee", "per registration", "spend", "budget") and not has("target", "goal", "on track", "pace", "behind", "ahead"):
        cm = r.t("get_campaign_metrics", asof=asof)["campaigns"]
        started = event_started = r.t("get_overview", asof=asof)["totals"]["event_started"]
        cm = [c for c in cm if c["cost_per_attendee"] is not None]
        if camps:
            cm = [c for c in cm if c["campaign_id"] in camps]
        cm.sort(key=lambda c: c["cost_per_attendee"])
        lines = [f"Cost per attendee as of {asof} ({'actual attended' if started else 'projected = confirmed x expected show-up'}), cheapest first:"]
        lines += [f"- {c['campaign_name']}: {inr(c['cost_per_attendee'])} (spend {inr(c['spend'])}; cost/registration {inr(c['cost_per_registration'])})" for c in cm]
        return "\n".join(lines) + note, r.trace

    # 8) show-up
    if has("show-up", "show up", "no-show", "turnout", "attendance rate"):
        cm = r.t("get_campaign_metrics", asof=asof)["campaigns"]
        started = r.t("get_overview", asof=asof)["totals"]["event_started"]
        if not started:
            return (f"The event has not started as of {asof}, so there is no actual show-up yet. Expected show-up (from the full run's confirmed->attended rates, an assumption): "
                    + ", ".join(f"{c['campaign_name']} {pct(c['expected_showup'])}" for c in cm)) + note, r.trace
        cm.sort(key=lambda c: -(c["show_up_rate"] or 0))
        return "Show-up (attended / confirmed), external verified, as of " + asof + ":\n" + "\n".join(f"- {c['campaign_name']}: {pct(c['show_up_rate'])}" for c in cm) + note, r.trace

    # 9) targets / pace
    if has("target", "goal", "on track", "pace", "behind", "ahead", "plan"):
        ov = r.t("get_overview", asof=asof)
        lines = [f"Targets vs actuals as of {asof} (target version: {ov['targets']['target_version']}):"]
        for g in ov["goals"]:
            lines.append(f"- {g['label']}: {g['actual']:,.0f} of {g['goal']:,.0f} ({pct(g['pct'])})")
        p = ov["pace"]
        if p["days_to_event"] > 0:
            lines.append(f"- {p['days_to_event']} days to the event; {p['registration_gap']:,.0f} registrations still needed = about {p['required_per_week']} per week.")
        return "\n".join(lines) + note, r.trace

    # 10) single campaign detail, funnel, overview
    if camps or has("funnel", "overview", "summary", "status", "how are we", "conversion", "how many", "how much", "performance"):
        ov = r.t("get_overview", asof=asof)
        cm = r.t("get_campaign_metrics", asof=asof)["campaigns"]
        started = ov["totals"]["event_started"]
        if camps:
            return f"As of {asof}:\n" + "\n".join("- " + _line(c, started) + "\n  Reasons: " + "; ".join(c["decision"]["reasons"]) for c in cm if c["campaign_id"] in camps) + note, r.trace
        t = ov["totals"]
        lines = [f"Funnel as of {asof}: identified {t['identified']:,} -> registered {t['registered']:,} -> confirmed {t['confirmed']:,} -> "
                 f"{'attended' if started else 'projected attendees'} {(t['attended_all_external'] if started else t['projected_total']):,}. Spend {inr(t['spend'])}; "
                 f"cost per attendee {inr(t['cost_per_attendee'])}."]
        lines += ["- " + _line(c, started) for c in sorted(cm, key=lambda c: c['cost_per_attendee'] or 1e9)]
        return "\n".join(lines) + note, r.trace

    return ("I can answer from the live campaign data: overview/funnel, targets vs actuals and pace, cost per attendee, show-up, campaign diagnosis, "
            "scale/change/stop recommendations, what-if budget moves ('move 20k from paid social to referrals'), task lists, and draft tasks ('create task to ...'). "
            "I cannot answer questions the data does not contain (e.g. why users abandon a form, sponsors, Mumbai capacity)." + note), r.trace
