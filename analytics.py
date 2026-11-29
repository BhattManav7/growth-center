"""All dashboard metrics. Everything is computed live from the tables, so any data edit flows through.

Definitions (also given to the AI copilot):
  * as-of date D  = end of day D, Asia/Kolkata. Nothing dated after D is used (no outcome leakage).
  * population    = people.person_type = 'external' (internal / staff / test rows are excluded everywhere).
  * identified    = distinct external people first seen on/before D, attributed to their FIRST campaign.
  * registered    = distinct external people with a registration created on/before D (campaign = recorded source).
  * confirmed     = registrations whose LATEST status version on/before D is 'confirmed'.
  * attended      = distinct external people with an 'admitted' + 'verified' check-in on/before D
                    (multiple admissions of one person count once; walk-ins have no campaign).
  * spend         = SUM of the net ledger (marketing_spend_inr, credits are negative) on/before D.
  * reach         = platform-reported, overlapping across days/channels - never a count of unique people.
  * cost per attendee = spend / attended once the event has started, otherwise spend / projected attendees,
                    where projected = confirmed x expected show-up rate (plan_channels.expected_showup).
"""
from datetime import datetime, timedelta

from db import one, rows, setting

FUNNEL_STAGES = ["reach", "clicks", "sessions", "starts", "identified", "registered", "confirmed", "attended"]


def cutoff(asof):
    return f"{asof} 23:59:59"


def event_info(con):
    return one(con, "SELECT * FROM event")


def bounds(con):
    ev = event_info(con)
    return {"min": ev["history_start"], "max": ev["history_end"], "event_start": ev["event_starts_at"], "event_end": ev["event_ends_at"]}


def clamp_asof(con, asof):
    b = bounds(con)
    if not asof:
        asof = setting(con, "default_asof", b["max"])
    return min(max(asof, b["min"]), b["max"])


def event_started(con, asof):
    return cutoff(asof) >= event_info(con)["event_starts_at"]


def targets_at(con, asof):
    t = one(con, "SELECT * FROM targets WHERE effective_at<=? ORDER BY effective_at DESC LIMIT 1", (cutoff(asof),))
    return t or one(con, "SELECT * FROM targets ORDER BY effective_at LIMIT 1")


_LATEST = """latest AS (SELECT registration_id, status FROM (
                 SELECT h.registration_id, h.status, ROW_NUMBER() OVER (PARTITION BY h.registration_id
                        ORDER BY h.effective_at DESC, h.history_id DESC) rn
                 FROM reg_history h WHERE h.effective_at<=:cut) WHERE rn=1)"""


