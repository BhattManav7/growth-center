/* CampusFest Growth Center - vanilla JS, no build step. */
const $ = (s, r = document) => r.querySelector(s);
const $$ = (s, r = document) => [...r.querySelectorAll(s)];
const esc = s => String(s ?? '').replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
const fmt = n => n == null ? '–' : Math.round(n).toLocaleString('en-IN');
const inr = n => n == null ? '–' : '₹' + Math.round(n).toLocaleString('en-IN');
const pct = n => n == null ? '–' : Math.round(n * 100) + '%';
const TABS = [['overview', 'Overview'], ['campaigns', 'Campaigns'], ['decisions', 'Decisions'], ['execution', 'Execution'], ['data', 'Data']];
const S = { tab: 'overview', asof: null, meta: null, chat: [], simSpend: null, simScenario: 'base', filters: { owner: '', campaign: '', done: false } };

async function api(path, opts = {}) {
  const r = await fetch(path, { method: opts.method || 'GET', headers: { 'Content-Type': 'application/json' }, body: opts.body ? JSON.stringify(opts.body) : undefined });
  const j = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(j.error || r.statusText);
  return j;
}
function toast(msg, err) {
  const t = $('#toast'); t.textContent = msg; t.className = 'toast' + (err ? ' err' : ''); clearTimeout(toast.t);
  toast.t = setTimeout(() => t.classList.add('hidden'), 3200);
}
const guard = fn => async (...a) => { try { await fn(...a); } catch (e) { toast(e.message, true); } };
function modal(html) { const m = $('#modal'); m.innerHTML = `<div class="mbox">${html}</div>`; m.classList.remove('hidden'); m.onclick = e => { if (e.target === m) closeModal(); }; }
function closeModal() { $('#modal').classList.add('hidden'); $('#modal').innerHTML = ''; }
const tone = t => ({ green: 'b-green', red: 'b-red', amber: 'b-amber', muted: 'b-muted' }[t] || 'b-muted');
const card = (title, body, cls = '') => `<section class="card ${cls}"><span class="chip">${esc(title)}</span>${body}</section>`;
const bar = (p, cls = '') => `<div class="bar ${cls}"><i style="width:${Math.max(0, Math.min(100, (p || 0) * 100))}%"></i></div>`;

/* ---------------------------------------------------------------- shell */
function renderTabs() {
  $('#tabs').innerHTML = TABS.map(([k, l]) => `<button class="tab ${S.tab === k ? 'on' : ''}" data-tab="${k}">${l}</button>`).join('');
  $$('#tabs .tab').forEach(b => b.onclick = () => { S.tab = b.dataset.tab; location.hash = S.tab; renderTabs(); render(); });
}
function dayIndex(d) { return Math.round((new Date(d) - new Date(S.meta.bounds.min)) / 864e5); }
function dayAt(i) { const d = new Date(S.meta.bounds.min); d.setDate(d.getDate() + Number(i)); return d.toISOString().slice(0, 10); }
function setAsof(d, rerender = true) {
  const b = S.meta.bounds; d = d < b.min ? b.min : d > b.max ? b.max : d; S.asof = d;
  $('#asof-date').value = d; $('#asof-range').value = dayIndex(d);
  $$('#jumps button').forEach(b => b.classList.toggle('blue', b.dataset.d === d));
  const ev =b.event_start.slice(0, 10), left = Math.round((new Date(ev) - new Date(d)) / 864e5);
  $('#asof-note').textContent = left > 0 ? `${left} days to event (${ev})` : (d <= b.event_end.slice(0, 10) ? 'Event in progress' : 'Event finished');
  if (rerender) render();
}
function initShell() {
  const b = S.meta.bounds;
  const di = $('#asof-date'); di.min = b.min; di.max = b.max;
  const rg = $('#asof-range'); rg.max = dayIndex(b.max);
  let t; rg.oninput = () => { setAsofSoft(dayAt(rg.value)); clearTimeout(t); t = setTimeout(() => render(), 150); };
  di.onchange = () => di.value && setAsof(di.value);
  $('#jumps').innerHTML = [['Mid-campaign', '2025-03-20'], ['Pre-event', '2025-04-11'], ['After event', b.max]].map(([l, d]) => `<button class="btn small" data-d="${d}">${l}</button>`).join('');
  $$('#jumps button').forEach(x => x.onclick = () => setAsof(x.dataset.d));
  $('#copilot-toggle').onclick = () => toggleCopilot();
  $('#co-fab').onclick = () => toggleCopilot(true);
  $('#co-close').onclick = () => toggleCopilot(false);
  document.addEventListener('keydown', e => { if (e.key === 'Escape' && $('#copilot').classList.contains('open')) toggleCopilot(false); });
  $('#co-mode').textContent = ({ anthropic: 'Claude · tool-calling on live data', gemini: 'Gemini · tool-calling on live data', offline: 'Offline analyst · live data, fixed logic' })[S.meta.llm_mode];
}
function setAsofSoft(d) { S.asof = d; $('#asof-date').value = d; setAsof(d, false); }

/* Copilot: docked panel on desktop; slide-over opened by the floating button on tablets/phones. */
const isSmall = () => window.matchMedia('(max-width:1100px)').matches;
function toggleCopilot(force) {
  const c = $('#copilot');
  if (isSmall()) {
    const open = force === undefined ? !c.classList.contains('open') : force;
    c.classList.toggle('open', open); document.body.classList.toggle('noscroll', open);
    if (open) setTimeout(() => { const b = $('#co-msgs'); b.scrollTop = b.scrollHeight; }, 50);
  } else c.classList.toggle('collapsed', force === undefined ? undefined : !force);
}
window.addEventListener('resize', () => { if (!isSmall()) { $('#copilot').classList.remove('open'); document.body.classList.remove('noscroll'); } });

/* Wide tables scroll sideways inside their card instead of stretching the page. */
function wrapTables(root) {
  $$('table', root).forEach(t => {
    if (t.parentElement.classList.contains('tscroll')) return;
    const w = document.createElement('div'); w.className = 'tscroll'; t.replaceWith(w); w.appendChild(t);
  });
}

