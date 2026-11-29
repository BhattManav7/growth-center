"""Tools the AI copilot can call. Every answer must come from these functions (live data), never from model memory.

The same functions power the dashboard API and the offline analyst, so chat numbers always match the UI.
"""
import json
import re
import sqlite3
from datetime import datetime, timedelta

import analytics as A
import db

MAX_ROWS = 200
READ_TABLES = {"event", "targets", "owners", "campaigns", "daily_marketing", "people", "interactions", "registrations", "reg_history",
               "checkins", "plan_channels", "rules", "settings", "tasks"}

TOOLS = [
    {"name": "get_overview",
     "description": "Funnel (reach->clicks->sessions->starts->identified->registered->confirmed->attended), totals, targets vs actuals in force on the as-of date, pace needed, and the biggest leaks. Start here for any 'how are we doing' question.",
     "input_schema": {"type": "object", "properties": {"asof": {"type": "string", "description": "YYYY-MM-DD, end of day IST. Defaults to the app's current as-of date."}}}},
    {"name": "get_campaign_metrics",
     "description": "Per-campaign funnel, spend, cost per registration/attendee, show-up, opt-out rate, and the traffic-light decision (SCALE/CHANGE/STOP) with reasons. Optionally one campaign_id (C01 Campus Ambassadors, C02 Paid Social, C03 Creator Partners, C04 College Partnerships, C05 Student Referrals, C06 Organic Search, C07 Community Groups).",
     "input_schema": {"type": "object", "properties": {"asof": {"type": "string"}, "campaign_id": {"type": "string"}}}},
    {"name": "get_weekly_registrations",
     "description": "Weekly and cumulative registrations (external people) up to the as-of date, optionally for one campaign, with the registration goal.",
     "input_schema": {"type": "object", "properties": {"asof": {"type": "string"}, "campaign_id": {"type": "string"}}}},
    {"name": "get_recommendations",
     "description": "Rule-based scale / change / stop recommendations from the decision thresholds, plus recovery actions (waitlist/cancellations).",
     "input_schema": {"type": "object", "properties": {"asof": {"type": "string"}}}},
    {"name": "simulate_reallocation",
     "description": "What-if budget model: attendees_c = last_year_attendees * (spend/last_year_spend)^exponent * quality. Give spend_by_campaign in INR (omitted campaigns keep last year's spend) or preset 'base'/'stretch' (the Part-1 plan allocations). scenario sets quality gains and extras (walk-ins, win-back...). Results are ASSUMPTION-driven; say so.",
     "input_schema": {"type": "object", "properties": {"spend_by_campaign": {"type": "object", "additionalProperties": {"type": "number"}},
                                                        "preset": {"type": "string", "enum": ["last_year", "base", "stretch"]},
                                                        "scenario": {"type": "string", "enum": ["last_year", "base", "stretch"]}}}},
    {"name": "list_tasks",
     "description": "Tasks in the execution tracker (status todo/doing/done, owner, campaign, due date). Overdue = due before the as-of date and not done.",
     "input_schema": {"type": "object", "properties": {"status": {"type": "string"}, "campaign_id": {"type": "string"}, "owner_id": {"type": "string"}}}},
    {"name": "query_sql",
     "description": "Read-only SQL (SELECT/WITH, max 200 rows) on the raw tables for questions the other tools cannot answer. REMEMBER the rules: filter people.person_type='external'; use the latest reg_history row per registration on/before the as-of end of day; admitted AND verified check-ins only; count distinct people; apply the as-of cutoff to every date column. Call get_data_dictionary first if unsure about columns.",
     "input_schema": {"type": "object", "properties": {"sql": {"type": "string"}}, "required": ["sql"]}},
    {"name": "get_data_dictionary",
     "description": "Tables, columns, metric definitions and known data limits. Use it to decide whether a question is answerable.",
     "input_schema": {"type": "object", "properties": {}}},
    {"name": "propose_task",
     "description": "Draft a task for the team. It is NOT saved: the user must confirm in the UI. Always include evidence (numbers) in rationale.",
     "input_schema": {"type": "object", "properties": {
         "title": {"type": "string"}, "description": {"type": "string"}, "campaign_id": {"type": "string"},
         "owner_id": {"type": "string", "description": "T03 Meera Iyer, T04 Arjun Verma, T05 Nisha Rao, T06 Dev Malhotra"},
         "due_date": {"type": "string", "description": "YYYY-MM-DD"}, "priority": {"type": "string", "enum": ["low", "medium", "high"]},
         "rationale": {"type": "string"}}, "required": ["title", "rationale"]}},
    {"name": "diagnose_campaign",
     "description": "Structured diagnosis of ONE campaign: every metric vs the portfolio median/best with rank and verdict, a decomposition of the cost-per-attendee gap into acquisition cost vs conversion-to-attendance, recent pace (last 3 vs previous 3 weeks), plus which statements are evidence and which are assumptions. Use for 'why is X performing badly / what is wrong with X / is X worth it'.",
     "input_schema": {"type": "object", "properties": {"asof": {"type": "string"}, "campaign_id": {"type": "string"}}, "required": ["campaign_id"]}},
    {"name": "propose_campaign_change",
     "description": "Draft a change to a campaign (status active/paused/stopped and/or plan budget_inr). NOT applied: the user must confirm in the UI. Include the numbers that justify it in rationale.",
     "input_schema": {"type": "object", "properties": {"campaign_id": {"type": "string"}, "status": {"type": "string", "enum": ["active", "paused", "stopped"]},
                                                        "budget_inr": {"type": "number"}, "rationale": {"type": "string"}}, "required": ["campaign_id", "rationale"]}},
    {"name": "propose_task_update",
     "description": "Draft an update to an existing task (status todo/doing/done, due_date, owner_id, priority). NOT applied until the user confirms.",
     "input_schema": {"type": "object", "properties": {"task_id": {"type": "integer"}, "status": {"type": "string", "enum": ["todo", "doing", "done"]}, "due_date": {"type": "string"},
                                                        "owner_id": {"type": "string"}, "priority": {"type": "string", "enum": ["low", "medium", "high"]}, "rationale": {"type": "string"}},
                      "required": ["task_id", "rationale"]}},
]