def campaign_metrics(con, asof, campaign_id=None):
    """One row per campaign (plus a TOTAL dict) with the full funnel, cost and decision inputs."""
    cut = cutoff(asof)
    camps = {c["campaign_id"]: c for c in rows(con, "SELECT * FROM campaigns ORDER BY campaign_id")}
    m = {cid: {"campaign_id": cid, "campaign_name": c["campaign_name"], "channel": c["channel"], "owner_name": c["owner_name"],
               "owner_id": c["owner_id"], "status": c["status"], "budget_inr": c["budget_inr"]} for cid, c in camps.items()}
    for v in m.values():
        for k in ("reach", "clicks", "sessions", "starts", "impressions", "spend", "identified", "registered", "confirmed",
                  "cancelled", "waitlisted", "interested", "attended", "emails_sent", "opted_out", "questions"):
            v[k] = 0

    for r in rows(con, """SELECT campaign_id, SUM(reported_reach) reach, SUM(clicks) clicks, SUM(landing_page_sessions) sessions,
                          SUM(registration_starts) starts, SUM(impressions) impressions, SUM(marketing_spend_inr) spend
                          FROM daily_marketing WHERE activity_date<=? GROUP BY campaign_id""", (asof,)):
        if r["campaign_id"] in m:
            m[r["campaign_id"]].update({k: r[k] or 0 for k in ("reach", "clicks", "sessions", "starts", "impressions", "spend")})
    for r in rows(con, """SELECT first_campaign_id cid, COUNT(*) n FROM people WHERE person_type='external' AND first_seen_at<=?
                          AND first_campaign_id IS NOT NULL GROUP BY first_campaign_id""", (cut,)):
        if r["cid"] in m:
            m[r["cid"]]["identified"] = r["n"]
    for r in rows(con, f"""WITH {_LATEST}
                          SELECT r.campaign_id cid, l.status st, COUNT(DISTINCT r.person_id) n
                          FROM registrations r JOIN latest l ON l.registration_id=r.registration_id
                          JOIN people p ON p.person_id=r.person_id
                          WHERE p.person_type='external' AND r.registered_at<=:cut GROUP BY r.campaign_id, l.status""", {"cut": cut}):
        if r["cid"] in m:
            m[r["cid"]]["registered"] += r["n"]
            if r["st"] in ("confirmed", "cancelled", "waitlisted", "interested"):
                m[r["cid"]][r["st"]] += r["n"]
    for r in rows(con, """SELECT p.first_campaign_id cid, COUNT(DISTINCT c.person_id) n FROM checkins c JOIN people p ON p.person_id=c.person_id
                          WHERE c.result='admitted' AND c.verification='verified' AND p.person_type='external' AND c.occurred_at<=?
                          AND p.first_campaign_id IS NOT NULL GROUP BY p.first_campaign_id""", (cut,)):
        if r["cid"] in m:
            m[r["cid"]]["attended"] = r["n"]
    for r in rows(con, """SELECT i.campaign_id cid, i.event_type et, COUNT(DISTINCT CASE WHEN i.event_type='nurture_email_sent'
                          THEN i.interaction_id ELSE i.person_id END) n FROM interactions i JOIN people p ON p.person_id=i.person_id
                          WHERE p.person_type='external' AND i.occurred_at<=? AND i.event_type IN
                          ('nurture_email_sent','opted_out','event_question_submitted') GROUP BY i.campaign_id, i.event_type""", (cut,)):
        if r["cid"] in m:
            key = {"nurture_email_sent": "emails_sent", "opted_out": "opted_out", "event_question_submitted": "questions"}[r["et"]]
            m[r["cid"]][key] = r["n"]

    started = event_started(con, asof)
    plan = {r["campaign_id"]: r for r in rows(con, "SELECT * FROM plan_channels")}
    rules = {r["campaign_id"]: r for r in rows(con, "SELECT * FROM rules")}
    div = lambda a, b: (a / b) if b else None
    for cid, v in m.items():
        pl = plan.get(cid, {})
        v["expected_showup"] = pl.get("expected_showup")
        v["projected_attendees"] = v["attended"] if started else round(v["confirmed"] * (pl.get("expected_showup") or 0), 1)
        v["cost_per_registration"] = div(v["spend"], v["registered"])
        v["cost_per_confirmed"] = div(v["spend"], v["confirmed"])
        v["cost_per_attendee"] = div(v["spend"], v["projected_attendees"])
        v["cost_basis"] = "actual attended" if started else "projected (confirmed x expected show-up)"
        v["show_up_rate"] = div(v["attended"], v["confirmed"]) if started else None
        v["session_to_start"] = div(v["starts"], v["sessions"])
        v["start_to_registration"] = div(v["registered"], v["starts"])  # caveat: starts are anonymous events, not people
        v["identified_to_registered"] = div(v["registered"], v["identified"])
        v["registered_to_confirmed"] = div(v["confirmed"], v["registered"])
        v["opt_out_rate"] = div(v["opted_out"], v["emails_sent"])
        v["budget_used"] = div(v["spend"], v["budget_inr"])
    live = [v for v in m.values() if v["status"] == "active" and v["projected_attendees"]]
    port = (sum(v["spend"] for v in live) / sum(v["projected_attendees"] for v in live)) if live else None
    for cid, v in m.items():
        v["portfolio_cost_per_attendee"] = port
        v["decision"] = decide(v, rules.get(cid), started, port)
    out = list(m.values())
    if campaign_id:
        out = [v for v in out if v["campaign_id"] == campaign_id]
    return out