async function render() {
  const m = $('#main'); m.style.opacity = .6;
  try { await ({ overview, campaigns, decisions, execution, data: dataTab }[S.tab])(m); } catch (e) { m.innerHTML = `<div class="callout warn">Error: ${esc(e.message)}</div>`; }
  wrapTables(m);
  if (S.impact) { m.insertAdjacentHTML('afterbegin', impactHtml()); const x = $('#impact-x'); if (x) x.onclick = () => { S.impact = null; render(); }; }
  m.style.opacity = 1;
}

/* Visible proof that data changes flow into the analytics: snapshot before/after any change and show the difference. */
async function snap() {
  const [o, c] = await Promise.all([api(`/api/overview?asof=${S.asof}`), api(`/api/campaigns?asof=${S.asof}`)]);
  return { o, c: c.campaigns };
}
function impactOf(a, b, label) {
  const ta = a.o.totals, tb = b.o.totals, rows = [];
  const add = (name, x, y, f) => { if (x !== y && !(x == null && y == null) && !(typeof x === 'number' && typeof y === 'number' && Math.abs(x - y) < 1e-9)) rows.push(`${name} ${f(x)} → <b>${f(y)}</b>`); };
  add('Spend', ta.spend, tb.spend, inr); add('Registered', ta.registered, tb.registered, fmt); add('Confirmed', ta.confirmed, tb.confirmed, fmt);
  add(ta.event_started ? 'Attended' : 'Projected attendees', ta.event_started ? ta.attended_all_external : ta.projected_total, tb.event_started ? tb.attended_all_external : tb.projected_total, fmt);
  add('Cost / attendee', ta.cost_per_attendee, tb.cost_per_attendee, inr);
  const dec = [];
  b.c.forEach(cb => { const ca = a.c.find(x => x.campaign_id === cb.campaign_id); if (ca && ca.decision.label !== cb.decision.label) dec.push(`${esc(cb.campaign_name)}: ${ca.decision.label} → <b>${cb.decision.label}</b>`); });
  return { label, rows, dec, at: new Date().toLocaleTimeString() };
}
function impactHtml() {
  const i = S.impact;
  return `<div class="impact"><div><b>${esc(i.label)}</b> <span class="muted small">(${esc(i.at)}, saved)</span><br>${i.rows.length ? i.rows.join(' · ') : 'No change to the headline metrics.'}${i.dec.length ? '<br>Decisions: ' + i.dec.join(' · ') : ''}</div><button id="impact-x" class="btn small" type="button" aria-label="Dismiss">✕</button></div>`;
}
async function withImpact(label, action) {
  const before = await snap();
  const res = await action();
  const after = await snap();
  S.impact = impactOf(before, after, label);
  render();
  return res;
}