def system_prompt(asof):
    return f"""You are the embedded Growth Analyst for CampusFest (a college festival). The user runs the attendee-growth campaign; the goal is people who ACTUALLY attend. As-of date: {asof} (end of day IST). Event days: 12-13 April 2025. Data is synthetic.

ANSWER FORMAT (strict, this is what makes answers useful):
- Line 1: the direct answer in under 25 words, with the key number.
- Then at most 4 bullets of evidence: figure + what it is (e.g. "Paid Social: INR 274 per attendee"). One fact per bullet.
- A table ONLY to compare 3+ channels (max 7 rows, max 5 columns).
- If asked what to do: "Do:" followed by 1-3 numbered actions, each with the metric/threshold to watch or the expected effect.
- Add ONE final line starting "Limits:" only when there is a real caveat (assumption, missing data, correlation, early-stage metric).
- Max ~150 words unless the user asks for detail. No headings, no preamble, no restating the question, no filler. Mark assumptions inline as "(assumption)". Plain numbers: INR 300,000 (never rescale digits).

GROUNDING RULES:
1. Every figure must come from a tool call you made THIS turn (or be a simple calculation from those figures - show it in a few words, e.g. "274 vs 135 = 2.0x"). Never use outside marketing knowledge as if it were data. Call a tool before answering any data question; if unsure which, call get_overview.
2. If the data cannot answer (WHY people abandon a form, UX/website causes, sponsors, Mumbai capacity, causal impact, demographics): say "The data can't answer that" in line 1, say what it CAN show, and suggest one test. Do not speculate.
3. Metric rules: external people only; registration status = latest version on/before the as-of date; attendance = admitted + verified, distinct people; apply the as-of cutoff (no later outcome may appear before its date); spend = net ledger. Reach and anonymous counts are not unique people. Before the event, cost per attendee is a projection (confirmed x expected show-up) and is overstated early because registrations lag spend.
4. Distinguish OFFICIAL targets (identified / registration / unique-visitor goals and the approved budget, versioned by date) from OUR PLAN targets (base 2,500 and stretch 3,000 attendees).
5. Recommend concrete scale / change / stop moves with budget amounts when the data supports it. For 'why is X bad / what is wrong with X' call diagnose_campaign and report: the verdict, the main driver (acquisition cost vs conversion) with its share, and what is EVIDENCE vs ASSUMPTION. To EXECUTE a decision call propose_task, propose_campaign_change (pause/resume/stop or plan budget) or propose_task_update: they only DRAFT; say "I drafted this - confirm it in the card". Never claim anything was created, changed or done.
6. Follow-ups refer to earlier turns, but re-query when data or the as-of date may have changed.

{data_dictionary_text()}"""