def decide(v, rule, started, portfolio=None):
    """Traffic-light decision. Returns {label, reasons[], tone, mode}.

    After the event starts: absolute thresholds on cost per attendee (slide 3: scale <= X, stop > Y).
    Before the event: registrations lag spend, so cost per attendee TO DATE is overstated and absolute thresholds
    would wrongly flag healthy channels. We therefore compare each channel with the portfolio's cost to date
    (SCALE <= 1.0x, STOP > 1.5x, otherwise CHANGE) and apply the absolute thresholds once attendance is known.
    """
    reasons = []
    if v["status"] != "active":
        return {"label": v["status"].upper(), "tone": "muted", "reasons": [f"Campaign is {v['status']}"], "mode": "n/a"}
    if not rule:
        return {"label": "NO RULE", "tone": "muted", "reasons": ["No thresholds defined"], "mode": "n/a"}
    cpa = v["cost_per_attendee"]
    if cpa is None:
        return {"label": "NO DATA", "tone": "muted", "reasons": ["Not enough data yet (no confirmed registrations / spend)"], "mode": "n/a"}
    label, tone = "CHANGE", "amber"
    if started or not portfolio:
        mode = "absolute"
        if cpa <= rule["scale_max"]:
            label, tone = "SCALE", "green"
            reasons.append(f"Cost per attendee INR {cpa:,.0f} <= scale threshold INR {rule['scale_max']:,.0f}")
        elif cpa > rule["stop_min"]:
            label, tone = "STOP", "red"
            reasons.append(f"Cost per attendee INR {cpa:,.0f} > stop threshold INR {rule['stop_min']:,.0f}")
        else:
            reasons.append(f"Cost per attendee INR {cpa:,.0f} sits between scale (<= {rule['scale_max']:,.0f}) and stop (> {rule['stop_min']:,.0f})")
    else:
        mode = "relative (pre-event)"
        ratio = cpa / portfolio
        if ratio <= 1.0:
            label, tone = "SCALE", "green"
        elif ratio > 1.5:
            label, tone = "STOP", "red"
        reasons.append(f"Early read: projected cost per attendee to date INR {cpa:,.0f} = {ratio:.2f}x the portfolio's INR {portfolio:,.0f} "
                       f"(SCALE <= 1.0x, STOP > 1.5x). Absolute thresholds apply once attendance is known, because registrations lag spend.")
    su = v["show_up_rate"] if started else v["expected_showup"]
    if su is not None and su < rule["showup_min"]:
        reasons.append(f"{'Show-up' if started else 'Expected show-up'} {su:.0%} < minimum {rule['showup_min']:.0%}")
        if label == "SCALE":
            label, tone = "CHANGE", "amber"
    if v["opt_out_rate"] is not None and v["opt_out_rate"] > rule["optout_max"]:
        reasons.append(f"Email opt-out rate {v['opt_out_rate']:.0%} > {rule['optout_max']:.0%}")
        if label == "SCALE":
            label, tone = "CHANGE", "amber"
    if v["budget_inr"] and v["budget_used"] is not None and v["budget_used"] > 1:
        reasons.append(f"Spend is {v['budget_used']:.0%} of the planned budget")
    return {"label": label, "tone": tone, "reasons": reasons, "mode": mode}


def totals(con, asof, metrics=None):
    cm = metrics or campaign_metrics(con, asof)
    cut = cutoff(asof)
    t = {k: sum(c[k] or 0 for c in cm) for k in ("reach", "clicks", "sessions", "starts", "impressions", "spend", "identified",
                                                 "registered", "confirmed", "cancelled", "waitlisted", "attended", "projected_attendees")}
    started = event_started(con, asof)
    # unattributed external attendees (walk-ins / event access) are real visitors but belong to no campaign
    w = one(con, """SELECT COUNT(DISTINCT c.person_id) n FROM checkins c JOIN people p ON p.person_id=c.person_id
                    WHERE c.result='admitted' AND c.verification='verified' AND p.person_type='external' AND c.occurred_at<=?
                    AND p.first_campaign_id IS NULL""", (cut,))["n"]
    t["walkin_attended"] = w
    t["attended_all_external"] = t["attended"] + w
    walk_assump = int(float(setting(con, "walkin_assumption", 150)))
    t["projected_total"] = t["attended_all_external"] if started else round(t["projected_attendees"] + walk_assump)
    t["cost_per_attendee"] = (t["spend"] / t["projected_total"]) if t["projected_total"] else None
    t["cost_per_registration"] = (t["spend"] / t["registered"]) if t["registered"] else None
    t["show_up_rate"] = (t["attended"] / t["confirmed"]) if (started and t["confirmed"]) else None
    t["event_started"] = started
    return t


