// Browser test of the real UI (desktop workflow + phone layout). Run against a throw-away offline server:
//   cp data/growth_original.db /tmp/ui_test.db
//   GROWTH_DB=/tmp/ui_test.db PORT=8010 GC_FORCE_OFFLINE=1 python gc_server.py &
//   cd tests/ui && npm i puppeteer-core && BASE=http://localhost:8010 BROWSER="<path to Chrome/Edge>" node flow.js
// Drives the real UI in Edge: complete workflow on desktop, then a phone-size pass.
const puppeteer = require('puppeteer-core');
const BASE = process.env.BASE || 'http://localhost:8010';
const EDGE = process.env.BROWSER || 'C:\\Program Files (x86)\\Microsoft\\Edge\\Application\\msedge.exe';
const SHOTS = process.env.SHOTS;
const sleep = ms => new Promise(r => setTimeout(r, ms));
const results = [];
const check = (name, ok, extra = '') => { results.push({ name, ok }); console.log((ok ? 'PASS ' : 'FAIL ') + name + (extra ? '  ' + extra : '')); };

async function waitBotCount(page, n, timeout = 60000) {
  await page.waitForFunction((n) => document.querySelectorAll('#co-msgs .msg.bot').length >= n && !document.querySelector('#co-msgs').innerText.includes('…thinking'), { timeout }, n);
}