def data_dictionary_text():
    return """Campaign ids: C01 Campus Ambassadors, C02 Paid Social, C03 Creator Partners, C04 College Partnerships, C05 Student Referrals, C06 Organic Search, C07 Community Groups. Owners: T03 Meera Iyer, T04 Arjun Verma, T05 Nisha Rao, T06 Dev Malhotra.
Tables: people(person_id, person_type[external|internal|staff|test], first_seen_at, first_touch_source, first_campaign_id), registrations(registration_id, person_id, campaign_id, registered_at), reg_history(registration_id, effective_at, status[interested|confirmed|cancelled|waitlisted]), checkins(event_id, person_id, registration_id, campaign_id, occurred_at, result, verification, source), interactions(person_id, campaign_id, occurred_at, event_type, detail), daily_marketing(campaign_id, activity_date, impressions, clicks, reported_reach, landing_page_sessions, registration_starts, marketing_spend_inr), campaigns, targets(effective_at versions), plan_channels (Part-1 plan assumptions), rules (decision thresholds), tasks.
Known limits: no city/venue/capacity data; no web analytics (clicks, scroll, form fields) so UX causes of drop-off are unknowable; registration_starts are anonymous events, not people; reach overlaps; attribution = first campaign (people) / recorded source (registrations); no sponsor data in this app; ledger spend only (no staff time)."""


# ------------------------------------------------------------------------------ tool execution
def _asof(ctx, args):
    con = db.connect()
    try:
        return A.clamp_asof(con, args.get("asof") or ctx.get("asof"))
    finally:
        con.close()


def _short(obj, n=6000):
    s = json.dumps(obj, default=str)
    return s if len(s) <= n else s[:n] + "...[truncated]"


def _run_tool(name, args, ctx):
    """Execute one tool. ctx: {'asof': str, 'proposals': list}. Returns a JSON-serialisable dict (errors are returned, not raised)."""
    args = args or {}
    try:
        if name == "get_overview":
            con = db.connect()
            try:
                return A.overview(con, _asof(ctx, args))
            finally:
                con.close()
        if name == "get_campaign_metrics":
            con = db.connect()
            try:
                a = _asof(ctx, args)
                res = A.campaign_metrics(con, a, args.get("campaign_id"))
                return {"asof": a, "campaigns": res}
            finally:
                con.close()
        if name == "get_weekly_registrations":
            con = db.connect()
            try:
                return A.weekly_registrations(con, _asof(ctx, args), args.get("campaign_id"))
            finally:
                con.close()
        if name == "get_recommendations":
            con = db.connect()
            try:
                return A.recommendations(con, _asof(ctx, args))
            finally:
                con.close()
        if name == "simulate_reallocation":
            con = db.connect()
            try:
                spend = dict(args.get("spend_by_campaign") or {})
                preset = args.get("preset")
                if preset in ("base", "stretch"):
                    col = "base_spend" if preset == "base" else "stretch_spend"
                    spend = {r["campaign_id"]: r[col] for r in db.rows(con, f"SELECT campaign_id, {col} FROM plan_channels")}
                scenario = args.get("scenario") or preset or "last_year"
                return A.simulate(con, spend, scenario)
            finally:
                con.close()
        if name == "list_tasks":
            con = db.connect()
            try:
                a = _asof(ctx, args)
                q, p = "SELECT t.*, o.owner_name, c.campaign_name FROM tasks t LEFT JOIN owners o ON o.owner_id=t.owner_id LEFT JOIN campaigns c ON c.campaign_id=t.campaign_id WHERE 1=1", []
                for k in ("status", "campaign_id", "owner_id"):
                    if args.get(k):
                        q += f" AND t.{k}=?"; p.append(args[k])
                res = db.rows(con, q + " ORDER BY t.due_date", p)
                for r in res:
                    r["overdue"] = bool(r["due_date"] and r["due_date"] < a and r["status"] != "done")
                return {"asof": a, "tasks": res}
            finally:
                con.close()
        if name == "query_sql":
            return query_sql(args.get("sql", ""))
        if name == "get_data_dictionary":
            con = db.connect()
            try:
                schema = {}
                for t in sorted(READ_TABLES):
                    schema[t] = [r["name"] for r in con.execute(f"PRAGMA table_info({t})").fetchall()]
                return {"tables": schema, "text": data_dictionary_text(), "metric_definitions": A.__doc__}
            finally:
                con.close()
        if name == "propose_task":
            con = db.connect()
            try:
                a = _asof(ctx, args)
                camp = args.get("campaign_id") or None
                owner = args.get("owner_id")
                if not owner and camp:
                    r = db.one(con, "SELECT owner_id FROM campaigns WHERE campaign_id=?", (camp,))
                    owner = r["owner_id"] if r else None
                due = args.get("due_date") or (datetime.strptime(a, "%Y-%m-%d") + timedelta(days=7)).strftime("%Y-%m-%d")
                prop = {"kind": "task", "title": args["title"][:200], "description": args.get("description", ""), "campaign_id": camp, "owner_id": owner,
                        "due_date": due, "priority": args.get("priority", "medium"), "evidence": args.get("rationale", ""), "source": "ai"}
                ctx.setdefault("proposals", []).append(prop)
                return {"status": "pending_user_confirmation", "proposal": prop,
                        "note": "Draft only - NOT saved. The user must confirm it in the chat card."}
            finally:
                con.close()
        if name == "diagnose_campaign":
            con = db.connect()
            try:
                return A.diagnose(con, _asof(ctx, args), args.get("campaign_id"))
            finally:
                con.close()
        if name == "propose_campaign_change":
            con = db.connect()
            try:
                c = db.one(con, "SELECT * FROM campaigns WHERE campaign_id=?", (args.get("campaign_id"),))
                if not c:
                    return {"error": f"unknown campaign_id {args.get('campaign_id')}"}
                changes = {}
                if args.get("status") and args["status"] != c["status"]:
                    if args["status"] not in ("active", "paused", "stopped"):
                        return {"error": "status must be active, paused or stopped"}
                    changes["status"] = args["status"]
                if args.get("budget_inr") is not None and float(args["budget_inr"]) != float(c["budget_inr"] or 0):
                    if float(args["budget_inr"]) < 0:
                        return {"error": "budget_inr must be >= 0"}
                    changes["budget_inr"] = float(args["budget_inr"])
                if not changes:
                    return {"error": "no change: the campaign already has these values"}
                prop = {"kind": "campaign_change", "campaign_id": c["campaign_id"], "campaign_name": c["campaign_name"], "changes": changes,
                        "current": {"status": c["status"], "budget_inr": c["budget_inr"]}, "evidence": args.get("rationale", ""), "source": "ai"}
                ctx.setdefault("proposals", []).append(prop)
                return {"status": "pending_user_confirmation", "proposal": prop, "note": "Draft only - NOT applied. The user must confirm it in the chat card."}
            finally:
                con.close()
        if name == "propose_task_update":
            con = db.connect()
            try:
                t = db.one(con, "SELECT * FROM tasks WHERE task_id=?", (args.get("task_id"),))
                if not t:
                    return {"error": f"unknown task_id {args.get('task_id')}"}
                changes = {k: args[k] for k in ("status", "due_date", "owner_id", "priority") if args.get(k) and args[k] != t[k]}
                if not changes:
                    return {"error": "no change: the task already has these values"}
                prop = {"kind": "task_update", "task_id": t["task_id"], "task_title": t["title"], "changes": changes,
                        "current": {k: t[k] for k in changes}, "evidence": args.get("rationale", ""), "source": "ai"}
                ctx.setdefault("proposals", []).append(prop)
                return {"status": "pending_user_confirmation", "proposal": prop, "note": "Draft only - NOT applied. The user must confirm it in the chat card."}
            finally:
                con.close()
        return {"error": f"unknown tool {name}"}
    except Exception as e:  # tool errors go back to the model so it can recover / report honestly
        return {"error": f"{type(e).__name__}: {e}"}


