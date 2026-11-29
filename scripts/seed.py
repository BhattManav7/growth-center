"""Build data/growth_original.db from the supplied Attendee Dataset.xlsx.

Dev-time script (needs pandas + openpyxl). The app itself only needs the Python standard library.
Usage:  python scripts/seed.py [path/to/Attendee Dataset.xlsx]

Cleaning rules (all taken from the dataset's own Read me / Field guide):
  * exact repeated IDs are import copies -> de-duplicated (activity_id, event_id, history_id, ...)
  * timestamps are stored as naive IST strings 'YYYY-MM-DD HH:MM:SS'
  * nothing is filtered by person_type at load time; analytics filter person_type='external'
"""
import os
import sqlite3
import sys

import pandas as pd

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
SRC = sys.argv[1] if len(sys.argv) > 1 else os.path.join(ROOT, "..", "Datasets", "Datasets", "Attendee Dataset.xlsx")
OUT = os.path.join(ROOT, "data", "growth_original.db")

SCHEMA = """
CREATE TABLE event(event_name TEXT, history_start TEXT, history_end TEXT, event_starts_at TEXT, event_ends_at TEXT, timezone TEXT, currency TEXT);
CREATE TABLE targets(effective_at TEXT PRIMARY KEY, identified_external_people_goal REAL, registration_goal REAL,
                     unique_external_visitors_goal REAL, marketing_budget_inr REAL, target_version TEXT);
CREATE TABLE owners(owner_id TEXT PRIMARY KEY, owner_name TEXT);
CREATE TABLE campaigns(campaign_id TEXT PRIMARY KEY, campaign_name TEXT, channel TEXT, target_audience TEXT, objective TEXT,
                       owner_id TEXT, owner_name TEXT, created_at TEXT, planned_start_at TEXT, planned_end_at TEXT,
                       status TEXT DEFAULT 'active', budget_inr REAL);
CREATE TABLE daily_marketing(activity_id TEXT PRIMARY KEY, campaign_id TEXT, activity_date TEXT, impressions REAL, clicks REAL,
                             reported_reach REAL, landing_page_sessions REAL, registration_starts REAL, marketing_spend_inr REAL, platform TEXT);
CREATE TABLE people(person_id TEXT PRIMARY KEY, person_name TEXT, person_type TEXT, first_seen_at TEXT, first_touch_source TEXT,
                    first_campaign_id TEXT, owner_id TEXT);
CREATE TABLE interactions(interaction_id TEXT PRIMARY KEY, person_id TEXT, campaign_id TEXT, occurred_at TEXT, event_type TEXT, detail TEXT);
CREATE TABLE registrations(registration_id TEXT PRIMARY KEY, person_id TEXT, campaign_id TEXT, registered_at TEXT);
CREATE TABLE reg_history(history_id TEXT PRIMARY KEY, registration_id TEXT, person_id TEXT, campaign_id TEXT, effective_at TEXT, status TEXT);
CREATE TABLE checkins(event_id TEXT PRIMARY KEY, person_id TEXT, registration_id TEXT, campaign_id TEXT, occurred_at TEXT,
                      result TEXT, verification TEXT, source TEXT);
CREATE TABLE plan_channels(campaign_id TEXT PRIMARY KEY, last_year_spend REAL, last_year_attendees REAL, expected_showup REAL,
                           exponent REAL, base_spend REAL, stretch_spend REAL, base_quality REAL, stretch_quality REAL);
CREATE TABLE rules(campaign_id TEXT PRIMARY KEY, scale_max REAL, stop_min REAL, showup_min REAL, optout_max REAL);
CREATE TABLE settings(key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE tasks(task_id INTEGER PRIMARY KEY AUTOINCREMENT, title TEXT NOT NULL, description TEXT, campaign_id TEXT,
                   owner_id TEXT, due_date TEXT, priority TEXT DEFAULT 'medium', status TEXT DEFAULT 'todo',
                   source TEXT DEFAULT 'manual', evidence TEXT, created_at TEXT, updated_at TEXT);
CREATE TABLE audit_log(id INTEGER PRIMARY KEY AUTOINCREMENT, at TEXT, actor TEXT, action TEXT, detail TEXT);
CREATE INDEX ix_reg_person ON registrations(person_id);
CREATE INDEX ix_hist_reg ON reg_history(registration_id, effective_at);
CREATE INDEX ix_chk_person ON checkins(person_id);
CREATE INDEX ix_int_person ON interactions(person_id);
CREATE INDEX ix_daily_c ON daily_marketing(campaign_id, activity_date);
"""


def ts(s):
    return pd.to_datetime(s).dt.strftime("%Y-%m-%d %H:%M:%S")