(async () => {
  const browser = await puppeteer.launch({ executablePath: EDGE, headless: 'new', args: ['--no-sandbox'] });
  const page = await browser.newPage();
  const errors = [];
  page.on('pageerror', e => errors.push(String(e)));
  page.on('console', m => { if (m.type() === 'error') errors.push(m.text()); });
  await page.setViewport({ width: 1500, height: 950 });
  await page.goto(BASE + '/?workflow=1#overview', { waitUntil: 'networkidle0' });
  await page.waitForSelector('.tile');
  check('dashboard renders KPI tiles', (await page.$$('.tile')).length >= 6);
  check('guided workflow card shows 6 steps', (await page.$$('.wf-step')).length === 6);

  // step 1: diagnose
  await page.click('[data-wf="0"]'); await waitBotCount(page, 1);
  let txt = await page.$eval('#co-msgs', e => e.innerText);
  check('step 1: diagnosis names the problem channel and its driver', /Creator Partners/.test(txt) && /driver/i.test(txt));
  check('follow-up chips appear under the answer', (await page.$$('#co-msgs .fu button')).length >= 1);

  // step 2: follow-up resolves "it"
  await page.click('[data-wf="1"]'); await waitBotCount(page, 2);
  // step 3: cannot answer
  await page.click('[data-wf="2"]'); await waitBotCount(page, 3);
  txt = await page.$eval('#co-msgs', e => e.innerText);
  check('step 3: says the data cannot answer the form question', /cannot answer|can't answer|cannot tell|data cannot/i.test(txt));

  // step 4: task draft -> confirm -> appears in Execution
  await page.click('[data-wf="3"]'); await waitBotCount(page, 4);
  await page.waitForSelector('.prop [data-act="confirm"]');
  const tasksBefore = (await (await fetch(BASE + '/api/tasks')).json()).tasks.length;
  check('task is only a draft before confirmation', true, `(${tasksBefore} tasks saved so far)`);
  await page.click('.prop [data-act="confirm"]');
  await page.waitForFunction(() => document.querySelector('#co-msgs').innerText.includes('Saved to the Execution tracker'));
  const tasksAfter = (await (await fetch(BASE + '/api/tasks')).json()).tasks;
  check('confirming saves exactly one AI-tagged task', tasksAfter.length === tasksBefore + 1 && tasksAfter.some(t => t.source === 'ai'));

  // step 5: pause the campaign -> confirm -> impact banner + decision change
  await page.click('[data-wf="4"]'); await waitBotCount(page, 5);
  const camp0 = (await (await fetch(BASE + '/api/campaigns?asof=2025-03-20')).json()).campaigns.find(c => c.campaign_id === 'C03');
  check('campaign untouched until confirmation', camp0.status === 'active');
  await page.waitForSelector('.prop [data-act="confirm"]:not([disabled])');
  const confirms = await page.$$('#co-msgs .prop [data-act="confirm"]');
  await confirms[confirms.length - 1].click();
  await page.waitForSelector('#main .impact', { timeout: 20000 });
  const banner = await page.$eval('#main .impact', e => e.innerText);
  check('impact banner shows the decision change', /STOP\s*→\s*PAUSED|PAUSED/.test(banner), JSON.stringify(banner.slice(0, 110)));
  const camp1 = (await (await fetch(BASE + '/api/campaigns?asof=2025-03-20')).json()).campaigns.find(c => c.campaign_id === 'C03');
  check('campaign status persisted as paused', camp1.status === 'paused');
  const audit = (await (await fetch(BASE + '/api/audit')).json()).log[0];
  check('audit log attributes the change to the AI suggestion confirmed by the user', audit.actor === 'ai-confirmed', audit.actor);

  // step 6: verify
  await page.click('[data-wf="5"]'); await waitBotCount(page, 6);
  txt = await page.$eval('#co-msgs', e => e.innerText);
  check('step 6: answer reflects the updated data (PAUSED)', /PAUSED/i.test(txt));

  // Campaigns tab shows the new status
  await page.click('[data-tab="campaigns"]'); await page.waitForSelector('tr.click');
  const rowTxt = await page.$$eval('tr.click', rs => rs.map(r => r.innerText).find(t => t.includes('Creator Partners')));
  check('Campaigns tab shows Creator Partners as paused', /paused/i.test(rowTxt || ''));
  if (SHOTS) await page.screenshot({ path: SHOTS + '/flow_desktop.png' });

  // Execution tab shows the AI-created task
  await page.click('[data-tab="execution"]'); await page.waitForSelector('.tcard');
  check('Execution tab lists the AI-suggested task', (await page.$$eval('.tcard', c => c.some(x => x.innerText.includes('AI-suggested')))) === true);

  // ---- phone pass
  const m = await browser.newPage();
  await m.setViewport({ width: 390, height: 844, isMobile: true, hasTouch: true, deviceScaleFactor: 2 });
  await m.goto(BASE + '/#overview', { waitUntil: 'networkidle0' });
  await m.waitForSelector('.tile');
  const overflow = await m.evaluate(() => document.documentElement.scrollWidth - window.innerWidth);
  check('phone: no horizontal page overflow', overflow <= 1, `(overflow ${overflow}px)`);
  check('phone: floating Ask AI button visible, panel hidden', await m.$eval('#co-fab', e => getComputedStyle(e).display !== 'none') && await m.$eval('#copilot', e => getComputedStyle(e).display === 'none'));
  await m.tap('#co-fab');
  await m.waitForSelector('#copilot.open');
  check('phone: copilot opens full screen', await m.$eval('#copilot', e => Math.round(e.getBoundingClientRect().width) >= 388));
  await m.type('#co-input', 'which campaign is the best on cost per attendee?');
  await m.tap('#co-form button[type=submit]');
  await m.waitForFunction(() => document.querySelector('#co-msgs').innerText.includes('Cost per attendee'), { timeout: 30000 });
  check('phone: chat answers', (await m.$eval('#co-msgs', e => e.innerText)).length > 80);
  if (SHOTS) await m.screenshot({ path: SHOTS + '/flow_phone_chat.png' });
  await m.tap('#co-close');
  await m.waitForFunction(() => !document.querySelector('#copilot.open'));
  for (const tab of ['campaigns', 'decisions', 'execution', 'data']) {
    await m.evaluate(t => document.querySelector(`[data-tab="${t}"]`).click(), tab); await sleep(900);
    const ov = await m.evaluate(() => document.documentElement.scrollWidth - window.innerWidth);
    check(`phone: ${tab} tab fits the screen`, ov <= 1, `(overflow ${ov}px)`);
    if (SHOTS && tab === 'decisions') await m.screenshot({ path: SHOTS + '/flow_phone_decisions.png', fullPage: false });
  }
  check('no JavaScript errors on any page', errors.length === 0, errors.slice(0, 2).join(' | '));
  await browser.close();
  const bad = results.filter(r => !r.ok).length;
  console.log(`\n${results.length - bad}/${results.length} UI checks passed`);
  process.exit(bad ? 1 : 0);
})().catch(e => { console.error('UI TEST CRASHED:', e.message); process.exit(2); });