/* ---------------------------------------------------------------- overview */
async function overview(m) {
  const [o, w] = await Promise.all([api(`/api/overview?asof=${S.asof}`), api(`/api/weekly?asof=${S.asof}`)]);
  const t = o.totals, g = k => o.goals.find(x => x.key === k), started = t.event_started;
  const att = started ? t.attended_all_external : t.projected_total;
  const tile = (k, v, s, bad) => `<div class="tile ${bad ? 'bad' : ''}"><div class="k">${k}</div><div class="v">${v}</div><div class="s">${s}</div></div>`;
  const tiles = [
    tile(started ? 'Attended' : 'Projected attendees', fmt(att), `${pct(g('base').pct)} of base ${fmt(g('base').goal)} · ${pct(g('stretch').pct)} of stretch ${fmt(g('stretch').goal)}`, !started && g('base').pct < .6 && o.pace.days_to_event < 21),
    tile('Registered', fmt(t.registered), `goal ${fmt(g('registered').goal)} (${pct(g('registered').pct)})`),
    tile('Identified', fmt(t.identified), `goal ${fmt(g('identified').goal)} (${pct(g('identified').pct)})`),
    tile('Spend', inr(t.spend), `budget ${inr(g('spend').goal)} (${pct(g('spend').pct)})`, g('spend').pct > 1),
    tile('Cost / attendee', inr(t.cost_per_attendee), started ? 'actual attended' : 'projected'),
    started ? tile('Show-up', pct(t.show_up_rate), 'attended ÷ confirmed') : tile('Pace needed', o.pace.required_per_week != null ? fmt(o.pace.required_per_week) + '/wk' : '–', `${fmt(o.pace.registration_gap)} regs to goal, ${o.pace.days_to_event} days`)
  ].join('');
  const top = o.stages.slice(0, 4), ppl = o.stages.slice(4), mx1 = Math.max(...top.map(s => s.value), 1), mx2 = Math.max(...ppl.map(s => s.value), 1);
  const frow = (s, mx, cls) => `<div class="frow"><div>${esc(s.label)}</div>${bar(s.value / mx, cls)}<div><b>${fmt(s.value)}</b> <small>${s.conv_from_prev != null ? pct(s.conv_from_prev) + ' of prev' : ''}</small></div></div>`;
  const funnel = card('Funnel: reach → registrations → attendees',
    `<div class="small muted">Anonymous platform counts (not unique people; reach overlaps)</div>${top.map(s => frow(s, mx1, '')).join('')}
     <div class="small muted" style="margin-top:8px">Identified people (external, verified)</div>${ppl.map(s => frow(s, mx2, '')).join('')}`);
  const goals = card('Targets vs actuals', `<div class="small muted">Plan in force on ${esc(S.asof)}: ${esc(o.targets.target_version)}</div>` + o.goals.map(x =>
    `<div class="goal"><div class="gl"><span>${esc(x.label)}</span><b>${fmt(x.actual)} / ${fmt(x.goal)} · ${pct(x.pct)}</b></div>${bar(x.pct, x.key === 'spend' ? (x.pct > 1 ? 'red' : '') : (x.pct < .6 ? 'red' : x.pct >= 1 ? 'green' : ''))}</div>`).join(''));
  const leaks = card('Biggest leaks (vs best channel)', (o.bottleneck.length ? `<table><thead><tr><th>Campaign</th><th>Stage</th><th class="r">Rate</th><th class="r">Best</th><th class="r">People lost</th></tr></thead><tbody>${o.bottleneck.map(b =>
    `<tr><td>${esc(b.campaign)}</td><td>${esc(b.stage)}</td><td class="r">${pct(b.rate)}</td><td class="r">${pct(b.best_rate)}</td><td class="r"><b>${fmt(b.people_lost_vs_best)}</b></td></tr>`).join('')}</tbody></table>` : '<div class="muted">No leak data yet.</div>') +
    `<div class="callout">Associations only: the data can show <b>where</b> people drop, not <b>why</b>.</div>`);
  m.innerHTML = `<div class="grid g6">${tiles}</div><div class="grid g21" style="margin-top:10px"><div>${funnel}${weeklyCard(w)}</div><div>${goals}${leaks}</div></div>`;
}
function weeklyCard(w) {
  const wk = w.weeks; if (!wk.length) return card('Registrations per week', '<div class="muted">No registrations yet.</div>');
  const W = 760, H = 230, pl = 46, pb = 28, pt = 12, goal = w.registration_goal, mxc = Math.max(goal, wk[wk.length - 1].cumulative) * 1.05, mxw = Math.max(...wk.map(x => x.n)) * 1.15;
  const bw = (W - pl - 10) / wk.length, X = i => pl + i * bw + bw / 2, Yc = v => H - pb - v / mxc * (H - pb - pt), Yw = v => H - pb - v / mxw * (H - pb - pt);
  const bars = wk.map((x, i) => `<rect x="${X(i) - bw * .32}" y="${Yw(x.n)}" width="${bw * .64}" height="${H - pb - Yw(x.n)}" rx="4" fill="#E6EDFF"/>`).join('');
  const line = wk.map((x, i) => `${X(i)},${Yc(x.cumulative)}`).join(' ');
  const labels = wk.map((x, i) => (i % 2 === 0) ? `<text x="${X(i)}" y="${H - 8}" font-size="11" text-anchor="middle" fill="#5B6475">${x.wk.slice(5)}</text>` : '').join('');
  const ticks = [0, .5, 1].map(f => `<text x="${pl - 6}" y="${Yc(mxc * f / 1.05 * 1.05 * (1)) + 4}" font-size="11" text-anchor="end" fill="#5B6475">${fmt(mxc * f)}</text>`).join('');
  return card('Registrations: weekly bars and cumulative line vs goal', `<div class="chartbox"><svg viewBox="0 0 ${W} ${H}">${bars}
    <line x1="${pl}" x2="${W - 8}" y1="${Yc(goal)}" y2="${Yc(goal)}" stroke="#B42318" stroke-dasharray="6 4" stroke-width="2"/><text x="${W - 10}" y="${Yc(goal) - 5}" font-size="12" text-anchor="end" fill="#B42318" font-weight="700">goal ${fmt(goal)}</text>
    <polyline points="${line}" fill="none" stroke="#1342B0" stroke-width="3" stroke-linejoin="round"/>${wk.map((x, i) => `<circle cx="${X(i)}" cy="${Yc(x.cumulative)}" r="3.5" fill="#1342B0"/>`).join('')}${labels}${ticks}</svg></div>
    <div class="small muted">Light bars: registrations that week (external people). Blue line: cumulative. Week starts Monday.</div>`);
}