def overview(con, asof):
    cm = campaign_metrics(con, asof)
    t = totals(con, asof, cm)
    tg = targets_at(con, asof)
    st = lambda k, d=None: float(setting(con, k, d))
    stages = [
        {"key": "reach", "label": "Reach (reported, overlapping)", "value": t["reach"]},
        {"key": "clicks", "label": "Clicks", "value": t["clicks"]},
        {"key": "sessions", "label": "Landing sessions", "value": t["sessions"]},
        {"key": "starts", "label": "Registration starts (anonymous events)", "value": t["starts"]},
        {"key": "identified", "label": "Identified people", "value": t["identified"]},
        {"key": "registered", "label": "Registered", "value": t["registered"]},
        {"key": "confirmed", "label": "Confirmed", "value": t["confirmed"]},
        {"key": "attended", "label": "Attended (external, verified)" if t["event_started"] else "Projected attendees", "value": t["attended_all_external"] if t["event_started"] else t["projected_total"]},
    ]
    for i, s in enumerate(stages):
        s["conv_from_prev"] = (s["value"] / stages[i - 1]["value"]) if i and stages[i - 1]["value"] else None
    ev = event_info(con)
    asof_dt = datetime.strptime(asof, "%Y-%m-%d")
    days_left = (datetime.strptime(ev["event_starts_at"][:10], "%Y-%m-%d") - asof_dt).days
    weeks_left = max(days_left, 0) / 7
    reg_gap = max((tg["registration_goal"] or 0) - t["registered"], 0)
    goals = [
        {"key": "identified", "label": "Official goal: identified external people", "actual": t["identified"], "goal": tg["identified_external_people_goal"]},
        {"key": "registered", "label": "Official goal: registered external people", "actual": t["registered"], "goal": tg["registration_goal"]},
        {"key": "visitors", "label": "Official goal: unique external visitors" if t["event_started"] else "Official goal: unique visitors (projected)",
         "actual": t["attended_all_external"] if t["event_started"] else t["projected_total"], "goal": tg["unique_external_visitors_goal"]},
        {"key": "spend", "label": "Approved marketing budget (INR)", "actual": t["spend"], "goal": tg["marketing_budget_inr"]},
        {"key": "base", "label": "OUR PLAN: base attendance target", "actual": t["attended_all_external"] if t["event_started"] else t["projected_total"], "goal": st("base_target", 2500)},
        {"key": "stretch", "label": "OUR PLAN: stretch attendance target", "actual": t["attended_all_external"] if t["event_started"] else t["projected_total"], "goal": st("stretch_target", 3000)},
    ]
    for g in goals:
        g["pct"] = (g["actual"] / g["goal"]) if g["goal"] else None
    bott = bottleneck(cm, t)
    return {"asof": asof, "targets": tg, "totals": t, "stages": stages, "goals": goals, "bottleneck": bott,
            "pace": {"days_to_event": days_left, "weeks_left": round(weeks_left, 1), "registration_gap": reg_gap,
                     "required_per_week": round(reg_gap / weeks_left) if weeks_left else None},
            "event": ev}


