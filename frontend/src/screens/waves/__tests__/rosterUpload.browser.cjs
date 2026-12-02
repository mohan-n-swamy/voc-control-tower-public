// Local Vite only. Synthetic APIs; every non-local request is blocked.
// Run with PLAYWRIGHT_MODULE / CHROME_PATH as in productionScreenRepair.browser.cjs.
const { chromium } = require(process.env.PLAYWRIGHT_MODULE || 'playwright');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const { setTimeout: delay } = require('node:timers/promises');

(async () => {
  const browser = await chromium.launch({ executablePath: process.env.CHROME_PATH, headless: true });
  const context = await browser.newContext({ viewport: { width: 1440, height: 1000 } });
  const results = [], errors = [];
  let page, pending = [];
  const envelope = { as_of: '2026-09-05T10:00:00Z', test_excluded: { specialist: 0, hubs: 0 }, can_write: true, blocked_on: [] };
  const wave = id => ({ wave_id: id, cohort_id: 1, cohort_type: 'hematoma', cohort_name: 'Fixture cohort', wave_no: id,
    badge_color: 'red', badge_label: 'Hematoma', scope: 'national', state_code: 2120, state_label: 'Open', delivery_mode: 'online',
    course_name: null, selection_window_start: '2026-01-01', selection_window_end: '2026-01-31', member_count: 0 });
  const header = ['Employee ID', 'Name', 'Hub'];
  const headersOnly = { header, row_count: 1, matched: [], unmatched: [], already_member: [], error: null };
  const matched = id => ({ ...headersOnly, matched: [{ row_no: 2, specialist_id: id, resolved_emp_id: `TEST${id}`,
    resolved_name: `Fixture ${id}`, resolved_hub: 'Test Hub', matched_on: 'emp id' }] });
  const unmatched = row => ({ row_no: row, emp_id: `UNKNOWN${row}`, name: null, hub: null, cause: 'no FieldSpecialist with that emp id' });

  await context.route('**/*', async route => {
    const request = route.request(), url = new URL(request.url());
    if (url.hostname !== '127.0.0.1') return route.abort();
    if (url.pathname === '/auth/whoami') return route.fulfill({ json: { authed: true, email: 'fixture@example.test', tier: 'training_team' } });
    if (url.pathname.endsWith('/roster/resolve') || url.pathname.endsWith('/roster/append')) {
      pending.push({ route, request, kind: url.pathname.split('/').at(-1), waveId: Number(url.pathname.split('/').at(-3)) });
      return;
    }
    if (url.pathname === '/v1/people/shell/context') return route.fulfill({ json: {
      identity: { email: 'fixture@example.test', name: 'Fixture Trainer', tier: 'training_team', role_label: 'Training team', specialist_id: null },
      scope: { options: [{ value: 'national', label: 'National', state: 3210, disabled_reason: null }], resolution: 'national', default: 'national', city: null },
      landing: { route: 'waves', scope: 'national' }, no_scope_message: null,
    } });
    if (url.pathname === '/v1/people/shell/as-of') return route.fulfill({ json: { as_of: envelope.as_of, build_run_state: 3130, run_id: 'fixture', degraded: false } });
    if (url.pathname === '/specialist-360/v1/waves') return route.fulfill({ json: { ...envelope, waves: [wave(7), wave(8)], hmo_scope_hub_ids: null, hmo_empty_message: null } });
    if (/\/waves\/[78]$/.test(url.pathname)) return route.fulfill({ json: { ...envelope, wave: wave(Number(url.pathname.split('/').at(-1))),
      sentence_slots: {}, members: [], comparator_note: '', late_joiners: { n: 0, reason: '', specialist_ids: [] }, hmo_scope_hub_ids: null, hmo_empty_message: null } });
    if (url.pathname === '/specialist-360/v1/waves/coverage') return route.fulfill({ json: { ...envelope, lines: [], denominator_definition: 'synthetic fixture' } });
    if (url.pathname.startsWith('/v1/') || url.pathname.startsWith('/specialist-360/')) return route.fulfill({ status: 503, json: { detail: 'Synthetic fixture: endpoint not wired' } });
    return route.continue();
  });

  const sheet = () => page.getByRole('dialog', { name: 'Upload roster' });
  const add = () => sheet().getByRole('button', { name: 'Add matched rows to candidates' });
  const rematch = () => sheet().getByRole('button', { name: 'Re-match with this mapping' });
  const mapping = column => sheet().getByRole('row').filter({ has: page.getByRole('cell', { name: column, exact: true }) }).getByRole('combobox');
  const settle = () => page.evaluate(() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve))));
  async function take(kind = 'resolve') {
    for (let i = 0; i < 500 && pending.length === 0; i++) await delay(10);
    const item = pending.shift();
    assert.ok(item, `Missing ${kind} request`);
    assert.equal(item.kind, kind);
    return item;
  }
  async function respond(item, json, status = 200) {
    const response = page.waitForResponse(r => r.request() === item.request);
    await item.route.fulfill({ status, json });
    await (await response).finished();
    await settle();
  }
  const wireMap = item => JSON.parse(item.request.postData().match(/name="mapping"\r\n\r\n([^\r]+)/)[1]);
  async function pick(name = 'first.csv') {
    await sheet().locator('input[type=file]').setInputFiles({ name, mimeType: 'text/csv', buffer: Buffer.from('Employee ID,Name,Hub\nTEST1,Fixture,Test Hub\n') });
    return take();
  }
  async function resolveRows(body = matched(101)) {
    const discovery = await pick();
    assert.deepEqual(wireMap(discovery), {});
    await respond(discovery, headersOnly);
    await rematch().click();
    const request = await take();
    assert.deepEqual(wireMap(request), { emp_id: 'Employee ID', name: 'Name', hub: 'Hub' });
    await respond(request, body);
  }
  async function check(name, fn) {
    pending = [];
    page = await context.newPage();
    page.setDefaultTimeout(5000);
    page.on('pageerror', error => errors.push({ name, error: error.message }));
    try {
      await page.goto(`${process.env.WAVES_TEST_ORIGIN || 'http://127.0.0.1:15173'}/dashboard/v2/#waves:7`);
      await page.getByRole('button', { name: 'Upload roster', exact: true }).click();
      await fn();
      results.push({ name, pass: true });
    } catch (error) {
      results.push({ name, pass: false, error: String(error) });
    } finally {
      await page.close();
    }
    console.log(JSON.stringify(results.at(-1)));
  }

  await check('header discovery, explicit Drop and append use only matched IDs', async () => {
    await resolveRows({ ...matched(101), row_count: 3, unmatched: [unmatched(3)], already_member: [{ row_no: 4, emp_id: 'TEST2', specialist_id: 2 }] });
    assert.equal(await add().isEnabled(), false);
    await sheet().getByRole('button', { name: 'Drop', exact: true }).click();
    assert.equal(await add().isEnabled(), true);
    await add().click();
    const request = await take('append');
    assert.deepEqual(request.request.postDataJSON(), { specialist_ids: [101], nomination_source: 'uploaded' });
    await respond(request, { appended: 1, specialist_ids: [101], already_member: [] });
    assert.equal(await sheet().count(), 0);
  });
  await check('mapping changes discard matches and previous Drop choices', async () => {
    await resolveRows({ ...matched(101), unmatched: [unmatched(3)] });
    await sheet().getByRole('button', { name: 'Drop', exact: true }).click();
    await mapping('Name').evaluate(select => {
      select.value = 'ignore';
      select.dispatchEvent(new Event('change', { bubbles: true }));
      select.closest('aside').querySelector('.ui-btn--primary').click();
    });
    assert.equal(pending.length, 0);
    assert.equal(await add().isEnabled(), false);
    assert.equal(await sheet().getByText('Fixture 101', { exact: true }).count(), 0);
    assert.equal(await sheet().getByText(/unmatched rows explicitly dropped/).count(), 0);
  });
  await check('duplicate mapping targets require correction before matching', async () => {
    await resolveRows();
    await mapping('Name').selectOption('emp_id');
    assert.equal(await rematch().isEnabled(), false);
    assert.equal(await add().isEnabled(), false);
    assert.equal(await sheet().getByText('Map each identifier or name field to only one column.').count(), 1);
    assert.equal(pending.length, 0);
  });
  await check('new file immediately discards matches and old headers', async () => {
    await resolveRows();
    await pick('replacement.csv');
    assert.equal(await add().isEnabled(), false);
    assert.equal(await sheet().getByText('Fixture 101', { exact: true }).count(), 0);
    assert.equal(await sheet().getByRole('combobox').count(), 0);
  });
  await check('failed re-match cannot retain an appendable preview', async () => {
    await resolveRows();
    await rematch().click();
    const request = await take();
    assert.equal(await sheet().getByText('Fixture 101', { exact: true }).count(), 0);
    await respond(request, { detail: 'Current mapping rejected' }, 422);
    assert.equal(await add().isEnabled(), false);
    assert.equal(await rematch().isEnabled(), true);
    assert.equal(await sheet().getByText('Current mapping rejected', { exact: true }).count(), 1);
  });
  for (const outcome of ['success', 'error']) {
    await check(`obsolete ${outcome} and finally cannot overwrite or unlock current request`, async () => {
      const old = await pick('obsolete.csv');
      const current = await pick('current.csv');
      await respond(current, headersOnly);
      await rematch().click();
      const resolution = await take();
      await respond(old, outcome === 'success' ? { ...matched(999), header: ['Obsolete'] } : { detail: 'Obsolete upload failure' }, outcome === 'success' ? 200 : 422);
      assert.equal(await rematch().isEnabled(), false);
      assert.equal(await sheet().getByText(/Obsolete/).count(), 0);
      assert.equal(await add().isEnabled(), false);
      await respond(resolution, matched(202));
      assert.equal(await sheet().getByText('Fixture 202', { exact: true }).count(), 1);
      assert.equal(await add().isEnabled(), true);
    });
  }
  await check('mapping edit invalidates an in-flight match response', async () => {
    await resolveRows();
    await rematch().click();
    const old = await take();
    await mapping('Name').selectOption('ignore');
    await respond(old, matched(999));
    assert.equal(await add().isEnabled(), false);
    assert.equal(await sheet().getByText('Fixture 999', { exact: true }).count(), 0);
    await rematch().click();
    const current = await take();
    assert.deepEqual(wireMap(current), { emp_id: 'Employee ID', hub: 'Hub' });
    await respond(current, matched(202));
    assert.equal(await add().isEnabled(), true);
  });
  await check('Fix clears matches and all previous Drop choices', async () => {
    await resolveRows({ ...matched(101), row_count: 3, unmatched: [unmatched(3), unmatched(4)] });
    await sheet().getByRole('button', { name: 'Drop', exact: true }).first().click();
    await sheet().getByRole('button', { name: 'Fix', exact: true }).click();
    assert.equal(await add().isEnabled(), false);
    assert.equal(await sheet().getByText(/unmatched rows explicitly dropped/).count(), 0);
    assert.equal(await sheet().getByText('Fixture 101', { exact: true }).count(), 0);
  });
  await check('append blocks repeated clicks, file drops, edits and close until failure returns', async () => {
    await resolveRows();
    await add().evaluate(button => { button.click(); button.click(); });
    const request = await take('append');
    assert.equal(pending.length, 0);
    for (const button of ['Choose a file', 'Re-match with this mapping', 'Cancel']) {
      assert.equal(await sheet().getByRole('button', { name: button, exact: true }).isEnabled(), false);
    }
    assert.equal(await mapping('Name').isEnabled(), false);
    assert.equal(await sheet().locator('input[type=file]').isEnabled(), false);
    await sheet().locator('.wv-drop').evaluate(drop => {
      const dataTransfer = new DataTransfer();
      dataTransfer.items.add(new File(['Employee ID\nTEST2'], 'blocked.csv', { type: 'text/csv' }));
      drop.dispatchEvent(new DragEvent('drop', { bubbles: true, dataTransfer }));
    });
    await page.locator('.wv-overlay').evaluate(overlay => overlay.click());
    await settle();
    assert.equal(await sheet().count(), 1);
    assert.equal(pending.length, 0);
    assert.equal(await sheet().locator('.wv-drop-title').innerText(), 'first.csv');
    await respond(request, { detail: 'Fixture append failure' }, 500);
    assert.equal(await add().isEnabled(), true);
    assert.equal(await sheet().getByRole('button', { name: 'Choose a file' }).isEnabled(), true);
  });
  await check('changing wave resets the sheet and ignores old append callback', async () => {
    await resolveRows();
    await add().click();
    const old = await take('append');
    await page.evaluate(() => { location.hash = '#waves:8'; });
    // App's route skeleton unmounts the old screen; reopen in the new wave.
    await sheet().waitFor({ state: 'detached' });
    await page.getByRole('button', { name: 'Upload roster', exact: true }).click();
    assert.equal(await sheet().locator('.wv-drop-title').innerText(), 'Drop a CSV or XLSX here');
    assert.equal(await add().isEnabled(), false);
    await respond(old, { appended: 1, specialist_ids: [101], already_member: [] });
    assert.equal(await sheet().count(), 1);
    const current = await pick('wave-eight.csv');
    assert.equal(current.waveId, 8);
    await respond(current, headersOnly);
  });

  fs.writeFileSync(process.env.WAVES_TEST_RESULTS || '/private/tmp/roster-upload-browser-results.json', JSON.stringify({ results, errors,
    mode: 'Local Vite; synthetic fixture APIs only; no production access' }, null, 2));
  await browser.close();
  if (results.some(result => !result.pass) || errors.length) process.exitCode = 1;
})().catch(error => { console.error(error); process.exitCode = 1; });