/* ---------------------------------------------------------------- campaigns */
async function campaigns(m) {
  const r = await api(`/api/campaigns?asof=${S.asof}`), st = r.event_started;
  const rows = r.campaigns.map(c => `<tr class="click" data-id="${c.campaign_id}"><td><b>${esc(c.campaign_name)}</b><div class="small muted">${esc(c.owner_name)}</div></td>
    <td><span class="pill ${c.status !== 'active' ? 'red' : ''}">${esc(c.status)}</span></td>
    <td style="min-width:120px">${inr(c.spend)} <span class="small muted">/ ${inr(c.budget_inr)}</span>${bar(c.budget_used, c.budget_used > 1 ? 'red' : '')}</td>
    <td class="r">${fmt(c.identified)}</td><td class="r">${fmt(c.registered)}</td><td class="r">${fmt(c.confirmed)}</td><td class="r"><b>${fmt(c.projected_attendees)}</b></td>
    <td class="r">${inr(c.cost_per_attendee)}</td><td class="r">${pct(st ? c.show_up_rate : c.expected_showup)}${st ? '' : '*'}</td><td><span class="badge ${tone(c.decision.tone)}">${c.decision.label}</span></td></tr>`).join('');
  m.innerHTML = card('Campaign performance and decision', `<div class="small muted">Click a row to diagnose, edit budget/status/owner/thresholds, or create a task. ${st ? '' : '*Before the event: attendees = confirmed × expected show-up (assumption), cost/attendee uses that projection.'}</div>
    <table><thead><tr><th>Campaign</th><th>Status</th><th>Spend / plan budget</th><th class="r">Identified</th><th class="r">Registered</th><th class="r">Confirmed</th><th class="r">${st ? 'Attended' : 'Projected'}</th><th class="r">₹/attendee</th><th class="r">Show-up</th><th>Decision</th></tr></thead><tbody>${rows}</tbody></table>
    <div class="small muted" style="margin-top:8px">Decision = traffic light on cost per attendee (scale ≤ / stop >), minimum show-up and max opt-out (editable per campaign). Plan budget = Part-1 base allocation.</div>`) +
    card('Conversion by stage', `<table><thead><tr><th>Campaign</th><th class="r">Sessions→starts</th><th class="r">Identified→registered</th><th class="r">Registered→confirmed</th><th class="r">Cost / registration</th><th class="r">Opt-out rate</th></tr></thead><tbody>${r.campaigns.map(c =>
      `<tr><td>${esc(c.campaign_name)}</td><td class="r">${pct(c.session_to_start)}</td><td class="r">${pct(c.identified_to_registered)}</td><td class="r">${pct(c.registered_to_confirmed)}</td><td class="r">${inr(c.cost_per_registration)}</td><td class="r ${c.opt_out_rate > .15 ? 'red' : ''}">${pct(c.opt_out_rate)}</td></tr>`).join('')}</tbody></table>`);
  $$('tr.click', m).forEach(tr => tr.onclick = () => campaignModal(r.campaigns.find(c => c.campaign_id === tr.dataset.id), st));
}
async function campaignModal(c, st) {
  const { rules } = await api('/api/rules'); const ru = rules.find(x => x.campaign_id === c.campaign_id);
  const own = S.meta.owners.map(o => `<option value="${o.owner_id}" ${o.owner_id === c.owner_id ? 'selected' : ''}>${esc(o.owner_name)}</option>`).join('');
  modal(`<h3>${esc(c.campaign_name)} <span class="badge ${tone(c.decision.tone)}">${c.decision.label}</span></h3>
   <ul class="clean">${c.decision.reasons.map(r => `<li>${esc(r)}</li>`).join('')}</ul>
   <div class="grid g3" style="gap:8px"><div class="tile"><div class="k">Registered → confirmed</div><div class="v">${fmt(c.registered)} → ${fmt(c.confirmed)}</div></div>
   <div class="tile"><div class="k">${st ? 'Attended' : 'Projected'}</div><div class="v">${fmt(c.projected_attendees)}</div><div class="s">${esc(c.cost_basis)}</div></div>
   <div class="tile"><div class="k">Cost / attendee</div><div class="v">${inr(c.cost_per_attendee)}</div><div class="s">cost/reg ${inr(c.cost_per_registration)}</div></div></div>
   <div class="form" style="margin-top:12px"><label class="f">Status<select id="m-status">${['active', 'paused', 'stopped'].map(s => `<option ${s === c.status ? 'selected' : ''}>${s}</option>`).join('')}</select></label>
   <label class="f">Plan budget (₹)<input id="m-budget" type="number" min="0" step="1000" value="${c.budget_inr}"></label><label class="f">Owner<select id="m-owner">${own}</select></label></div>
   <div class="form" style="margin-top:10px"><label class="f">Scale if ₹/attendee ≤<input id="r-scale" type="number" value="${ru.scale_max}"></label><label class="f">Stop if ₹/attendee ><input id="r-stop" type="number" value="${ru.stop_min}"></label>
   <label class="f">Min show-up %<input id="r-su" type="number" min="0" max="100" value="${Math.round(ru.showup_min * 100)}"></label><label class="f">Max opt-out %<input id="r-oo" type="number" min="0" max="100" value="${Math.round(ru.optout_max * 100)}"></label></div>
   <div class="row" style="margin-top:14px"><button class="btn blue" id="m-save">Save changes</button><button class="btn" id="m-task">Create task from this</button><button class="btn" id="m-close">Close</button></div>`);
  $('#m-close').onclick = closeModal;
  $('#m-save').onclick = guard(async () => {
    const body = { status: $('#m-status').value, budget_inr: +$('#m-budget').value, owner_id: $('#m-owner').value };
    const rule = { scale_max: +$('#r-scale').value, stop_min: +$('#r-stop').value, showup_min: +$('#r-su').value / 100, optout_max: +$('#r-oo').value / 100 };
    closeModal();
    await withImpact(`${c.campaign_name} updated`, async () => { await api(`/api/campaigns/${c.campaign_id}`, { method: 'PATCH', body }); await api(`/api/rules/${c.campaign_id}`, { method: 'PATCH', body: rule }); });
    S.meta = await api('/api/meta'); toast('Saved. All analytics recalculated.');
  });
  $('#m-task').onclick = () => { closeModal(); taskModal({ title: `${c.decision.label === 'STOP' ? 'Cut' : c.decision.label === 'SCALE' ? 'Scale' : 'Fix'}: ${c.campaign_name}`, campaign_id: c.campaign_id, owner_id: c.owner_id, evidence: c.decision.reasons.join('; '), source: 'rule' }); };
}

