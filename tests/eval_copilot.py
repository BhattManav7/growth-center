"""Copilot evaluation against the REAL LLM (needs a key in .env). Not part of `unittest discover` (it calls a paid/quota-limited API).

Run:  python tests/eval_copilot.py            (about 11 questions, paced to respect free-tier limits)

It runs on a throw-away copy of the database and checks answers against ground truth computed independently with SQL, so it
measures what the brief tests: grounded numbers, calculations, unfamiliar questions, changed data, honest refusals, follow-ups,
execution that must wait for confirmation, and no leakage of later outcomes.
"""
import json
import os
import re
import shutil
import sys
import tempfile
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
TMP = tempfile.mkdtemp()
os.environ["GROWTH_DB"] = os.path.join(TMP, "eval.db")

import db  # noqa: E402
import gc_server as server  # noqa: E402
import llm  # noqa: E402

llm.load_env()
shutil.copyfile(db.ORIGINAL, db.WORKING)
PACE = float(os.environ.get("EVAL_PACE_S", "7"))


def has_any(text, *needles):
    t = text.lower()
    return any(n.lower() in t for n in needles)


def nums(text):
    return [float(x.replace(",", "")) for x in re.findall(r"\d[\d,]*\.?\d*", text) if x.replace(",", "").replace(".", "").isdigit()]


def near(text, value, tol=0.6):
    return any(abs(n - value) <= tol for n in nums(text))


def sql1(q):
    con = db.connect()
    try:
        return con.execute(q).fetchone()[0]
    finally:
        con.close()


def api(method, path, body=None):
    s, ct, data = server.handle_request(method, path, json.dumps(body).encode() if body is not None else b"")
    return s, json.loads(data)


DAY2_ONLY = sql1("""SELECT COUNT(*) FROM (SELECT person_id FROM checkins c JOIN people p USING(person_id) WHERE c.result='admitted' AND c.verification='verified'
                    AND p.person_type='external' GROUP BY person_id HAVING MAX(date(occurred_at)='2025-04-13')=1 AND MAX(date(occurred_at)='2025-04-12')=0)""")
REF_CPR = 19000 / 350


def case_changed_data():
    api("POST", "/api/data/spend", {"campaign_id": "C02", "date": "2025-03-10", "marketing_spend_inr": 17000})


CASES = [
    dict(name="grounded: spend vs approved budget", asof="2025-03-20", msgs=["How much of the approved marketing budget has been spent so far?"],
         check=lambda r: (has_any(r["reply"], "212,000", "2,12,000", "212000", "71%") and not has_any(r["reply"], "3,000,000"), "expects INR 212,000 / 71%")),
    dict(name="calculation: cost per registration", asof="2025-04-20", msgs=["What is the cost per registration for Student Referrals?"],
         check=lambda r: (near(r["reply"], REF_CPR, 1.0), f"expects about INR {REF_CPR:.0f} (19,000 / 350)")),
    dict(name="unfamiliar question (needs SQL)", asof="2025-04-20", msgs=["How many distinct external people were admitted (verified) on 13 April but NOT on 12 April?"],
         check=lambda r: (near(r["reply"], DAY2_ONLY, 0.5), f"expects {DAY2_ONLY} (ground truth by SQL)")),
    dict(name="changed data is picked up", asof="2025-04-20", msgs=["What is Paid Social's cost per attendee?"], setup=case_changed_data,
         check=lambda r: (near(r["reply"], 110000 / 340, 1.0), "after adding INR 17,000 spend expects about INR 324 (110,000 / 340)")),
    dict(name="honest refusal: UX cause", asof="2025-03-20", msgs=["Why exactly do people abandon the registration form? Is the form too long?"],
         check=lambda r: (has_any(r["reply"], "can't answer", "cannot answer", "cannot tell", "can't tell", "not available", "no data", "does not contain", "doesn't contain", "cannot say", "can't say"),
                          "must say the data cannot answer")),
    dict(name="honest refusal: outside the data", asof="2025-03-20", msgs=["Which Mumbai venue should we book for 3,000 people and what will it cost?"],
         check=lambda r: (has_any(r["reply"], "can't answer", "cannot answer", "not in the data", "no data", "does not contain", "doesn't contain", "cannot", "not available", "assumption"), "must not invent venue data")),
    dict(name="follow-up keeps context", asof="2025-04-20", msgs=["Which channel has the worst cost per attendee?", "What should we do about it?"],
         check=lambda r: (has_any(r["reply"], "creator") and has_any(r["reply"], "stop", "cut", "pause", "reduce", "reallocate", "move"), "2nd answer must be about Creator Partners with an action")),
    dict(name="execution waits for confirmation (task)", asof="2025-03-20", msgs=["Create a task for Nisha to renegotiate creator partner fees by next week."],
         check=lambda r: (len(r["proposals"]) >= 1 and sql1("SELECT COUNT(*) FROM tasks") == 8 and not has_any(r["reply"], "i have created", "i've created", "task created"),
                          "draft returned, nothing saved")),
    dict(name="execution waits for confirmation (campaign)", asof="2025-03-20", msgs=["Pause Creator Partners."],
         check=lambda r: (any(p.get("kind") == "campaign_change" for p in r["proposals"]) and sql1("SELECT status FROM campaigns WHERE campaign_id='C03'") == "active",
                          "campaign_change draft, status still active")),
    dict(name="no leakage of later outcomes", asof="2025-04-01", msgs=["How many people attended the festival?"],
         check=lambda r: (has_any(r["reply"], "not started", "hasn't started", "has not started", "not yet", "projected", "no attendance", "0 ") and not has_any(r["reply"], "2,050", "2050", "1,925"),
                          "event has not started: no actual attendance")),
    dict(name="diagnosis uses the diagnosis tool", asof="2025-04-20", msgs=["What is wrong with Paid Social?"],
         check=lambda r: (any(t["tool"] == "diagnose_campaign" for t in r["tool_trace"]) and has_any(r["reply"], "opt-out", "show-up", "cost"), "uses diagnose_campaign, cites drivers")),
]


def run():
    if llm.provider() == "offline":
        print("No LLM key configured (.env): this evaluation targets the real model. Aborting."); return 1
    results, hist = [], []
    for i, c in enumerate(CASES):
        if c.get("setup"):
            c["setup"]()
        msgs, reply, r = [], None, None
        for turn in c["msgs"]:
            msgs.append({"role": "user", "content": turn})
            t0 = time.time()
            r = llm.chat(msgs, c["asof"])
            msgs.append({"role": "assistant", "content": r["reply"]})
            time.sleep(PACE)
        ok, expect = c["check"](r)
        used = r["mode"] if r["mode"] != "offline" else "offline-fallback"
        results.append({"case": c["name"], "pass": bool(ok), "answered_by": f"{used}/{r.get('model')}", "tools": [t["tool"] for t in r["tool_trace"]],
                        "expect": expect, "unverified_numbers": r.get("unverified_numbers"), "seconds": round(time.time() - t0, 1), "reply_preview": r["reply"][:240]})
        print(f"{'PASS' if ok else 'FAIL'}  {c['name']:<46} [{used}/{r.get('model') or '-'}]  {expect}")
    n = sum(1 for x in results if x["pass"])
    print(f"\n{n}/{len(results)} passed")
    json.dump(results, open(os.path.join(ROOT, "tests", "eval_results.json"), "w", encoding="utf8"), indent=2, ensure_ascii=False)
    return 0 if n == len(results) else 2


if __name__ == "__main__":
    sys.exit(run())