def query_sql(sql):
    s = (sql or "").strip().rstrip(";")
    if not re.match(r"^(select|with)\b", s, re.I):
        return {"error": "Only SELECT / WITH queries are allowed."}
    if ";" in s:
        return {"error": "One statement only."}
    con = db.connect(readonly=True)
    try:
        def auth(action, a1, a2, dbn, src):
            if action in (sqlite3.SQLITE_SELECT, sqlite3.SQLITE_FUNCTION, sqlite3.SQLITE_RECURSIVE):
                return sqlite3.SQLITE_OK
            if action == sqlite3.SQLITE_READ:
                return sqlite3.SQLITE_OK if a1 in READ_TABLES else sqlite3.SQLITE_DENY
            return sqlite3.SQLITE_DENY
        con.set_authorizer(auth)
        t0 = datetime.now()
        con.set_progress_handler(lambda: 1 if (datetime.now() - t0).total_seconds() > 5 else 0, 10000)
        cur = con.execute(s)
        cols = [d[0] for d in cur.description or []]
        data = cur.fetchmany(MAX_ROWS + 1)
        truncated = len(data) > MAX_ROWS
        return {"columns": cols, "rows": [list(r) for r in data[:MAX_ROWS]], "truncated": truncated, "row_count": min(len(data), MAX_ROWS)}
    except Exception as e:
        return {"error": f"{type(e).__name__}: {e}"}
    finally:
        con.close()


def run_tool(name, args, ctx):
    """Public entry: runs the tool and records its raw output so replies can be number-checked against it."""
    res = _run_tool(name, args, ctx)
    if name != "propose_task":
        try:
            ctx.setdefault("evidence", []).append(json.dumps(res, default=str))
        except Exception:
            pass
    return res