/* ---------------------------------------------------------------- decisions */
async function decisions(m) {
  const rec = await api(`/api/recommendations?asof=${S.asof}`);
  const base = await api('/api/simulate', { method: 'POST', body: { preset: 'base' } });
  if (!S.simSpend) S.simSpend = Object.fromEntries(base.channels.map(c => [c.campaign_id, c.spend]));
  const recHtml = rec.recommendations.map((r, i) => `<div class="callout ${r.action.startsWith('STOP') ? 'warn' : ''}"><div class="row sb"><span><span class="badge ${r.action.startsWith('STOP') ? 'b-red' : r.action === 'SCALE' ? 'b-green' : r.action === 'CHANGE' ? 'b-amber' : 'b-muted'}">${esc(r.action)}</span> <b>${esc(r.title)}</b></span>
     <button class="btn small" data-i="${i}">Create task</button></div><div class="small" style="margin-top:4px"><b>Evidence:</b> ${esc(r.evidence)}</div></div>`).join('') || '<div class="muted">No recommendations yet.</div>';
  m.innerHTML = `<div class="grid g2" style="align-items:start">${card('Scale / change / stop (from live thresholds)', recHtml + `<div class="small muted">Recommendations update whenever data, as-of date, status or thresholds change. Thresholds come from slide 3 and are editable on the Campaigns tab.</div>`)}
    <div id="sim"></div></div>`;
  $$('[data-i]', m).forEach(b => b.onclick = () => { const r = rec.recommendations[+b.dataset.i]; taskModal({ title: r.title.slice(0, 150), campaign_id: r.campaign_id, evidence: r.evidence, priority: r.priority, source: 'rule' }); });
  simulator();
}
const guardTimer = {};
async function simulator() {
  const el = $('#sim'); if (!el) return;
  const res = await api('/api/simulate', { method: 'POST', body: { spend_by_campaign: S.simSpend, scenario: S.simScenario } });
  const budget = 300000, total = res.total_spend;
  el.innerHTML = card('What-if: reallocate the budget', `<div class="row">${[['last_year', 'Last year'], ['base', 'Base plan'], ['stretch', 'Stretch plan']].map(([k, l]) => `<button class="btn small ${S.simScenario === k ? 'blue' : ''}" data-p="${k}">${l}</button>`).join('')}
    <span class="small muted">Loads that allocation and its assumptions (quality gains + extras).</span></div>
    ${res.channels.map(c => `<div class="sim-row"><span>${esc(c.campaign)}</span><input class="sl" type="range" min="0" max="120000" step="1000" data-c="${c.campaign_id}" value="${c.spend}"><span class="r">${inr(c.spend)}</span><b class="r">${fmt(c.attendees)}</b></div>`).join('')}
    <div class="callout ${total > budget ? 'warn' : ''}"><div class="row sb"><span>Total spend <b>${inr(total)}</b> of ${inr(budget)} (+₹30k flex)</span><span>Campaign attendees <b>${fmt(res.campaign_attendees)}</b></span></div>
    <div class="row sb" style="margin-top:4px"><span>+ extras (walk-ins ${res.extras.walk_ins}, win-back ${res.extras.win_back || 0}, form ${res.extras.form_completion || 0}, flex ${res.extras.flex || 0})</span><span>Total <b style="font-size:20px" class="blue">${fmt(res.total_attendees)}</b></span></div>
    <div class="small" style="margin-top:4px">Blended cost per attendee <b>${inr(res.blended_cost_per_attendee)}</b> · targets: base 2,500 / stretch 3,000</div></div>
    <div class="small muted">${esc(res.note)} Formula: attendees = last-year attendees × (spend ÷ last-year spend)^exponent × quality. Exponents (0.4–0.85) are assumptions, not fitted to data.</div>`);
  $$('[data-p]', el).forEach(b => b.onclick = guard(async () => {
    S.simScenario = b.dataset.p; const r = await api('/api/simulate', { method: 'POST', body: { preset: b.dataset.p === 'last_year' ? undefined : b.dataset.p, spend_by_campaign: b.dataset.p === 'last_year' ? {} : undefined, scenario: b.dataset.p } });
    S.simSpend = Object.fromEntries(r.channels.map(c => [c.campaign_id, c.spend])); simulator();
  }));
  $$('input.sl', el).forEach(s => s.oninput = () => { S.simSpend[s.dataset.c] = +s.value; clearTimeout(guardTimer.s); guardTimer.s = setTimeout(guard(simulator), 120); });
}

/* ---------------------------------------------------------------- execution */
async function execution(m) {
  const q = new URLSearchParams({ asof: S.asof }); if (S.filters.owner) q.set('owner_id', S.filters.owner); if (S.filters.campaign) q.set('campaign_id', S.filters.campaign);
  const r = await api('/api/tasks?' + q);
  const cols = [['todo', 'To do'], ['doing', 'In progress'], ['done', 'Done']];
  const opts = (arr, k, l, sel) => `<option value="">All</option>` + arr.map(x => `<option value="${x[k]}" ${sel === x[k] ? 'selected' : ''}>${esc(x[l])}</option>`).join('');
  const od = r.tasks.filter(t => t.overdue).length;
  m.innerHTML = card('Campaign execution tracker', `<div class="row sb"><div class="row"><label class="f">Owner<select id="f-owner">${opts(S.meta.owners, 'owner_id', 'owner_name', S.filters.owner)}</select></label>
    <label class="f">Campaign<select id="f-camp">${opts(S.meta.campaigns, 'campaign_id', 'campaign_name', S.filters.campaign)}</select></label>
    <span class="small muted">${r.tasks.length} tasks · <b class="${od ? 'red' : ''}">${od} overdue</b> as of ${esc(S.asof)}</span></div><button class="btn blue" id="new-task">+ New task</button></div>
    <div class="kan" style="margin-top:12px">${cols.map(([k, l]) => { const ts = r.tasks.filter(t => t.status === k); return `<div class="kcol" data-s="${k}"><div class="col-h"><span>${l}</span><span>${ts.length}</span></div>${ts.map(taskCard).join('')}</div>`; }).join('')}</div>
    <div class="small muted" style="margin-top:8px">Drag cards between columns or click to edit. Changes are saved to the database and shown to the copilot. Overdue = due before the as-of date and not done.</div>`);
  $('#f-owner').onchange = e => { S.filters.owner = e.target.value; render(); };
  $('#f-camp').onchange = e => { S.filters.campaign = e.target.value; render(); };
  $('#new-task').onclick = () => taskModal({});
  $$('.tcard', m).forEach(c => {
    c.onclick = () => taskModal(r.tasks.find(t => t.task_id == c.dataset.id), true);
    c.ondragstart = e => e.dataTransfer.setData('text/plain', c.dataset.id);
  });
  $$('.kcol', m).forEach(col => { col.ondragover = e => e.preventDefault(); col.ondrop = guard(async e => { e.preventDefault(); const id = e.dataTransfer.getData('text/plain'); await api(`/api/tasks/${id}`, { method: 'PATCH', body: { status: col.dataset.s } }); render(); }); });
}
const taskCard = t => `<div class="tcard ${t.overdue ? 'od' : ''}" draggable="true" data-id="${t.task_id}"><div class="tt">${esc(t.title)}</div><div class="meta">
  ${t.campaign_name ? `<span class="pill">${esc(t.campaign_name)}</span>` : ''}<span>${esc(t.owner_name || 'Unassigned')}</span><span class="${t.overdue ? 'red' : 'muted'}">${t.due_date ? 'due ' + esc(t.due_date) : ''}${t.overdue ? ' · OVERDUE' : ''}</span>
  <span class="pill ${t.priority === 'high' ? 'red' : ''}">${esc(t.priority)}</span>${t.source === 'ai' ? '<span class="pill ai">AI-suggested</span>' : ''}</div></div>`;
