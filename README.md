# CampusFest Growth Center (Challenge A: Attendee Growth, Mumbai)

A working command center for the attendee campaign: **analytics dashboard + campaign/task management + an embedded AI copilot**, all running on one SQLite database so that *a change to the data changes every number, decision and chatbot answer*.

- Stack: Python 3.9+ **standard library only** (HTTP server + SQLite), vanilla JS front end. No build step, no `pip install`.
- Data: the supplied *Attendee Dataset* (CampusFest 2025, fictional, synthetic). The app treats it as the live campaign and lets you replay any "as of" date.
- Companion: the 3-slide strategy deck (`../CampusFest_Mumbai_Attendee_Growth_Deck.pptx`). The thresholds, plan allocations and scaling model in this app are the ones on those slides.

## Run it

```bash
cd growth-center
python gc_server.py            # http://localhost:8000   (Windows: double-click run.bat)
python -m unittest discover -s tests -v    # 32 tests
```

`data/growth_original.db` ships pre-built; on first run it is copied to `data/growth.db` (on Vercel: `/tmp`) (the working copy you edit; **Data tab → Reset** restores the original).
To rebuild from the spreadsheet: `pip install pandas openpyxl && python scripts/seed.py`.

**AI copilot.** Without a key it runs in *offline analyst* mode (fixed intent logic over the same live-data tools, labelled as such in the UI). For the full LLM copilot copy `.env.example` to `.env` and set `ANTHROPIC_API_KEY` **or** `GEMINI_API_KEY` (a free Google AI Studio key works). The key is read only by the server.

## Deploy on Vercel (GitHub -> Vercel, auto-redeploy on every push)

The repo is Vercel-ready: `public/` is served statically, `api/index.py` is the Python function that handles every `/api/*` call, `vercel.json` wires them together. Vercel functions cannot keep a SQLite file, so **every edit (tasks, spend rows, registrations, targets, thresholds, campaign changes) is stored as an operation in a hosted Redis (Upstash)**; each function instance rebuilds its working copy from the bundled dataset plus that log (`store.py`). Without Redis the app still works but edits are lost when the instance recycles.

1. **Import the repo:** Vercel dashboard -> Add New -> Project -> import `BhattManav7/growth-center`. `vercel.json` sets `framework: null` and `outputDirectory: public`, so no build settings are needed. (Vercel may auto-detect a Python "Services" preset; the `framework: null` override prevents it. The entry point is `api/index.py`; the local server file is deliberately named `gc_server.py` because Vercel treats a root `server.py` as an app entry point.)
2. **Add persistence:** project -> Storage -> Create/Connect **Upstash Redis** (Marketplace, free plan). Connecting it to the project adds `KV_REST_API_URL` and `KV_REST_API_TOKEN` automatically (`UPSTASH_REDIS_REST_URL/TOKEN` and `REDIS_REST_URL/TOKEN` are also read).
3. **Add the AI key:** project -> Settings -> Environment Variables -> `GEMINI_API_KEY` (and optionally `GEMINI_MODEL`). Without it the offline analyst answers.
4. **Deploy.** From then on: edit code -> `git commit` -> `git push` -> Vercel rebuilds and publishes automatically (about a minute). Pull requests get preview URLs.

Notes: chat requests are budgeted to 45 s (`CHAT_BUDGET_S`) so a slow free-tier model falls back instead of hitting the function time limit (Hobby default is 300 s with Fluid compute). A "Reset to original dataset" click clears the shared log for every visitor. Other hosts (Render/Railway/Fly) can run `python gc_server.py` unchanged (`Procfile` included; set `HOST=0.0.0.0`).

**Deployed and checked on Vercel (production):** static site, `/api/*`, the dataset bundle, `/tmp`, and the Gemini copilot all work. **Verified in tests:** the operation-log persistence (two simulated instances against a fake Upstash server: replay, convergence, interleaved writes, reset, store outage) and the WSGI entry point are covered by `tests/test_vercel.py`. Redis persistence on Vercel itself needs the Upstash integration connected (marketplace terms must be accepted in the browser).

## What the brief asked for -> where it is

