// Synthetic-only full-screen check; dependencies supplied by the local QA environment.
const assert = require('node:assert/strict');
(async () => {
  const { chromium } = await import(process.env.PLAYWRIGHT_MODULE || 'playwright');
  const base = process.env.BASE_URL || 'http://127.0.0.1:15208';
  assert.equal(new URL(base).hostname, '127.0.0.1');
  const browser = await chromium.launch({ headless: true, executablePath: process.env.CHROME_PATH });
  try {
    const page = await browser.newPage(), exports = [], errors = [];
    page.on('pageerror', error => errors.push(error.message));
    let release, start;
    const started = new Promise(resolve => { start = resolve; });
    const held = new Promise(resolve => { release = resolve; });
    await page.route('**/*', async route => {
      const url = new URL(route.request().url()), path = url.pathname;
      if (url.origin !== base) return route.abort();
      if (path === '/auth/whoami') return route.fulfill({ json: { authed: true, email: 'fixture@example.test', tier: 'hmo' } });
      if (path === '/v1/people/shell/context') return route.fulfill({ json: {
        identity: { email: 'fixture@example.test', name: 'Fixture', tier: 'hmo', role_label: 'HMO', specialist_id: null },
        scope: { options: [], resolution: 'national', default: 'national', city: null },
        landing: { route: 'visit', scope: 'national' }, no_scope_message: null,
      } });
      if (path === '/v1/people/shell/as-of') return route.fulfill({ json: { as_of: null, build_run_state: 3130, run_id: 'fixture', degraded: false } });
      if (path.endsWith('/visit/requests')) {
        if (url.searchParams.get('state') === 'all') { start(); await held; }
        return route.fulfill({ json: { as_of: null, provisional: false, requests: [],
          write_gate: { trainer_tier_present: false }, test_excluded: { specialist: 0, hubs: 0 } } });
      }
      if (path.endsWith('/visit/export.csv')) {
        exports.push(Object.fromEntries(url.searchParams));
        return route.fulfill({ contentType: 'text/csv', body: 'request_id,state_code\n' });
      }
      if (path.startsWith('/v1/') || path.startsWith('/specialist-360/') || path.startsWith('/voc-complaints/')) return route.fulfill({ status: 503, json: { detail: 'Synthetic unavailable source' } });
      return route.continue();
    });
    await page.goto(`${base}/dashboard/v2/#visit#requests?scope=national`);
    const state = page.getByRole('group', { name: 'Request state' });
    const csv = page.getByRole('button', { name: 'CSV', exact: true });
    await page.waitForFunction(() => [...document.querySelectorAll('button')].some(b => b.textContent === 'CSV' && !b.disabled));
    const download = page.waitForEvent('download');
    await csv.click(); await download;
    assert.equal(exports.at(-1).state, '4020');
    await state.getByRole('button', { name: 'All', exact: true }).click();
    await started;
    assert.equal(await state.getByRole('button').count(), 2);
    assert.equal(await csv.isDisabled(), true);
    assert.equal(await page.getByText('Loading trainer requests…', { exact: true }).count(), 1);
    release();
    await page.waitForFunction(() => [...document.querySelectorAll('button')].some(b => b.textContent === 'CSV' && !b.disabled));
    const allDownload = page.waitForEvent('download');
    await csv.click(); await allDownload;
    assert.equal(exports.at(-1).state, 'all');
    await state.getByRole('button', { name: 'Pending', exact: true }).click();
    await page.waitForFunction(() => [...document.querySelectorAll('button')].some(b => b.textContent === 'CSV' && !b.disabled));
    const pendingDownload = page.waitForEvent('download');
    await csv.click(); await pendingDownload;
    assert.equal(exports.at(-1).state, '4020');
    assert.deepEqual(errors, []);
    console.log('PASS: pending/all/pending without reload; controls retained and CSV disabled while loading; exported state matches');
  } finally { await browser.close(); }
})().catch(error => { console.error(error); process.exitCode = 1; });