function taskModal(t, existing) {
  const camps = `<option value="">General</option>` + S.meta.campaigns.map(c => `<option value="${c.campaign_id}" ${t.campaign_id === c.campaign_id ? 'selected' : ''}>${esc(c.campaign_name)}</option>`).join('');
  const own = `<option value="">Unassigned</option>` + S.meta.owners.map(o => `<option value="${o.owner_id}" ${t.owner_id === o.owner_id ? 'selected' : ''}>${esc(o.owner_name)}</option>`).join('');
  const due = t.due_date || new Date(new Date(S.asof).getTime() + 7 * 864e5).toISOString().slice(0, 10);
  modal(`<h3>${existing ? 'Edit task' : 'New task'}</h3><div class="form"><label class="f" style="grid-column:1/-1">Title<input id="t-title" value="${esc(t.title || '')}"></label>
   <label class="f">Campaign<select id="t-camp">${camps}</select></label><label class="f">Owner<select id="t-own">${own}</select></label>
   <label class="f">Due<input type="date" id="t-due" value="${due}"></label><label class="f">Priority<select id="t-pri">${['low', 'medium', 'high'].map(p => `<option ${(t.priority || 'medium') === p ? 'selected' : ''}>${p}</option>`).join('')}</select></label>
   <label class="f">Status<select id="t-st">${['todo', 'doing', 'done'].map(p => `<option value="${p}" ${(t.status || 'todo') === p ? 'selected' : ''}>${p}</option>`).join('')}</select></label>
   <label class="f" style="grid-column:1/-1">Description<textarea id="t-desc" rows="2">${esc(t.description || '')}</textarea></label>
   <label class="f" style="grid-column:1/-1">Evidence / rationale<textarea id="t-ev" rows="2">${esc(t.evidence || '')}</textarea></label></div>
   <div class="row" style="margin-top:14px"><button class="btn blue" id="t-save">${existing ? 'Save' : 'Create task'}</button>${existing ? '<button class="btn red" id="t-del">Delete</button>' : ''}<button class="btn" id="t-x">Cancel</button></div>`);
  $('#t-x').onclick = closeModal;
  $('#t-save').onclick = guard(async () => {
    const body = { title: $('#t-title').value, campaign_id: $('#t-camp').value, owner_id: $('#t-own').value, due_date: $('#t-due').value, priority: $('#t-pri').value, status: $('#t-st').value, description: $('#t-desc').value, evidence: $('#t-ev').value, source: t.source };
    await api(existing ? `/api/tasks/${t.task_id}` : '/api/tasks', { method: existing ? 'PATCH' : 'POST', body });
    closeModal(); toast('Task saved'); S.tab = 'execution'; renderTabs(); render();
  });
  if (existing) $('#t-del').onclick = guard(async () => { await api(`/api/tasks/${t.task_id}`, { method: 'DELETE' }); closeModal(); toast('Task deleted'); render(); });
}

/* ---------------------------------------------------------------- data */
async function dataTab(m) {
  const [q, a] = await Promise.all([api('/api/quality'), api('/api/audit')]);
  const camps = S.meta.campaigns.map(c => `<option value="${c.campaign_id}">${esc(c.campaign_name)}</option>`).join('');
  const frm = (id, title, fields, btn, note) => card(title, `<form id="${id}" class="form">${fields}<button class="btn blue" type="submit">${btn}</button></form><div class="small muted" style="margin-top:6px">${note}</div>`);
  m.innerHTML = `<div class="callout">Edit the underlying data here. Every dashboard, decision and copilot answer is computed live from these tables, so changes show up immediately. Use <b>Reset</b> to restore the original dataset.</div>
  <div class="grid g2">${frm('f-spend', 'Add a spend / activity row', `<label class="f">Campaign<select name="campaign_id">${camps}</select></label><label class="f">Date<input type="date" name="date" value="${S.asof}"></label>
    <label class="f">Spend ₹ (credit = negative)<input type="number" name="marketing_spend_inr" value="10000"></label><label class="f">Clicks<input type="number" name="clicks" value="0" min="0"></label><label class="f">Sessions<input type="number" name="landing_page_sessions" value="0" min="0"></label>`, 'Add row', 'Adds to the daily marketing ledger.')}
  ${frm('f-regs', 'Add registrations', `<label class="f">Campaign<select name="campaign_id">${camps}</select></label><label class="f">Date<input type="date" name="date" value="${S.asof}"></label><label class="f">How many<input type="number" name="count" value="25" min="1" max="2000"></label>
    <label class="f">Status<select name="status"><option>confirmed</option><option>interested</option><option>waitlisted</option><option>cancelled</option></select></label>`, 'Add registrations', 'Creates new external people with a registration and status history.')}
  ${frm('f-att', 'Record attendance', `<label class="f">Campaign<select name="campaign_id">${camps}</select></label><label class="f">How many confirmed people attended<input type="number" name="count" value="20" min="1"></label>`, 'Mark attended', 'Admits confirmed, not-yet-attended people on event day 1 (verified scanner check-in).')}
  ${frm('f-tg', 'Revise targets / approved budget', `<label class="f">Effective date<input type="date" name="effective_date" value="${S.asof}"></label><label class="f">Registration goal<input type="number" name="registration_goal" placeholder="keep"></label>
    <label class="f">Visitor goal<input type="number" name="unique_external_visitors_goal" placeholder="keep"></label><label class="f">Budget ₹<input type="number" name="marketing_budget_inr" placeholder="keep"></label>`, 'Save new target version', 'Targets are versioned: each as-of date uses the version in force then.')}</div>
  <div class="grid g2">${card('Data quality: what is excluded and why', `<table><thead><tr><th>Person type</th><th class="r">Rows</th></tr></thead><tbody>${q.people_by_type.map(x => `<tr><td>${esc(x.person_type)}</td><td class="r">${fmt(x.n)}</td></tr>`).join('')}</tbody></table>
    <ul class="clean small">${q.rules.map(r => `<li>${esc(r)}</li>`).join('')}</ul>`)}
  ${card('Change log (latest 50)', `<div style="max-height:260px;overflow:auto"><table><thead><tr><th>When</th><th>Actor</th><th>Action</th><th>Detail</th></tr></thead><tbody>${a.log.map(l => `<tr><td class="small">${esc(l.at)}</td><td>${esc(l.actor)}</td><td>${esc(l.action)}</td><td class="small">${esc((l.detail || '').slice(0, 90))}</td></tr>`).join('') || '<tr><td colspan="4" class="muted">No changes yet.</td></tr>'}</tbody></table></div>
    <div class="row" style="margin-top:10px"><button class="btn red" id="reset">Reset to original dataset</button></div>`)}</div>`;
  const submit = (id, path, ok) => $(id, m).onsubmit = guard(async e => {
    e.preventDefault(); const body = Object.fromEntries([...new FormData(e.target)].filter(([, v]) => v !== '').map(([k, v]) => [k, v]));
    const r = await withImpact('Data change applied', () => api(path, { method: 'POST', body })); toast(ok(r));
  });
  submit('#f-spend', '/api/data/spend', () => 'Row added - analytics updated'); submit('#f-regs', '/api/data/registrations', r => `${r.added} registrations added`);
  submit('#f-att', '/api/data/attendance', r => `${r.added} of ${r.requested} marked attended`); submit('#f-tg', '/api/data/targets', () => 'New target version saved');
  $('#reset').onclick = guard(async () => { if (!confirm('Restore the original dataset? This discards edits and tasks.')) return; await api('/api/data/reset', { method: 'POST', body: {} }); S.simSpend = null; S.meta = await api('/api/meta'); toast('Original data restored'); render(); });
}