def dt(s):
    return pd.to_datetime(s).dt.strftime("%Y-%m-%d")


def main():
    x = pd.read_excel(SRC, sheet_name=None)
    os.makedirs(os.path.dirname(OUT), exist_ok=True)
    if os.path.exists(OUT):
        os.remove(OUT)
    con = sqlite3.connect(OUT)
    con.executescript(SCHEMA)
    report = {}

    ev = x["Event"].copy()
    for c in ("history_start", "history_end"):
        ev[c] = dt(ev[c])
    for c in ("event_starts_at", "event_ends_at"):
        ev[c] = ts(ev[c])
    ev[["event_name", "history_start", "history_end", "event_starts_at", "event_ends_at", "timezone", "currency"]].to_sql("event", con, if_exists="append", index=False)

    tg = x["Targets"].copy(); tg["effective_at"] = ts(tg["effective_at"])
    tg.to_sql("targets", con, if_exists="append", index=False)

    cm = x["Campaigns"].copy()
    for c in ("created_at", "planned_start_at", "planned_end_at"):
        cm[c] = ts(cm[c])
    own = cm[["owner_id", "owner_name"]].drop_duplicates()
    own.to_sql("owners", con, if_exists="append", index=False)

    base_spend = {"C01": 50000, "C02": 60000, "C03": 30000, "C04": 55000, "C05": 35000, "C06": 18000, "C07": 22000}
    cm["status"] = "active"; cm["budget_inr"] = cm["campaign_id"].map(base_spend)
    cm[["campaign_id", "campaign_name", "channel", "target_audience", "objective", "owner_id", "owner_name", "created_at",
        "planned_start_at", "planned_end_at", "status", "budget_inr"]].to_sql("campaigns", con, if_exists="append", index=False)

    d = x["Daily Marketing"].copy(); n0 = len(d)
    d = d.drop_duplicates("activity_id"); report["daily_marketing import copies removed"] = n0 - len(d)
    d["activity_date"] = dt(d["activity_date"])
    d[["activity_id", "campaign_id", "activity_date", "impressions", "clicks", "reported_reach", "landing_page_sessions",
       "registration_starts", "marketing_spend_inr", "platform"]].to_sql("daily_marketing", con, if_exists="append", index=False)

    p = x["People"].copy(); p["first_seen_at"] = ts(p["first_seen_at"])
    p[["person_id", "person_name", "person_type", "first_seen_at", "first_touch_source", "first_campaign_id", "owner_id"]].to_sql(
        "people", con, if_exists="append", index=False)

    i = x["Interest and Engagement"].copy(); n0 = len(i)
    i = i.drop_duplicates("interaction_id"); report["interactions import copies removed"] = n0 - len(i)
    i["occurred_at"] = ts(i["occurred_at"])
    i[["interaction_id", "person_id", "campaign_id", "occurred_at", "event_type", "detail"]].to_sql("interactions", con, if_exists="append", index=False)

    r = x["Registrations"].copy(); n0 = len(r)
    r = r.drop_duplicates("registration_id"); report["registrations import copies removed"] = n0 - len(r)
    r["registered_at"] = ts(r["registered_at"])
    r[["registration_id", "person_id", "campaign_id", "registered_at"]].to_sql("registrations", con, if_exists="append", index=False)

    h = x["Registration History"].copy(); n0 = len(h)
    h = h.drop_duplicates("history_id"); report["reg_history import copies removed"] = n0 - len(h)
    h["effective_at"] = ts(h["effective_at"])
    h[["history_id", "registration_id", "person_id", "campaign_id", "effective_at", "status"]].to_sql("reg_history", con, if_exists="append", index=False)

    c = x["Check-ins"].copy(); n0 = len(c)
    c = c.drop_duplicates("event_id"); report["checkins import copies removed"] = n0 - len(c)
    c["occurred_at"] = ts(c["occurred_at"])
    c[["event_id", "person_id", "registration_id", "campaign_id", "occurred_at", "result", "verification", "source"]].to_sql(
        "checkins", con, if_exists="append", index=False)

    # ---- plan / assumption tables (Part 1 deck) -------------------------------------------------
    q = lambda s: con.execute(s).fetchall()
    spend = dict(q("SELECT campaign_id, SUM(marketing_spend_inr) FROM daily_marketing GROUP BY campaign_id"))
    att = dict(q("""SELECT p.first_campaign_id, COUNT(DISTINCT c.person_id) FROM checkins c JOIN people p ON p.person_id=c.person_id
                    WHERE c.result='admitted' AND c.verification='verified' AND p.person_type='external' AND p.first_campaign_id IS NOT NULL
                    GROUP BY p.first_campaign_id"""))
    conf = dict(q("""WITH l AS (SELECT registration_id, status FROM (SELECT h.*, ROW_NUMBER() OVER (PARTITION BY registration_id
                       ORDER BY effective_at DESC, history_id DESC) rn FROM reg_history h) WHERE rn=1)
                     SELECT r.campaign_id, COUNT(DISTINCT r.person_id) FROM registrations r JOIN l USING(registration_id)
                     JOIN people p ON p.person_id=r.person_id WHERE p.person_type='external' AND l.status='confirmed' GROUP BY r.campaign_id"""))
    stretch = {"C01": 55000, "C02": 42000, "C03": 18000, "C04": 70000, "C05": 45000, "C06": 22000, "C07": 28000}
    expo = {"C01": .7, "C02": .85, "C03": .85, "C04": .85, "C05": .7, "C06": .4, "C07": .7}
    qb = {"C02": 1.07, "C03": 1.07}
    qs = {"C02": 1.15, "C03": 1.15, "C01": 1.03, "C05": 1.03}
    for cid in base_spend:
        con.execute("INSERT INTO plan_channels VALUES (?,?,?,?,?,?,?,?,?)",
                    (cid, spend[cid], att[cid], round(att[cid] / conf[cid], 4), expo[cid], base_spend[cid], stretch[cid],
                     qb.get(cid, 1.0), qs.get(cid, 1.0)))
    # decision thresholds from slide 3: cost per attendee (INR) to scale / stop, min show-up, max opt-out
    rules = {"C01": (130, 200), "C02": (200, 274), "C03": (200, 274), "C04": (110, 200), "C05": (110, 200), "C06": (110, 200), "C07": (130, 200)}
    for cid, (sc, st) in rules.items():
        con.execute("INSERT INTO rules VALUES (?,?,?,?,?)", (cid, sc, st, 0.70 if cid in ("C02", "C03") else 0.85, 0.15))

    settings = {"walkin_assumption": "150", "flex_budget_inr": "30000", "base_target": "2500", "stretch_target": "3000",
                "venue_capacity_per_day": "2500", "app_name": "CampusFest Growth Center", "default_asof": "2025-03-20"}
    con.executemany("INSERT INTO settings VALUES (?,?)", settings.items())

    now = "2025-03-20 09:00:00"
    tasks = [
        ("Recruit wave-1 partner colleges (target 20 new)", "Kit + one campus lead per college. Pilot 10 first; scale if >=12 attendees per college.", "C04", "T03", "2025-03-14", "high", "doing", "plan"),
        ("Ship 'bring 3 friends' group pass with perk", "Referral links + perks; live by week 3.", "C05", "T06", "2025-03-10", "high", "done", "plan"),
        ("Cap Creator Partners at INR 30k and add registration codes", "Keep only if cost per attendee <= INR 200 after 2 weeks.", "C03", "T05", "2025-03-12", "high", "todo", "plan"),
        ("Run waitlist + cancelled win-back sequence", "88 waitlisted and 183 cancelled never attended last time.", None, "T03", "2025-03-18", "high", "todo", "plan"),
        ("A/B test 3-field vs 8-field registration form", "KPI: start->finish >= 55%.", None, "T04", "2025-03-25", "medium", "todo", "plan"),
        ("Week-4 gate: release INR 30k flex to the winning channels", "Decide using the Decisions tab.", None, "T03", "2025-03-22", "medium", "todo", "plan"),
        ("Plan scanner-only entry + extra scanners", "9% of check-ins were manual last time.", None, "T06", "2025-04-05", "medium", "todo", "plan"),
        ("Tighten Paid Social targeting; pause weakest ad sets", "CTR fell from 2.7% to 1.3% during the run.", "C02", "T04", "2025-03-15", "medium", "doing", "plan"),
    ]
    for t in tasks:
        con.execute("INSERT INTO tasks(title,description,campaign_id,owner_id,due_date,priority,status,source,created_at,updated_at) VALUES (?,?,?,?,?,?,?,?,?,?)",
                    (t[0], t[1], t[2], t[3], t[4], t[5], t[6], t[7], now, now))
    con.commit()

    n = lambda tb: con.execute(f"SELECT COUNT(*) FROM {tb}").fetchone()[0]
    print("seeded", OUT)
    for tb in ("people", "registrations", "reg_history", "checkins", "interactions", "daily_marketing", "campaigns", "tasks"):
        print(f"  {tb:16s}{n(tb):>7}")
    for k, v in report.items():
        print("  ", k, v)
    con.close()


if __name__ == "__main__":
    main()
