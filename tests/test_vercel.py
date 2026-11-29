"""Serverless-hosting tests: operation-log persistence across separate 'instances' + the Vercel WSGI entry point.

A fake Upstash REST server stands in for the hosted Redis; two different db.WORKING files stand in for two function instances.
"""
import io
import json
import os
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from wsgiref.util import setup_testing_defaults

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
TMP = tempfile.mkdtemp()
os.environ.setdefault("GROWTH_DB", os.path.join(TMP, "base.db"))
os.environ["GC_QUIET"] = "1"
for k in ("ANTHROPIC_API_KEY", "GEMINI_API_KEY"):
    os.environ.pop(k, None)

import analytics as A  # noqa: E402
import db  # noqa: E402
import gc_server as server  # noqa: E402
import store  # noqa: E402


class FakeUpstash(BaseHTTPRequestHandler):
    log, token, down = [], "tok", False

    def log_message(self, *a): pass

    def do_POST(self):
        if FakeUpstash.down:
            self.send_response(503); self.end_headers(); return
        if self.headers.get("Authorization") != f"Bearer {FakeUpstash.token}":
            self.send_response(401); self.end_headers(); return
        cmd = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        op, L = cmd[0].upper(), FakeUpstash.log
        if op == "RPUSH": L.append(cmd[2]); res = len(L)
        elif op == "LLEN": res = len(L)
        elif op == "LRANGE": s, e = int(cmd[2]), int(cmd[3]); res = L[s:(None if e == -1 else e + 1)]
        elif op == "DEL": L.clear(); res = 1
        else: res = None
        data = json.dumps({"result": res}).encode()
        self.send_response(200); self.send_header("Content-Length", str(len(data))); self.end_headers(); self.wfile.write(data)


def call(method, path, body=None):
    status, ctype, data = server.handle_request(method, path, json.dumps(body).encode() if body is not None else b"")
    return status, (json.loads(data) if ctype.startswith("application/json") else data)


class RemoteLogTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.fake = HTTPServer(("127.0.0.1", 0), FakeUpstash)
        threading.Thread(target=cls.fake.serve_forever, daemon=True).start()
        cls.orig_working = db.WORKING

    @classmethod
    def tearDownClass(cls):
        cls.fake.shutdown()
        db.WORKING = cls.orig_working

    def setUp(self):
        FakeUpstash.log.clear(); FakeUpstash.down = False
        os.environ["KV_REST_API_URL"] = f"http://127.0.0.1:{self.fake.server_address[1]}"
        os.environ["KV_REST_API_TOKEN"] = "tok"
        self.a = os.path.join(TMP, "inst_a.db"); self.b = os.path.join(TMP, "inst_b.db")
        for f in (self.a, self.b):
            if os.path.exists(f): os.remove(f)

    def tearDown(self):
        os.environ.pop("KV_REST_API_URL", None); os.environ.pop("KV_REST_API_TOKEN", None)

    def on(self, path):
        db.WORKING = path

    def test_task_created_on_one_instance_is_visible_on_another(self):
        self.on(self.a)
        s, t = call("POST", "/api/tasks", {"title": "Call colleges", "campaign_id": "C04", "owner_id": "T03", "due_date": "2025-03-30"})
        self.assertEqual(s, 200)
        self.assertEqual(len(FakeUpstash.log), 1)
        self.on(self.b)                                   # brand-new instance, empty /tmp
        s, lst = call("GET", "/api/tasks?asof=2025-03-20")
        self.assertIn("Call colleges", [x["title"] for x in lst["tasks"]])
        self.assertEqual(len(lst["tasks"]), 9)

    def test_data_edits_replay_identically_and_change_analytics(self):
        self.on(self.a)
        call("POST", "/api/data/spend", {"campaign_id": "C02", "date": "2025-03-10", "marketing_spend_inr": 10000})
        call("POST", "/api/data/registrations", {"campaign_id": "C05", "count": 30, "date": "2025-03-12"})
        call("PATCH", "/api/campaigns/C03", {"status": "paused"})
        self.on(self.b)
        s, r = call("GET", "/api/campaigns?asof=2025-04-20")
        by = {c["campaign_id"]: c for c in r["campaigns"]}
        self.assertEqual(by["C02"]["spend"], 103000)
        self.assertEqual(by["C05"]["registered"], 380)
        self.assertEqual(by["C03"]["status"], "paused")
        self.assertEqual(A.campaign_metrics(db.connect(), "2025-04-20", "C05")[0]["registered"], 380)

    def test_instances_converge_when_both_write(self):
        self.on(self.a); call("POST", "/api/tasks", {"title": "from A"})
        self.on(self.b); call("POST", "/api/tasks", {"title": "from B"})     # B syncs A's op first, then appends
        self.on(self.a)
        s, lst = call("GET", "/api/tasks?asof=2025-03-20")
        self.assertEqual(sorted(t["title"] for t in lst["tasks"] if t["title"].startswith("from")), ["from A", "from B"])
        self.assertEqual(len(FakeUpstash.log), 2)

    def test_interleaved_append_triggers_rebuild(self):
        self.on(self.a); call("POST", "/api/tasks", {"title": "first"})
        self.on(self.b); call("GET", "/api/tasks")                              # B is now in sync (1 op)
        # another instance appends behind B's back after B's sync -> B's own write lands at position 3
        FakeUpstash.log.append(json.dumps({"h": "h_task_create", "q": {}, "body": {"title": "sneaky"}, "args": [], "ts": "2025-03-20T10:00:00"}))
        call("POST", "/api/tasks", {"title": "mine"})
        s, lst = call("GET", "/api/tasks?asof=2025-03-20")
        titles = [t["title"] for t in lst["tasks"]]
        for want in ("first", "sneaky", "mine"):
            self.assertIn(want, titles)
        self.assertEqual(len(titles), len(set(titles)))                         # nothing applied twice

    def test_reset_clears_everywhere(self):
        self.on(self.a); call("POST", "/api/tasks", {"title": "temp"})
        self.on(self.b); call("GET", "/api/tasks")
        self.on(self.a); s, _ = call("POST", "/api/data/reset", {})
        self.assertEqual(s, 200); self.assertEqual(FakeUpstash.log, [])
        self.on(self.b)
        s, lst = call("GET", "/api/tasks?asof=2025-03-20")
        self.assertEqual(len(lst["tasks"]), 8)

    def test_store_outage_rejects_write_without_changing_data(self):
        self.on(self.a); call("GET", "/api/tasks")
        FakeUpstash.down = True
        s, r = call("POST", "/api/tasks", {"title": "should not persist"})
        self.assertEqual(s, 503)
        FakeUpstash.down = False
        s, lst = call("GET", "/api/tasks?asof=2025-03-20")
        self.assertNotIn("should not persist", [t["title"] for t in lst["tasks"]])

    def test_without_remote_store_local_file_is_the_persistence(self):
        os.environ.pop("KV_REST_API_URL"); os.environ.pop("KV_REST_API_TOKEN")
        self.on(self.a); call("POST", "/api/tasks", {"title": "local only"})
        self.assertEqual(FakeUpstash.log, [])
        s, lst = call("GET", "/api/tasks?asof=2025-03-20")
        self.assertIn("local only", [t["title"] for t in lst["tasks"]])