/* ---------------------------------------------------------------- copilot */
const CHIPS = ['How are we doing vs targets?', 'Which campaigns should we scale or stop?', 'Which campaign is the biggest problem right now, and why?', 'What if we move 20k from Paid Social to Student Referrals?', 'Why do people abandon the registration form?', 'List overdue tasks'];
/* One complete workflow, driven by real copilot calls: diagnose -> follow-up -> "data cannot say" -> execute (task) -> execute (campaign) -> verify. */
const WF = [
  { t: 'Find the biggest problem', q: 'Which campaign is the biggest problem right now, and why?', n: 'Diagnosis tool: metrics vs portfolio and what drives the cost gap.' },
  { t: 'Ask a follow-up', q: 'What should we do about it? Give a concrete budget move and tell me what you are unsure about.', n: 'The copilot must remember what "it" is.' },
  { t: 'Test what the data cannot support', q: 'Is the registration form the reason people drop off?', n: 'It should say the data cannot answer that.' },
  { t: 'Execute: draft a task', q: 'Create a task for the most important action.', n: 'Confirm the card: it lands in the Execution tab.' },
  { t: 'Execute: change the campaign', q: 'Pause that campaign.', n: 'Confirm: status changes and every number recalculates (impact banner).' },
  { t: 'Verify the result', q: 'What changed? Re-check cost per attendee and the scale / stop decisions.', n: 'Answers from the updated data.' },
];
function md(s) {
  let h = esc(s).replace(/\*\*(.+?)\*\*/g, '<b>$1</b>').replace(/_(.+?)_/g, '<i>$1</i>');
  const lines = h.split('\n'), out = []; let inList = false;
  for (const l of lines) { if (/^\s*[-•] /.test(l)) { if (!inList) { out.push('<ul>'); inList = true; } out.push('<li>' + l.replace(/^\s*[-•] /, '') + '</li>'); } else { if (inList) { out.push('</ul>'); inList = false; } out.push(l ? l + '<br>' : ''); } }
  if (inList) out.push('</ul>'); return out.join('');
}
const wfHtml = () => !S.wf ? '' : `<div class="wf"><div class="row sb"><b>Guided workflow</b><button class="btn small" data-wf="exit" type="button">Exit</button></div>
  <div class="small muted">Each step runs a real copilot call on live data. Work through them in order.</div>
  ${WF.map((s, i) => `<div class="wf-step ${S.wf.done.includes(i) ? 'done' : ''}"><div><span class="wf-n">${i + 1}</span> <b>${esc(s.t)}</b><div class="small muted">${esc(s.n)}</div></div><button class="btn small ${S.wf.done.includes(i) ? '' : 'blue'}" data-wf="${i}" type="button">${S.wf.done.includes(i) ? 'Re-run' : 'Run'}</button></div>`).join('')}
  <div class="small"><a href="#execution" data-go="execution">See the result in the Execution tab</a></div></div>`;
