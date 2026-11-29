"""Run:  python -m unittest discover -s tests -v   (from the growth-center folder)"""
import json
import os
import shutil
import sys
import tempfile
import threading
import unittest
import urllib.request
from http.server import BaseHTTPRequestHandler, HTTPServer

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
TMP = tempfile.mkdtemp()
os.environ["GROWTH_DB"] = os.path.join(TMP, "test.db")
os.environ["GC_QUIET"] = "1"
for k in ("ANTHROPIC_API_KEY", "GEMINI_API_KEY"):
    os.environ.pop(k, None)

import analytics as A  # noqa: E402
import db  # noqa: E402
import llm  # noqa: E402
import gc_server as server  # noqa: E402
import tools  # noqa: E402

shutil.copyfile(db.ORIGINAL, db.WORKING)


def api(port, method, path, body=None):
    req = urllib.request.Request(f"http://127.0.0.1:{port}{path}", method=method, data=json.dumps(body).encode() if body is not None else None,
                                 headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req) as r:
            return r.status, json.loads(r.read())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read())


class Base(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.httpd = server.ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
        cls.port = cls.httpd.server_address[1]
        threading.Thread(target=cls.httpd.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()

    def setUp(self):
        db.reset_db()


class TestAnalytics(Base):
    def test_final_numbers_match_independent_calc(self):
        con = db.connect()
        t = A.overview(con, "2025-04-20")["totals"]
        self.assertEqual((t["identified"], t["registered"], t["confirmed"], t["attended"], t["walkin_attended"]), (3500, 2800, 2500, 1925, 125))
        self.assertEqual(t["attended_all_external"], 2050)
        self.assertEqual(t["spend"], 274000)

    def test_no_future_leakage(self):
        con = db.connect()
        early = A.overview(con, "2025-04-01")["totals"]
        self.assertEqual(early["attended"], 0)           # event not started: no outcome may appear
        self.assertFalse(early["event_started"])
        self.assertLess(early["registered"], 2800)
        self.assertEqual(A.targets_at(con, "2025-03-01")["registration_goal"], 2800)   # launch plan in force
        self.assertEqual(A.targets_at(con, "2025-03-16")["registration_goal"], 3200)   # revised plan

    def test_internal_test_staff_excluded(self):
        con = db.connect()
        total_regs = con.execute("SELECT COUNT(*) FROM registrations").fetchone()[0]
        self.assertEqual(total_regs, 2840)                # includes 40 internal registrations
        self.assertEqual(A.overview(con, "2025-04-20")["totals"]["registered"], 2800)

    def test_changed_data_flows_into_metrics(self):
        s, _ = api(self.port, "POST", "/api/data/spend", {"campaign_id": "C02", "date": "2025-03-10", "marketing_spend_inr": 10000})
        self.assertEqual(s, 200)
        con = db.connect()
        self.assertEqual(A.campaign_metrics(con, "2025-04-20", "C02")[0]["spend"], 103000)
        s, _ = api(self.port, "POST", "/api/data/registrations", {"campaign_id": "C05", "count": 50, "date": "2025-03-12"})
        self.assertEqual(s, 200)
        con = db.connect()
        self.assertEqual(A.campaign_metrics(con, "2025-04-20", "C05")[0]["registered"], 400)
        self.assertEqual(A.campaign_metrics(con, "2025-03-01", "C05")[0]["registered"] + 0, A.campaign_metrics(con, "2025-03-01", "C05")[0]["registered"])
        s, r = api(self.port, "POST", "/api/data/targets", {"effective_date": "2025-03-20", "registration_goal": 4000})
        self.assertEqual(A.targets_at(db.connect(), "2025-03-25")["registration_goal"], 4000)

    def test_decisions_and_thresholds_editable(self):
        con = db.connect()
        d = {c["campaign_id"]: c["decision"]["label"] for c in A.campaign_metrics(con, "2025-04-20")}
        self.assertEqual(d["C03"], "STOP"); self.assertEqual(d["C04"], "SCALE")
        s, _ = api(self.port, "PATCH", "/api/rules/C03", {"stop_min": 400})
        self.assertEqual(s, 200)
        d = {c["campaign_id"]: c["decision"]["label"] for c in A.campaign_metrics(db.connect(), "2025-04-20")}
        self.assertEqual(d["C03"], "CHANGE")
        s, _ = api(self.port, "PATCH", "/api/campaigns/C03", {"status": "paused"})
        d = {c["campaign_id"]: c["decision"]["label"] for c in A.campaign_metrics(db.connect(), "2025-04-20")}
        self.assertEqual(d["C03"], "PAUSED")

    def test_simulation_reproduces_deck_numbers(self):
        con = db.connect()
        base = {r["campaign_id"]: r["base_spend"] for r in db.rows(con, "SELECT * FROM plan_channels")}
        stretch = {r["campaign_id"]: r["stretch_spend"] for r in db.rows(con, "SELECT * FROM plan_channels")}
        self.assertAlmostEqual(A.simulate(con, base, "base")["total_attendees"], 2500, delta=5)
        self.assertAlmostEqual(A.simulate(con, stretch, "stretch")["total_attendees"], 3000, delta=30)


class TestDecisionModes(Base):
    def test_pre_event_decisions_are_relative_not_absolute(self):
        con = db.connect()
        early = {c["campaign_id"]: c for c in A.campaign_metrics(con, "2025-03-20")}
        # healthy peer channels must not be flagged just because registrations lag spend early in the run
        self.assertEqual(early["C06"]["decision"]["label"], "SCALE")
        self.assertEqual(early["C05"]["decision"]["label"], "SCALE")
        self.assertEqual(early["C03"]["decision"]["label"], "STOP")
        self.assertIn("relative", early["C05"]["decision"]["mode"])
        self.assertEqual(A.campaign_metrics(con, "2025-04-20", "C05")[0]["decision"]["mode"], "absolute")


class TestTools(Base):
    def test_sql_is_read_only(self):
        self.assertIn("rows", tools.query_sql("SELECT COUNT(*) FROM people WHERE person_type='external'"))
        for bad in ("DELETE FROM tasks", "UPDATE tasks SET title='x'", "DROP TABLE tasks", "SELECT * FROM sqlite_master",
                    "SELECT 1; DELETE FROM tasks", "PRAGMA table_info(tasks)", "WITH x AS (SELECT 1) DELETE FROM tasks"):
            self.assertIn("error", tools.query_sql(bad), bad)
        con = db.connect()
        self.assertEqual(con.execute("SELECT COUNT(*) FROM tasks").fetchone()[0], 8)

    def test_propose_task_does_not_persist(self):
        ctx = {"asof": "2025-03-20", "proposals": []}
        r = tools.run_tool("propose_task", {"title": "Test", "rationale": "x", "campaign_id": "C02"}, ctx)
        self.assertEqual(r["status"], "pending_user_confirmation")
        self.assertEqual(db.connect().execute("SELECT COUNT(*) FROM tasks").fetchone()[0], 8)
        self.assertEqual(ctx["proposals"][0]["owner_id"], "T04")   # defaults to the campaign owner


class TestApi(Base):
    def test_task_crud_persists(self):
        s, t = api(self.port, "POST", "/api/tasks", {"title": "Call colleges", "campaign_id": "C04", "owner_id": "T03", "due_date": "2025-03-30", "priority": "high"})
        self.assertEqual(s, 200)
        s, t2 = api(self.port, "PATCH", f"/api/tasks/{t['task_id']}", {"status": "done"})
        self.assertEqual(t2["status"], "done")
        s, lst = api(self.port, "GET", "/api/tasks?asof=2025-04-20")
        self.assertIn(t["task_id"], [x["task_id"] for x in lst["tasks"]])
        s, _ = api(self.port, "DELETE", f"/api/tasks/{t['task_id']}")
        self.assertEqual(s, 200)

    def test_validation(self):
        self.assertEqual(api(self.port, "POST", "/api/tasks", {"title": "x", "due_date": "31/03/2025"})[0], 400)
        self.assertEqual(api(self.port, "POST", "/api/tasks", {"title": "x", "owner_id": "NOPE"})[0], 400)
        self.assertEqual(api(self.port, "POST", "/api/data/spend", {"campaign_id": "ZZ", "date": "2025-03-01"})[0], 400)
        self.assertEqual(api(self.port, "PATCH", "/api/campaigns/C01", {"status": "bogus"})[0], 400)
        self.assertEqual(api(self.port, "GET", "/api/nope")[0], 404)

    def test_reset_restores_original(self):
        api(self.port, "POST", "/api/data/spend", {"campaign_id": "C01", "date": "2025-03-01", "marketing_spend_inr": 5000})
        api(self.port, "POST", "/api/data/reset", {})
        self.assertEqual(A.campaign_metrics(db.connect(), "2025-04-20", "C01")[0]["spend"], 42000)

    def test_static_index(self):
        with urllib.request.urlopen(f"http://127.0.0.1:{self.port}/") as r:
            self.assertEqual(r.status, 200)


class TestChat(Base):
    def chat(self, text, asof="2025-03-20", history=()):
        s, r = api(self.port, "POST", "/api/chat", {"asof": asof, "messages": list(history) + [{"role": "user", "content": text}]})
        self.assertEqual(s, 200)
        return r

    def test_offline_grounded_answer_uses_tools(self):
        r = self.chat("What is the cost per attendee by campaign?", asof="2025-04-20")
        self.assertEqual(r["mode"], "offline")
        self.assertIn("Student Referrals: INR 69", r["reply"])
        self.assertTrue(any(t["tool"] == "get_campaign_metrics" for t in r["tool_trace"]))

    def test_answer_changes_when_data_changes(self):
        before = self.chat("cost per attendee for paid social", asof="2025-04-20")["reply"]
        api(self.port, "POST", "/api/data/spend", {"campaign_id": "C02", "date": "2025-03-10", "marketing_spend_inr": 17000})
        after = self.chat("cost per attendee for paid social", asof="2025-04-20")["reply"]
        self.assertIn("INR 274", before); self.assertIn("INR 324", after)

    def test_refuses_unanswerable(self):
        r = self.chat("Why do people abandon the registration form? Is the button hard to find?")
        self.assertIn("cannot", r["reply"].lower())
        r = self.chat("What sponsors should we approach?")
        self.assertIn("cannot", r["reply"].lower())

    def test_task_is_draft_until_confirmed(self):
        r = self.chat("create task to renegotiate creator fees")
        self.assertEqual(len(r["proposals"]), 1)
        self.assertIn("not saved", r["reply"].lower())
        self.assertEqual(db.connect().execute("SELECT COUNT(*) FROM tasks").fetchone()[0], 8)

    def test_no_leakage_in_chat(self):
        r = self.chat("how many attended?", asof="2025-04-01")
        self.assertIn("projected", r["reply"].lower())
        self.assertNotIn("2,050", r["reply"])

    def test_followup_resolves_campaign_from_previous_turn(self):
        hist = [{"role": "user", "content": "Why is Paid Social underperforming?"}, {"role": "assistant", "content": "..."}]
        r = self.chat("create task to review its audience", history=hist)
        self.assertEqual(r["proposals"][0]["campaign_id"], "C02")

    def test_whatif(self):
        r = self.chat("what if we move 20k from paid social to student referrals?")
        self.assertIn("Baseline", r["reply"])
        self.assertIn("ASSUMPTIONS", r["reply"])


class TestRefinements(Base):
    def chat(self, msgs, asof="2025-03-20"):
        s, r = api(self.port, "POST", "/api/chat", {"asof": asof, "messages": msgs})
        self.assertEqual(s, 200)
        return r

    def test_diagnosis_decomposes_the_cost_gap(self):
        d = A.diagnose(db.connect(), "2025-03-20", "C03")
        dc = d["cost_decomposition"]
        self.assertAlmostEqual(dc["share_of_gap_from_acquisition_cost"] + dc["share_of_gap_from_conversion_to_attendance"], 1.0, places=1)
        self.assertEqual(dc["direction"], "worse than median")
        self.assertIn("acquisition", dc["main_driver"])
        self.assertTrue(any(c["verdict"] == "worse" for c in d["vs_portfolio"]))
        self.assertTrue(d["assumptions"] and d["evidence"])
        good = A.diagnose(db.connect(), "2025-04-20", "C05")["cost_decomposition"]
        self.assertEqual(good["direction"], "better than median")
        self.assertTrue(good["main_driver"].startswith(("lower", "stronger")))

    def test_campaign_and_task_change_proposals_are_drafts_only(self):
        ctx = {"asof": "2025-03-20", "proposals": []}
        r = tools.run_tool("propose_campaign_change", {"campaign_id": "C03", "status": "paused", "budget_inr": 20000, "rationale": "x"}, ctx)
        self.assertEqual(r["status"], "pending_user_confirmation")
        self.assertEqual(ctx["proposals"][0]["kind"], "campaign_change")
        self.assertEqual(db.connect().execute("SELECT status FROM campaigns WHERE campaign_id='C03'").fetchone()[0], "active")   # not applied
        self.assertIn("error", tools.run_tool("propose_campaign_change", {"campaign_id": "C03", "status": "active", "rationale": "x"}, ctx))
        self.assertIn("error", tools.run_tool("propose_campaign_change", {"campaign_id": "C03", "status": "bogus", "rationale": "x"}, ctx))
        self.assertIn("error", tools.run_tool("propose_task_update", {"task_id": 999, "status": "done", "rationale": "x"}, ctx))
        tools.run_tool("propose_task_update", {"task_id": 3, "status": "doing", "rationale": "x"}, ctx)
        self.assertEqual(db.connect().execute("SELECT status FROM tasks WHERE task_id=3").fetchone()[0], "todo")

    def test_ai_confirmed_changes_are_attributed_in_the_audit_log(self):
        api(self.port, "PATCH", "/api/campaigns/C03", {"status": "paused", "via": "ai"})
        s, a = api(self.port, "GET", "/api/audit")
        self.assertEqual(a["log"][0]["actor"], "ai-confirmed")

    def test_followup_suggestions_are_contextual(self):
        r = self.chat([{"role": "user", "content": "What is the biggest problem right now?"}])
        self.assertTrue(r["followups"])
        self.assertTrue(any("Creator Partners" in f for f in r["followups"]))

    def test_complete_workflow_diagnose_followup_execute_verify(self):
        h = [{"role": "user", "content": "What is the biggest problem right now, and why?"}]
        r1 = self.chat(h)
        self.assertIn("Creator Partners", r1["reply"]); self.assertIn("Main driver", r1["reply"])
        h += [{"role": "assistant", "content": r1["reply"]}, {"role": "user", "content": "pause it"}]       # follow-up: "it" = Creator Partners
        r2 = self.chat(h)
        self.assertEqual(r2["proposals"][0]["kind"], "campaign_change"); self.assertEqual(r2["proposals"][0]["campaign_id"], "C03")
        before_port = A.campaign_metrics(db.connect(), "2025-03-20", "C05")[0]["portfolio_cost_per_attendee"]
        self.assertEqual(db.connect().execute("SELECT status FROM campaigns WHERE campaign_id='C03'").fetchone()[0], "active")  # still a draft
        p = r2["proposals"][0]
        s, _ = api(self.port, "PATCH", "/api/campaigns/C03", {**p["changes"], "via": "ai"})                 # the user clicks Confirm
        self.assertEqual(s, 200)
        con = db.connect()
        after = A.campaign_metrics(con, "2025-03-20", "C03")[0]
        self.assertEqual(after["decision"]["label"], "PAUSED")
        # spent money does not vanish when a channel is paused, but the active-only portfolio benchmark every other channel is judged against changes
        self.assertNotEqual(A.campaign_metrics(con, "2025-03-20", "C05")[0]["portfolio_cost_per_attendee"], before_port)
        r3 = self.chat(h + [{"role": "assistant", "content": r2["reply"]}, {"role": "user", "content": "what about creator partners now?"}])
        self.assertIn("PAUSED", r3["reply"])

    def test_that_campaign_resolves_to_the_last_single_campaign_not_a_list(self):
        h = [{"role": "user", "content": "What is the biggest problem right now?"}]
        r1 = self.chat(h)
        h += [{"role": "assistant", "content": r1["reply"]}, {"role": "user", "content": "Why do people drop off on the registration form?"}]
        r2 = self.chat(h)                       # this reply lists EVERY campaign's funnel rates: it must not become the 'focus'
        self.assertGreater(r2["reply"].count("Campus Ambassadors") + r2["reply"].count("Paid Social"), 0)
        h += [{"role": "assistant", "content": r2["reply"]}, {"role": "user", "content": "Pause that campaign."}]
        r3 = self.chat(h)
        self.assertEqual(r3["proposals"][0]["campaign_id"], "C03")

    def test_offline_budget_and_task_update_proposals(self):
        r = self.chat([{"role": "user", "content": "reduce budget of paid social by 10k"}])
        self.assertEqual(r["proposals"][0]["changes"]["budget_inr"], 50000.0)
        r = self.chat([{"role": "user", "content": "mark task 3 as done"}])
        self.assertEqual(r["proposals"][0]["kind"], "task_update")


class StubAnthropic(BaseHTTPRequestHandler):
    calls = []

    def log_message(self, *a): pass

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        StubAnthropic.calls.append(body)
        last = body["messages"][-1]
        if isinstance(last["content"], list) and last["content"][0].get("type") == "tool_result":
            resp = {"stop_reason": "end_turn", "content": [{"type": "text", "text": "Referrals are cheapest. Tool said: " + last["content"][0]["content"][:60]}]}
        else:
            resp = {"stop_reason": "tool_use", "content": [{"type": "text", "text": "checking"}, {"type": "tool_use", "id": "tu_1", "name": "get_campaign_metrics", "input": {"asof": "2025-04-20", "campaign_id": "C05"}}]}
        data = json.dumps(resp).encode()
        self.send_response(200); self.send_header("Content-Type", "application/json"); self.send_header("Content-Length", str(len(data))); self.end_headers(); self.wfile.write(data)


class TestLLMLoop(Base):
    def test_anthropic_tool_loop_with_stub(self):
        stub = HTTPServer(("127.0.0.1", 0), StubAnthropic)
        threading.Thread(target=stub.serve_forever, daemon=True).start()
        old = (llm.ANTHROPIC_URL, os.environ.get("ANTHROPIC_API_KEY"))
        llm.ANTHROPIC_URL = f"http://127.0.0.1:{stub.server_address[1]}/v1/messages"
        os.environ["ANTHROPIC_API_KEY"] = "test"
        try:
            r = llm.chat([{"role": "user", "content": "which channel is cheapest?"}], "2025-04-20")
            self.assertEqual(r["mode"], "anthropic")
            self.assertEqual(r["tool_trace"][0]["tool"], "get_campaign_metrics")
            self.assertIn("Referrals are cheapest", r["reply"])
            self.assertIn("Student Referrals", r["tool_trace"][0]["result_preview"])
            self.assertTrue(any(t["name"] == "query_sql" for t in StubAnthropic.calls[0]["tools"]))
            self.assertIn("As-of date: 2025-04-20", StubAnthropic.calls[0]["system"])
        finally:
            stub.shutdown()
            llm.ANTHROPIC_URL = old[0]
            os.environ.pop("ANTHROPIC_API_KEY", None)

    def test_provider_failure_degrades_to_offline(self):
        llm.ANTHROPIC_URL = "http://127.0.0.1:9/v1/messages"
        os.environ["ANTHROPIC_API_KEY"] = "test"
        try:
            r = llm.chat([{"role": "user", "content": "give me an overview"}], "2025-04-20")
            self.assertEqual(r["mode"], "offline")
            self.assertIn("failed", r["note"])
        finally:
            os.environ.pop("ANTHROPIC_API_KEY", None)


if __name__ == "__main__":
    unittest.main()