class WsgiTests(unittest.TestCase):
    def setUp(self):
        sys.path.insert(0, os.path.join(ROOT, "api"))
        import importlib
        self.mod = importlib.import_module("index")
        db.WORKING = os.path.join(TMP, "wsgi.db")
        if os.path.exists(db.WORKING): os.remove(db.WORKING)

    def run_app(self, method, path, qs="", body=b""):
        env = {}
        setup_testing_defaults(env)
        env.update({"REQUEST_METHOD": method, "PATH_INFO": path, "QUERY_STRING": qs, "CONTENT_LENGTH": str(len(body)), "wsgi.input": io.BytesIO(body)})
        out = {}
        def sr(status, headers): out["status"], out["headers"] = status, dict(headers)
        data = b"".join(self.mod.app(env, sr))
        return out, json.loads(data)

    def test_api_via_wsgi(self):
        out, j = self.run_app("GET", "/api/overview", "asof=2025-04-20")
        self.assertTrue(out["status"].startswith("200"))
        self.assertEqual(j["totals"]["attended_all_external"], 2050)

    def test_route_query_fallback_when_path_is_rewritten(self):
        out, j = self.run_app("GET", "/api/index", "route=/api/overview&asof=2025-04-20")
        self.assertEqual(j["totals"]["registered"], 2800)
        out, j = self.run_app("GET", "/api/index.py", "route=%2Fapi%2Fmeta")
        self.assertIn("campaigns", j)

    def test_post_and_errors_via_wsgi(self):
        out, j = self.run_app("POST", "/api/tasks", body=json.dumps({"title": "via wsgi"}).encode())
        self.assertTrue(out["status"].startswith("200"))
        out, j = self.run_app("POST", "/api/tasks", body=b'{"title": "x", "due_date": "bad"}')
        self.assertTrue(out["status"].startswith("400"))
        out, j = self.run_app("GET", "/api/nope")
        self.assertTrue(out["status"].startswith("404"))


if __name__ == "__main__":
    unittest.main()