def bottleneck(cm, t):
    """Largest controllable leak: worst stage conversion vs the best channel, weighted by volume."""
    best = {}
    for key in ("identified_to_registered", "registered_to_confirmed"):
        vals = [c[key] for c in cm if c[key] is not None and c["status"] == "active"]
        best[key] = max(vals) if vals else None
    leaks = []
    for c in cm:
        for key, lab, base in (("identified_to_registered", "identified -> registered", "identified"), ("registered_to_confirmed", "registered -> confirmed", "registered")):
            if c[key] is not None and best[key]:
                lost = (best[key] - c[key]) * c[base]
                if lost > 0:
                    leaks.append({"campaign_id": c["campaign_id"], "campaign": c["campaign_name"], "stage": lab, "rate": c[key],
                                  "best_rate": best[key], "people_lost_vs_best": round(lost)})
    leaks.sort(key=lambda x: -x["people_lost_vs_best"])
    show = [c for c in cm if c["show_up_rate"] is not None]
    if show:
        bestsu = max(c["show_up_rate"] for c in show)
        for c in show:
            lost = (bestsu - c["show_up_rate"]) * c["confirmed"]
            if lost > 0:
                leaks.append({"campaign_id": c["campaign_id"], "campaign": c["campaign_name"], "stage": "confirmed -> attended", "rate": c["show_up_rate"],
                              "best_rate": bestsu, "people_lost_vs_best": round(lost)})
        leaks.sort(key=lambda x: -x["people_lost_vs_best"])
    return leaks[:5]


def weekly_registrations(con, asof, campaign_id=None):
    cut = cutoff(asof)
    q = """SELECT date(r.registered_at,'weekday 0','-6 days') wk, COUNT(DISTINCT r.person_id) n FROM registrations r
           JOIN people p ON p.person_id=r.person_id WHERE p.person_type='external' AND r.registered_at<=? {w} GROUP BY wk ORDER BY wk"""
    args = [cut]
    w = ""
    if campaign_id:
        w = "AND r.campaign_id=?"; args.append(campaign_id)
    data = rows(con, q.format(w=w), args)
    tg = targets_at(con, asof)
    cum = 0
    for d in data:
        cum += d["n"]; d["cumulative"] = cum
    return {"weeks": data, "registration_goal": tg["registration_goal"]}


def funnel_for(con, asof, campaign_id):
    cm = campaign_metrics(con, asof, campaign_id)
    return cm[0] if cm else None


# ---------------------------------------------------------------- decision support
def simulate(con, spend_by_campaign, scenario="base"):
    """attendees_c = last_year_attendees * (spend / last_year_spend) ** exponent * quality (assumption-driven, see README)."""
    plan = {r["campaign_id"]: r for r in rows(con, "SELECT * FROM plan_channels")}
    camps = {r["campaign_id"]: r["campaign_name"] for r in rows(con, "SELECT campaign_id, campaign_name FROM campaigns")}
    out, total = [], 0.0
    for cid, pl in plan.items():
        s = float(spend_by_campaign.get(cid, pl["last_year_spend"]))
        qual = {"last_year": 1.0, "base": pl["base_quality"], "stretch": pl["stretch_quality"]}.get(scenario, 1.0)
        a = pl["last_year_attendees"] * ((s / pl["last_year_spend"]) ** pl["exponent"] if s > 0 else 0) * qual
        out.append({"campaign_id": cid, "campaign": camps[cid], "spend": s, "attendees": round(a, 1), "last_year_spend": pl["last_year_spend"],
                    "last_year_attendees": pl["last_year_attendees"], "exponent": pl["exponent"], "quality": qual,
                    "marginal_vs_last_year": ((s - pl["last_year_spend"]) / (a - pl["last_year_attendees"])) if abs(a - pl["last_year_attendees"]) > 0.5 else None})
        total += a
    extras = {"last_year": {"walk_ins": 125, "win_back": 0, "form_completion": 0, "flex": 0},
              "base": {"walk_ins": 150, "win_back": 60, "form_completion": 0, "flex": 20},
              "stretch": {"walk_ins": 200, "win_back": 100, "form_completion": 126, "flex": 25}}.get(scenario, {"walk_ins": 125})
    spend_total = sum(o["spend"] for o in out)
    grand = total + sum(extras.values())
    return {"scenario": scenario, "channels": out, "campaign_attendees": round(total), "extras": extras,
            "total_attendees": round(grand), "total_spend": spend_total,
            "blended_cost_per_attendee": spend_total / grand if grand else None,
            "note": "Scaling exponents, quality gains and extras are ASSUMPTIONS from the Part-1 deck, not estimated from data."}