function renderChat() {
  const box = $('#co-msgs');
  const last = S.chat.length - 1;
  const greet = `<div class="msg bot">Hi, I'm your Growth Copilot. I answer from the <b>live campaign data</b> (as of ${esc(S.asof)}), run calculations and diagnoses, recommend scale / change / stop, and can <b>draft tasks and campaign changes for you to confirm</b>. I will say so when the data can't answer.</div>`;
  box.innerHTML = wfHtml() + (!S.chat.length ? greet : S.chat.map((m, i) => m.role === 'user' ? `<div class="msg user">${esc(m.content)}</div>` :
    `<div class="msg bot">${md(m.content)}${(m.unv && m.unv.length) ? `<div class="small muted">Check: not returned verbatim by a data call (proposed, derived or unverified): ${esc(m.unv.join(', '))}</div>` : ''}${m.note ? `<div class="small muted">${esc(m.note)}</div>` : ''}${(m.proposals || []).map((p, j) => proposalHtml(p, i, j)).join('')}${(i === last && m.followups && m.followups.length) ? `<div class="fu">${m.followups.map(f => `<button type="button" data-fu="${esc(f)}">${esc(f)}</button>`).join('')}</div>` : ''}</div>`).join(''));
  box.scrollTop = box.scrollHeight;
  $$('[data-act]', box).forEach(b => b.onclick = guard(async () => {
    const [i, j] = [+b.dataset.i, +b.dataset.j], p = S.chat[i].proposals[j];
    if (b.dataset.act === 'confirm') await confirmProposal(p); else p.done = 'Dismissed';
    renderChat();
  }));
  $$('[data-fu]', box).forEach(b => b.onclick = () => send(b.dataset.fu));
  $$('[data-wf]', box).forEach(b => b.onclick = () => {
    if (b.dataset.wf === 'exit') { S.wf = null; renderChat(); return; }
    const i = +b.dataset.wf; if (!S.wf.done.includes(i)) S.wf.done.push(i); send(WF[i].q);
  });
  $$('[data-go]', box).forEach(a => a.onclick = e => { e.preventDefault(); S.tab = a.dataset.go; renderTabs(); render(); if (isSmall()) toggleCopilot(false); });
}
async function confirmProposal(p) {
  const kind = p.kind || 'task';
  if (kind === 'campaign_change') {
    await withImpact(`${p.campaign_name} changed (AI suggestion, confirmed by you)`, () => api(`/api/campaigns/${p.campaign_id}`, { method: 'PATCH', body: { ...p.changes, via: 'ai' } }));
    S.meta = await api('/api/meta'); p.done = 'Applied. Dashboard recalculated (see the impact banner).';
  } else if (kind === 'task_update') {
    await api(`/api/tasks/${p.task_id}`, { method: 'PATCH', body: { ...p.changes, via: 'ai' } }); p.done = 'Applied to the task'; toast('Task updated'); if (S.tab === 'execution') render();
  } else {
    await api('/api/tasks', { method: 'POST', body: p }); p.done = 'Saved to the Execution tracker'; toast('Task created'); if (S.tab === 'execution') render();
  }
}
function proposalHtml(p, i, j) {
  const kind = p.kind || 'task', money = v => (v == null ? '–' : inr(v));
  let head, body, label = 'Confirm &amp; apply';
  if (kind === 'campaign_change') {
    head = 'Proposed campaign change (not applied)';
    body = `<div><b>${esc(p.campaign_name)}</b></div>` + Object.entries(p.changes).map(([k, v]) => k === 'budget_inr' ? `<div class="small">Plan budget: ${money(p.current[k])} → <b>${money(v)}</b></div>` : `<div class="small">Status: ${esc(p.current[k])} → <b>${esc(v)}</b></div>`).join('');
  } else if (kind === 'task_update') {
    head = 'Proposed task update (not applied)';
    body = `<div>#${p.task_id} ${esc(p.task_title)}</div>` + Object.entries(p.changes).map(([k, v]) => `<div class="small">${esc(k)}: ${esc(p.current[k] ?? '–')} → <b>${esc(v)}</b></div>`).join('');
  } else {
    head = 'Proposed task (not saved)'; label = 'Confirm &amp; create';
    body = `<div>${esc(p.title)}</div><div class="small">Owner ${esc(p.owner_id || '–')} · due ${esc(p.due_date)} · ${esc(p.priority)} · ${esc(p.campaign_id || 'general')}</div>`;
  }
  return `<div class="prop"><div class="t">${head}</div>${body}<div class="small muted">${esc(p.evidence)}</div>
  ${p.done ? `<div class="small"><b>${esc(p.done)}</b></div>` : `<div class="row"><button class="btn small blue" data-act="confirm" data-i="${i}" data-j="${j}">${label}</button><button class="btn small" data-act="dismiss" data-i="${i}" data-j="${j}">Dismiss</button></div>`}</div>`;
}
async function send(text) {
  text = String(text || '').trim(); if (!text) return;
  S.chat.forEach(m => { if (m.followups) m.followups = null; });
  S.chat.push({ role: 'user', content: text }); renderChat(); $('#co-input').value = '';
  const typing = { role: 'assistant', content: '…thinking' }; S.chat.push(typing); renderChat();
  try {
    const msgs = S.chat.filter(m => m !== typing).map(m => ({ role: m.role, content: m.content }));
    const r = await api('/api/chat', { method: 'POST', body: { messages: msgs, asof: S.asof } });
    S.chat[S.chat.indexOf(typing)] = { role: 'assistant', content: r.reply, trace: r.tool_trace, proposals: r.proposals, note: r.note, unv: r.unverified_numbers, followups: r.followups };
  } catch (e) { S.chat[S.chat.indexOf(typing)] = { role: 'assistant', content: 'Sorry, the copilot request failed: ' + e.message }; }
  renderChat();
}
function initCopilot() {
  $('#co-chips').innerHTML = `<button type="button" class="wf-start" data-wfstart="1">▶ Guided workflow</button>` + CHIPS.map(c => `<button type="button">${esc(c)}</button>`).join('');
  $$('#co-chips button').forEach(b => b.onclick = () => { if (b.dataset.wfstart) { S.wf = { done: [] }; renderChat(); } else send(b.textContent); });
  $('#co-form').onsubmit = e => { e.preventDefault(); send($('#co-input').value); };
  $('#co-input').onkeydown = e => { if (e.key === 'Enter' && !e.shiftKey) { e.preventDefault(); send(e.target.value); } };
  $('#co-clear').onclick = () => { S.chat = []; S.wf = null; renderChat(); };
  renderChat();
}

/* ---------------------------------------------------------------- boot */
(async function () {
  try {
    S.meta = await api('/api/meta'); S.asof = S.meta.default_asof;
    const h = location.hash.slice(1); if (TABS.some(t => t[0] === h)) S.tab = h;
    initShell(); setAsof(S.asof, false); renderTabs(); initCopilot(); render();
    if (/[?&]copilot=1/.test(location.search)) toggleCopilot(true);
    if (/[?&]workflow=1/.test(location.search)) { S.wf = { done: [] }; renderChat(); toggleCopilot(true); }
  } catch (e) { $('#main').innerHTML = `<div class="callout warn">Could not load: ${esc(e.message)}</div>`; }
})();
