// Synthetic only. Vite on BASE_URL; use existing PLAYWRIGHT_MODULE and CHROME_PATH.
const assert = require('node:assert/strict');

(async () => {
  const { chromium } = await import(process.env.PLAYWRIGHT_MODULE || 'playwright');
  const base = process.env.BASE_URL || 'http://127.0.0.1:15208';
  assert.equal(new URL(base).hostname, '127.0.0.1');
  const browser = await chromium.launch({ headless: true, executablePath: process.env.CHROME_PATH });
  try {
    const page = await browser.newPage();
    const errors = [], requests = [];
    page.on('pageerror', error => errors.push(error.message));
    let release, started;
    const waiting = new Promise(resolve => { started = resolve; });
    const held = new Promise(resolve => { release = resolve; });
    const verdict = (id, scope, cohort) => ({
      as_of: '2026-08-31T12:00:00Z', provisional: false, scope: { kind: scope },
      test_excluded: { specialist: 0, hubs: 0 }, cohort_type: cohort, wave_id: id, wave_no: id,
      wave_state_code: 2110, trained_on: null, window_weeks: 12,
      window_label: `Synthetic window ${id}`, attribution_line: 'Synthetic attribution', limitation_line: 'Synthetic limitation',
      sentence_slots: { floor_state: 'awaiting_outcome', cohort_type_label: cohort },
      populations: [], recurrence: { k: 0, n: 0, pct: null, floor_state: 'n_too_low' },
      comparator: { kind: 'none', rule: '', note: '' }, metric_id: 'hematoma',
      sibling_wave_ids: [1, 2, 3], sibling_waves: [1, 2, 3].map(wave_id => ({ wave_id, wave_no: wave_id, state_code: 2110, trained_on: null })),
      late_joiners_excluded_n: 0, degraded: null,
    });
    await page.route('**/*', async route => {
      const url = new URL(route.request().url()), path = url.pathname;
      if (url.origin !== base) return route.abort();
      if (path === '/auth/whoami') return route.fulfill({ json: { authed: true, email: 'fixture@example.test', tier: 'hmo' } });
      if (path === '/v1/people/shell/context') return route.fulfill({ json: {
        identity: { email: 'fixture@example.test', name: 'Fixture', role_label: 'HMO', tier: 'hmo', specialist_id: 900001 },
        scope: { options: [
          { value: 'national', label: 'National', state: 3210, disabled_reason: null },
          { value: 'city', label: 'Fixture city', state: 3220, disabled_reason: null },
        ], resolution: 'national', default: 'national', city: 'BLR' },
        landing: { route: 'effectiveness', scope: 'national' }, no_scope_message: null,
      } });
      if (path === '/v1/people/shell/as-of') return route.fulfill({ json: { as_of: null, build_run_state: 3130, run_id: 'fixture', degraded: false } });
      if (path.endsWith('/effect/verdict')) {
        const id = Number(url.searchParams.get('wave_id') || 1);
        requests.push(Object.fromEntries(url.searchParams));
        if (id === 2) { started(); await held; }
        return route.fulfill({ json: verdict(id, url.searchParams.get('scope'), url.searchParams.get('cohort_type')) });
      }
      if (path.startsWith('/v1/') || path.startsWith('/specialist-360/') || path.startsWith('/voc-complaints/')) return route.fulfill({ status: 503, json: { detail: 'Synthetic unavailable source' } });
      return route.continue();
    });
    await page.goto(`${base}/dashboard/v2/#effectiveness?period=2026-08&scope=national`);
    const waves = page.getByRole('group', { name: 'Wave', exact: true });
    await waves.getByRole('button', { name: 'Wave 1', exact: true }).waitFor();
    await waves.getByRole('button', { name: 'Wave 2', exact: true }).click();
    await waiting;
    assert.equal(await waves.getByRole('button').count(), 3);
    assert.equal(await waves.getByRole('button', { name: 'Wave 2', exact: true }).getAttribute('aria-pressed'), 'true');
    assert.equal(await page.getByText('Synthetic window 1', { exact: false }).count(), 0);
    assert.equal(await waves.getByRole('button', { name: 'Wave 3', exact: true }).isEnabled(), true);
    await waves.getByRole('button', { name: 'Wave 3', exact: true }).click();
    await page.getByText('Synthetic window 3', { exact: false }).waitFor();
    release();
    const cityResponse = page.waitForResponse(response => {
      const url = new URL(response.url());
      return url.pathname.endsWith('/effect/verdict') && url.searchParams.get('scope') === 'BLR';
    });
    await page.locator('.eff-controls').getByRole('button', { name: 'Fixture city', exact: true }).click();
    await cityResponse;
    await page.waitForFunction(() => location.hash.includes('scope=city'));
    assert.equal(new URLSearchParams(new URL(page.url()).hash.split('?')[1]).get('period'), '2026-08');
    await page.waitForFunction(() => document.querySelector('.eff-controls [aria-label="Wave"] [aria-pressed="true"]')?.textContent.includes('3'));
    assert(requests.some(q => q.scope === 'BLR' && q.wave_id === '3' && q.cohort_type === 'hematoma'));
    await page.locator('.eff-controls').getByRole('button', { name: 'National', exact: true }).click();
    await page.waitForFunction(() => location.hash.includes('scope=national'));
    assert.equal(new URLSearchParams(new URL(page.url()).hash.split('?')[1]).get('period'), '2026-08');
    assert.deepEqual(errors, []);
    console.log('PASS: wave options survive loading; stale verdict hidden; rapid wave switch and combined scope/period retained');
  } finally { await browser.close(); }
})().catch(error => { console.error(error); process.exitCode = 1; });