def recommendations(con, asof):
    cm = campaign_metrics(con, asof)
    started = event_started(con, asof)
    recs = []
    active = [c for c in cm if c["status"] == "active" and c["cost_per_attendee"] is not None]
    for c in sorted(active, key=lambda c: -(c["cost_per_attendee"] or 0)):
        d = c["decision"]
        if d["label"] == "STOP":
            recs.append({"campaign_id": c["campaign_id"], "action": "STOP / cut", "priority": "high",
                         "title": f"Cut {c['campaign_name']} to zero or the minimum and move the budget to SCALE channels",
                         "evidence": "; ".join(d["reasons"]), "freed_inr": max((c["budget_inr"] or 0) - c["spend"], 0)})
        elif d["label"] == "CHANGE":
            recs.append({"campaign_id": c["campaign_id"], "action": "CHANGE", "priority": "medium",
                         "title": f"Change tactics on {c['campaign_name']} (narrow audience / fix quality) before adding spend",
                         "evidence": "; ".join(d["reasons"])})
        elif d["label"] == "SCALE":
            recs.append({"campaign_id": c["campaign_id"], "action": "SCALE", "priority": "medium",
                         "title": f"Scale {c['campaign_name']}: add budget / more colleges while cost per attendee holds",
                         "evidence": "; ".join(d["reasons"])})
    ov_t = totals(con, asof, cm)
    if ov_t["waitlisted"] + ov_t["cancelled"] > 0:
        recs.append({"campaign_id": None, "action": "RECOVER", "priority": "high",
                     "title": f"Win back {ov_t['waitlisted']} waitlisted and {ov_t['cancelled']} cancelled registrations",
                     "evidence": "Waitlisted/cancelled/interested-only registrations had 0% attendance in the full-period data."})
    return {"asof": asof, "event_started": started, "recommendations": recs}


# ---------------------------------------------------------------- diagnosis
import math
from statistics import median


def _verdict(value, ref, lower_is_better, tol=0.10):
    if value is None or ref is None or ref == 0:
        return "n/a"
    rel = (value - ref) / abs(ref)
    if abs(rel) <= tol:
        return "in line"
    better = (rel < 0) if lower_is_better else (rel > 0)
    return "better" if better else "worse"