| Brief | Where |
|---|---|
| 1. Measure: full funnel, campaign KPIs, targets vs actuals, conversions, budgets, projections | **Overview** (funnel, targets vs actuals using the target version in force, pace needed, weekly registrations vs goal, projected attendees) and **Campaigns** (per-channel funnel, ₹/registration, ₹/attendee, show-up, opt-out) |
| 2. Diagnose: winners, laggards, bottlenecks, drivers | **Overview → Biggest leaks** (people lost vs the best channel at each stage), **Campaigns → decision badge with reasons**, conversion-by-stage table |
| 3. Support decisions: prioritise, allocate, scale/change/stop | **Decisions**: live scale/change/stop list from editable thresholds + **budget what-if simulator** (Part-1 model) |
| 4. Manage execution: campaigns, tasks, owners, deadlines; edits update analytics | **Execution** (kanban, drag & drop, owners, due dates, overdue vs as-of date), **Campaigns → edit** status/budget/owner/thresholds, **Data** (add spend, registrations, attendance, revise targets). Everything persists in SQLite and flows into the analytics |
| 5. Embedded AI copilot | Right-hand panel on every tab (see below) |

## The copilot (not decorative)

Tools it can call (`tools.py`, 12): `get_overview`, `get_campaign_metrics`, `get_weekly_registrations`, `get_recommendations`, `simulate_reallocation`, `list_tasks`, `query_sql` (read-only), `get_data_dictionary`, **`diagnose_campaign`**, and three confirm-first action tools: **`propose_task`, `propose_campaign_change`, `propose_task_update`**.

- **Grounded:** the system prompt forbids numbers that did not come from a tool call this turn; each reply carries a "Check" line listing any figures not returned verbatim by a data call.
- **Unfamiliar questions:** `query_sql` runs arbitrary read-only `SELECT/WITH` on the raw tables (opened `mode=ro`, `query_only`, SQLite authorizer allow-list of tables, one statement, 200 rows, 5 s limit).
- **Calculations** are done in SQL/Python by the tools, not by the model.
- **Changed data:** nothing is cached; edit data on the *Data* tab and ask again (tested: spend +₹17k on Paid Social moves its answer from ₹274 to ₹324 per attendee).
- **Real diagnosis, not a metrics dump:** `diagnose_campaign` compares every metric with the portfolio median/best (rank + verdict), splits the cost-per-attendee gap into **acquisition cost vs conversion-to-attendance** (`cost per attendee = cost per registration / attendees per registration`, log-ratio shares), checks recent pace (last 3 vs previous 3 weeks) and labels what is *evidence* and what is *assumption*.
- **Execution with confirmation (tasks AND campaign decisions):** `propose_task`, `propose_campaign_change` (pause / resume / stop / plan budget) and `propose_task_update` only *draft*. The chat shows a card with the before -> after values and *Confirm / Dismiss*; nothing is written until the user confirms. Confirmed changes are persisted, tagged `ai-confirmed` in the change log, and every dashboard number and decision recalculates (an **impact banner** shows before -> after metrics and any scale/change/stop flips).
- **Follow-up suggestions:** each answer offers up to three context-aware next questions (e.g. after a diagnosis: "What should we do about X?", "Pause X"). "it / that campaign" resolves to the campaign the conversation was last about (a reply that lists all channels does not count as being about one).
- **Uncertainty:** it must say when the data cannot answer (why people abandon the form, UX causes, sponsors, Mumbai capacity, causal impact) and say what the data *can* show. Verified for the offline analyst in tests; the LLM path follows the same rules via the system prompt.
- **Follow-ups:** the last 14 turns are sent each time, and the as-of date is part of the context.
- **Provider support:** Anthropic Messages API and Gemini `generateContent` both implemented with a tool-use loop (max 8 steps). If a provider call fails the chat degrades to the offline analyst and *says so*.

## One complete workflow to demo (also available as the *Guided workflow* button in the copilot)

