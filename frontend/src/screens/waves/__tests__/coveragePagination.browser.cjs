// Synthetic-only local Vite check; no production connections or data.
const assert = require('node:assert/strict');
(async () => {
  const { chromium } = await import(process.env.PLAYWRIGHT_MODULE || 'playwright');
  const base = process.env.BASE_URL || 'http://127.0.0.1:15208';
  assert.equal(new URL(base).hostname, '127.0.0.1');
  const browser = await chromium.launch({ headless: true, executablePath: process.env.CHROME_PATH });
  try {
    const page = await browser.newPage(), errors = [];
    page.on('pageerror', error => errors.push(error.message));
    const env = { as_of: null, provisional: false, test_excluded: { specialist: 0, hubs: 0 }, can_write: false, blocked_on: [] };
    let release, start;
    const started = new Promise(resolve => { start = resolve; });
    const held = new Promise(resolve => { release = resolve; });
    await page.route('**/*', async route => {
      const url = new URL(route.request().url()), path = url.pathname;
      if (url.origin !== base) return route.abort();
      if (path === '/auth/whoami') return route.fulfill({ json: { authed: true, email: 'fixture@example.test', tier: 'hmo' } });
      if (path === '/v1/people/shell/context') return route.fulfill({ json: {
        identity: { email: 'fixture@example.test', name: 'Fixture', role_label: 'HMO', tier: 'hmo', specialist_id: null },
        scope: { options: [], resolution: 'national', default: 'national', city: null },
        landing: { route: 'waves', scope: 'national' }, no_scope_message: null,
      } });
      if (path === '/v1/people/shell/as-of') return route.fulfill({ json: { as_of: null, build_run_state: 3130, run_id: 'fixture', degraded: false } });
      if (path.endsWith('/waves')) return route.fulfill({ json: { ...env, waves: [], hmo_scope_hub_ids: null, hmo_empty_message: null } });
      if (path.endsWith('/waves/coverage')) return route.fulfill({ json: { ...env, denominator_definition: 'Synthetic draws', lines: [{
        line_code: 'fixture', display_name: 'Fixture coverage', cadence: 'Annual', collection_mode: 'at_home',
        mple_applicable: true, offline_applicable: false, certified_mple_pct: 50, certified_mple_num: 2, certified_mple_den: 105,
      }] } });
      if (path.endsWith('/waves/coverage/rows')) {
        const side = url.searchParams.get('side'), n = side === 'denominator' ? 105 : 2;
        if (side === 'numerator') { start(); await held; }
        return route.fulfill({ json: { n, side, stream: 'mple', line: 'fixture', collection_mode: 'at_home', definition: 'Synthetic rows',
          rows: Array.from({ length: n }, (_, i) => ({ specialist_id: 900001 + i, emp_id: `FIX${i + 1}`, name: `Fixture ${i + 1}`, hub_name: 'Fixture hub', city: 'BLR', draws: 1 })) } });
      }
      if (path.startsWith('/v1/') || path.startsWith('/specialist-360/') || path.startsWith('/voc-complaints/')) return route.fulfill({ status: 503, json: { detail: 'Synthetic unavailable source' } });
      return route.continue();
    });
    await page.goto(`${base}/dashboard/v2/#waves`);
    await page.getByRole('link', { name: '→ den', exact: true }).click();
    const panel = page.getByRole('region', { name: 'Coverage people' });
    await panel.getByText('Page 1 of 3', { exact: true }).waitFor();
    assert.equal(await panel.locator('tbody tr').count(), 50);
    assert.equal(await panel.getByRole('button', { name: 'Previous page' }).isDisabled(), true);
    await panel.getByRole('button', { name: 'Next page' }).click();
    assert.equal(await panel.locator('tbody tr').count(), 50);
    assert.equal(await panel.locator('tbody tr').first().locator('td').first().textContent(), '900051');
    await panel.getByRole('button', { name: 'Next page' }).click();
    assert.equal(await panel.locator('tbody tr').count(), 5);
    assert.equal(await panel.getByRole('button', { name: 'Next page' }).isDisabled(), true);
    await panel.getByRole('button', { name: 'Previous page' }).click();
    await page.getByRole('link', { name: '→ num', exact: true }).click();
    await started;
    assert.equal(await panel.getByRole('button', { name: 'Previous page' }).isDisabled(), true);
    assert.equal(await panel.getByRole('button', { name: 'Next page' }).isDisabled(), true);
    assert.equal(await panel.getByRole('button', { name: 'Close rows' }).isEnabled(), true);
    assert.equal(await panel.locator('tbody tr').count(), 0);
    release();
    await panel.getByText('Page 1 of 1', { exact: true }).waitFor();
    assert.equal(await panel.locator('tbody tr').count(), 2);
    assert.equal(await page.getByText('CSV · coverage carries the full set', { exact: false }).count(), 0);
    await page.getByLabel('Coverage period').selectOption({ index: 1 });
    await panel.waitFor({ state: 'hidden' });
    assert.deepEqual(errors, []);
    console.log('PASS: all 105 people reachable; loading controls retained; changed drill resets page; period change clears stale rows');
  } finally { await browser.close(); }
})().catch(error => { console.error(error); process.exitCode = 1; });