def diagnose(con, asof, campaign_id):
    """Why is this campaign performing the way it is? Compares every funnel/cost metric with the portfolio, splits the cost-per-attendee gap
    into 'acquisition cost' vs 'conversion to attendance', checks recent pace, and labels what is evidence vs assumption."""
    cm = campaign_metrics(con, asof)
    me = next((c for c in cm if c["campaign_id"] == campaign_id), None)
    if not me:
        return {"error": f"unknown campaign_id {campaign_id}"}
    started = event_started(con, asof)
    pool = [c for c in cm if c["status"] == "active" and c["registered"] > 0]
    if me not in pool:
        pool.append(me)

    def val(c, key):
        if key == "show_up":
            return c["show_up_rate"] if started else c["expected_showup"]
        if key == "att_per_reg":
            return (c["projected_attendees"] / c["registered"]) if c["registered"] else None
        return c.get(key)

    metrics = [("cost_per_attendee", True, "Cost per attendee"), ("cost_per_registration", True, "Cost per registration"),
               ("identified_to_registered", False, "Identified -> registered"), ("registered_to_confirmed", False, "Registered -> confirmed"),
               ("show_up", False, "Show-up (actual)" if started else "Expected show-up (assumption)"), ("opt_out_rate", True, "Email opt-out rate"),
               ("session_to_start", False, "Sessions -> registration starts")]
    comp = []
    for key, low_better, label in metrics:
        vals = [(val(c, key), c) for c in pool if val(c, key) is not None]
        if not vals or val(me, key) is None:
            continue
        ref = median(v for v, _ in vals)
        best_v, best_c = (min(vals, key=lambda x: x[0]) if low_better else max(vals, key=lambda x: x[0]))
        ranked = sorted(vals, key=lambda x: x[0], reverse=not low_better)
        rank = [c["campaign_id"] for _, c in ranked].index(campaign_id) + 1 if any(c["campaign_id"] == campaign_id for _, c in ranked) else None
        comp.append({"metric": label, "key": key, "value": val(me, key), "portfolio_median": ref, "best": {"campaign": best_c["campaign_name"], "value": best_v},
                     "rank": f"{rank} of {len(ranked)}" if rank else None, "verdict": _verdict(val(me, key), ref, low_better)})

    # cost per attendee = cost per registration / attendees per registration  -> which factor explains the gap to the median channel?
    decomposition = None
    a, r = val(me, "cost_per_registration"), val(me, "att_per_reg")
    refa = median([val(c, "cost_per_registration") for c in pool if val(c, "cost_per_registration")] or [None]) if any(val(c, "cost_per_registration") for c in pool) else None
    refr = median([val(c, "att_per_reg") for c in pool if val(c, "att_per_reg")] or [None]) if any(val(c, "att_per_reg") for c in pool) else None
    if a and r and refa and refr:
        ga, gr = math.log(a / refa), -math.log(r / refr)
        tot = ga + gr
        share_a = (ga / tot) if abs(tot) > 1e-9 else None
        decomposition = {
            "formula": "cost per attendee = cost per registration / attendees per registration",
            "this_channel": {"cost_per_registration": a, "attendees_per_registration": r},
            "portfolio_median": {"cost_per_registration": refa, "attendees_per_registration": refr},
            "gap_vs_median_pct": round((a / r) / (refa / refr) * 100 - 100, 1),
            "share_of_gap_from_acquisition_cost": round(share_a, 2) if share_a is not None else None,
            "share_of_gap_from_conversion_to_attendance": round(1 - share_a, 2) if share_a is not None else None,
            "main_driver": None if share_a is None else (
                ("acquisition cost (paying more per registration)" if share_a >= 0.5 else "conversion to attendance (fewer registrants turn into attendees)") if tot > 0 else
                ("lower acquisition cost (paying less per registration)" if share_a >= 0.5 else "stronger conversion to attendance (more registrants turn into attendees)")),
            "direction": None if share_a is None else ("worse than median" if tot > 0 else "better than median"),
            "note": "Shares use log-ratios against the portfolio median; if the channel is better than the median the 'gap' is negative (an advantage).",
        }

    # recent pace: last 3 weeks vs the 3 before (registrations by this channel)
    wk = weekly_registrations(con, asof, campaign_id)["weeks"]
    trend = {"available": False, "note": "fewer than 6 weeks of history"}
    if len(wk) >= 6:
        last3, prev3 = sum(w["n"] for w in wk[-3:]), sum(w["n"] for w in wk[-6:-3])
        trend = {"available": True, "last_3_weeks": last3, "previous_3_weeks": prev3,
                 "change_pct": round((last3 / prev3 - 1) * 100, 1) if prev3 else None,
                 "note": "the final week may be partial, so treat a small drop as noise"}

    evidence = [f"{me['registered']} registered / {me['confirmed']} confirmed people back these rates" + (" (small sample, interpret with care)" if me["registered"] < 100 else "")]
    assumptions = []
    if not started:
        assumptions.append("Attendance is PROJECTED from expected show-up taken from the previous run, not observed yet.")
        assumptions.append("Cost per attendee to date is overstated early because registrations keep arriving after spend.")
    assumptions.append("Associations only: this analysis shows where and how much, not why (no web/UX or audience-quality data).")
    worse = [c["metric"] for c in comp if c["verdict"] == "worse"]
    better = [c["metric"] for c in comp if c["verdict"] == "better"]
    return {"asof": asof, "campaign_id": campaign_id, "campaign": me["campaign_name"], "decision": me["decision"], "event_started": started,
            "headline": f"{me['campaign_name']}: {me['decision']['label']}; worse than portfolio median on {', '.join(worse) or 'nothing'}; better on {', '.join(better) or 'nothing'}.",
            "vs_portfolio": comp, "cost_decomposition": decomposition, "recent_pace": trend, "evidence": evidence, "assumptions": assumptions}