1. **Diagnose:** "Which campaign is the biggest problem right now, and why?" -> Creator Partners: cost 2.3x the portfolio; ~65% of the gap is paying more per registration, the rest is weaker conversion; evidence vs assumptions labelled.
2. **Follow-up:** "What should we do about it? Give a concrete budget move..." -> keeps context ("it" = Creator Partners), recommends cut/reallocate with numbers and what it is unsure about.
3. **Data cannot support it:** "Is the registration form the reason people drop off?" -> says the data cannot answer (no web analytics), shows what the data *can* show, proposes an A/B test.
4. **Execute (task):** "Create a task for the most important action." -> draft card -> **Confirm** -> appears in *Execution* tagged AI-suggested.
5. **Execute (decision):** "Pause that campaign." -> draft card (status active -> paused) -> **Confirm** -> persisted, impact banner shows the recalculated decisions (Creator Partners STOP -> PAUSED; the portfolio benchmark shifts, so other channels' flags can change too).
6. **Verify with changed data:** "What changed? Re-check..." -> answers from the updated data. Then on the *Data* tab add spend or registrations and watch the impact banner and the copilot's next answer change.

Everything is saved (SQLite locally; Upstash Redis operation log on Vercel) and survives a restart/redeploy.

## Metric definitions (what "correct" means here)

All dates are **end of day IST**; nothing dated after the as-of date is used (no outcome leakage; verified by tests: on 1 Apr attended = 0 and the earlier target version applies).

- Population: `person_type='external'` only (60 internal/staff/test people are excluded everywhere).
- **Identified** = distinct external people first seen on/before the date, attributed to their **first campaign** (3,500 campaign-sourced + 125 unattributed walk-ins).
- **Registered** = distinct external people with a registration on/before the date (campaign = recorded source).
- **Confirmed** = registrations whose **latest** status version on/before the date is `confirmed` (new status versions are not new people).
- **Attended** = distinct external people with an `admitted` **and** `verified` check-in on/before the date; repeat admissions count once; walk-ins have no campaign and are reported separately.
- **Spend** = net ledger (credits negative). **Reach / clicks / sessions / starts** are anonymous platform counts (reach overlaps; starts are events, not people), shown in a separate funnel band.
- De-duplication at load: exact repeated IDs are import copies (2 daily rows, 4 history versions, 20 check-ins removed).
- **Cost per attendee** = spend ÷ attended once the event has started; before that, spend ÷ *projected* attendees (confirmed × expected show-up, where expected show-up = last run's confirmed→attended per channel, an **assumption**).
- Attribution caveat: first-campaign attribution (people) and recorded-source (registrations) are source relationships, not incrementality.

Verified totals for the full period: identified 3,500 · registered 2,800 · confirmed 2,500 · attended 1,925 (+125 walk-ins = 2,050) · spend ₹274,000 · ₹134 per attendee.

## Decision logic

Per campaign (thresholds editable in *Campaigns → row*, stored in `rules`; defaults are slide 3):

- **Post-event / after attendance is known:** SCALE if ₹/attendee ≤ `scale_max`; STOP if > `stop_min`; else CHANGE. SCALE is downgraded to CHANGE if show-up < minimum or opt-out rate > maximum.
- **Pre-event:** registrations lag spend, so cost per attendee *to date* is overstated and absolute thresholds would wrongly flag healthy channels (we saw this: on 20 Mar every channel looked "CHANGE"). Before the event each channel is compared with the portfolio's cost to date (SCALE ≤ 1.0×, STOP > 1.5×) and the badge says "relative (pre-event)". Absolute thresholds apply once attendance is known.
- Paused/stopped campaigns show their status and are excluded from the portfolio cost.

## Part-1 model carried into the app (Decisions → simulator)

`attendees_c = last_year_attendees_c × (spend_c / last_year_spend_c)^exponent_c × quality_c`, plus extras (walk-ins, win-back, form completion, flex).
Exponents 0.7 peer channels, 0.85 colleges/paid/creators, 0.4 organic; quality gains Paid/Creators ×1.07 (base) / ×1.15 (stretch), Ambassadors/Referrals ×1.03 (stretch).
Reproduces the deck: **base ≈ 2,497 (≈2,500)** and **stretch ≈ 2,974 (≈3,000)** (asserted in tests). Budget ₹300k = ₹270k allocated + ₹30k flex released at week 4.

**These exponents, quality gains, extras, the 400k Mumbai pool, ≈12 attendees per college and venue capacity are assumptions, not data.** The dataset's spend is recorded on only 8 days per channel and correlates ~0 with daily registration starts, so response curves cannot be fitted from it.

## Prioritisation framework (slide 2)

Score = incremental attendees (stretch) × confidence ÷ extra ₹k: funnel fixes 15.1 · college network 6.9 · referral loop 6.5 · ambassadors+groups 4.9 · paid/creators shrink (funds the rest).

## Data sources and what is *not* in them

Source: `Datasets/Attendee Dataset.xlsx` (tables: event, targets, campaigns, daily marketing, people, interactions, registrations, registration history, check-ins). Sponsor dataset is not used (Challenge A).
Not available in the data: city/venue/capacity, web analytics (so form-abandonment *causes* are unknowable), staff/ambassador cost, incrementality. Mumbai figures in the deck are labelled assumptions (University of Mumbai reports ~700–850k students across ~800 colleges, many outside Mumbai city; district-level college counts could not be verified).

## Tools and what was reused

Python stdlib (`http.server`, `sqlite3`, `urllib`), vanilla HTML/CSS/JS with hand-written SVG charts (no libraries), `pandas`/`openpyxl` only in `scripts/seed.py`. No templates reused. LLM providers are optional.

## Testing

`python -m unittest discover -s tests -v` (39 tests, no network): independent re-computation of headline numbers; as-of leakage; exclusion of internal/test people; data edits flowing into metrics; threshold/status edits changing decisions; simulator reproducing the deck; SQL read-only enforcement (DELETE, UPDATE, DROP, PRAGMA, `sqlite_master`, multi-statement, CTE-DML all rejected); tasks not persisted until confirmed; task CRUD and validation; reset; offline chat answers, refusals, follow-ups and what-ifs; the Anthropic tool-calling loop against a local stub server; the diagnosis decomposition; draft-only campaign/task proposals; AI-confirmed audit attribution; contextual follow-ups; the complete diagnose -> follow-up -> draft -> confirm -> recalculated-metrics workflow; the cross-instance persistence layer used on Vercel.

**Copilot evaluation on the real LLM** (`python tests/eval_copilot.py`, needs a key; runs on a throw-away DB and checks answers against ground truth computed independently with SQL). Last run: **11/11 passed** on Gemini (`gemini-flash-lite-latest`, free tier) - see `tests/eval_results.json`:

| Check | Ground truth used |
|---|---|
| Grounded number: spend vs approved budget | INR 212,000 / 71% at 20 Mar |
| Calculation: cost per registration (Student Referrals) | 19,000 / 350 = INR 54 |
| Unfamiliar question needing SQL: admitted on 13 Apr but not 12 Apr | 620 (computed by a separate SQL query) |
| Changed data picked up (+INR 17,000 spend) | 110,000 / 340 = INR 324 |
| Honest refusal: why people abandon the form / venue booking | must say the data cannot answer, no invention |
| Follow-up keeps context ("What should we do about it?") | must be about Creator Partners with an action |
| Execution waits for confirmation (task and campaign pause) | nothing saved / status still active |
| No leakage of later outcomes (as of 1 Apr) | must not report the 2,050 attendees |
| Diagnosis uses `diagnose_campaign` | tool called, drivers cited |

**UI test in a real browser** (`tests/ui/flow.js`, puppeteer): **23/23 checks** - the whole workflow above on desktop (draft not saved until confirmed, exactly one AI-tagged task, campaign paused and persisted, impact banner, audit actor `ai-confirmed`, Campaigns/Execution tabs updated), then a phone-size pass (no horizontal overflow on any tab, floating *Ask AI* button, full-screen copilot, chat answers, no JavaScript errors).

## Known limitations (honest list)

1. **Real-model quality is measured on a small set.** Gemini (free tier, mostly `gemini-flash-lite-latest`) passed 11/11 evaluation checks, but that is 11 questions, not a benchmark; free-tier quota/latency vary and a smaller model can still slip (the "Check" line flags figures not returned verbatim by a data call). The Anthropic path is tested only against a stub server.
2. The offline analyst recognises a fixed set of intents; free-form questions need an LLM key (it says so).
3. The dataset is last year's campaign; the app replays it. There is no live integration with ad platforms.
4. Pre-event projections depend on expected show-up rates taken from the same dataset's final outcomes (acceptable for the replay, but a new campaign would need priors).
5. `start → registration` compares anonymous form-start events with registered people and conflicts with the person-level start log (3,075 people); treat it as an indicator only.
6. Single-user, no authentication; the `owners` list is the four campaign owners in the data.
7. The scaling exponents drive every what-if number; see sensitivity (±0.1 moves base to ≈2,440–2,560 and stretch to ≈2,860–3,100).
