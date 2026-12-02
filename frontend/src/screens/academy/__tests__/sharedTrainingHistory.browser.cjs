// Local Vite regression; synthetic responses only, external requests blocked.
const { chromium } = require(process.env.PLAYWRIGHT_MODULE || 'playwright');
const assert = require('node:assert/strict');
const fs = require('node:fs');

(async () => {
  const browser = await chromium.launch({ executablePath: process.env.CHROME_PATH, headless: true });
  const results = [], errors = [];
  try {
    const context = await browser.newContext({ viewport: { width: 1440, height: 1000 } });
    await context.addInitScript(() => localStorage.setItem('TrainingAcademy-tour-seen-v1', '1'));
    const origin = process.env.ACADEMY_TEST_ORIGIN || 'http://127.0.0.1:15173';
    const stamp = '2026-09-05T10:00:00Z';
    const requests = [];
    let delayB = false, releaseB, delayARecord = false, releaseARecord;
    let markBRequested, markARecordRequested;
    const bRequested = new Promise(resolve => { markBRequested = resolve; });
    const aRecordRequested = new Promise(resolve => { markARecordRequested = resolve; });
    const profile = code => ({
      employee_code: code, specialist_id: { A: 42, B: 43, C: null }[code],
      name: `Learner ${code}`, designation: 'FieldSpecialist', dept: 'Logistics', completion_pct: 0,
      enrollments_completed: [], enrollments_in_progress: [], enrollments_not_started: [],
      enrollment_history: [], last_synced_at: stamp,
    });
    const attempt = (course, result, struck = false) => ({
      occurred_on: stamp, place: 'Training hub', course, stream: 'in_person',
      trainer_name: 'Trainer Test', trainer_emp_id: 'T1', result, score: 4,
      valid_until: null, struck, corrected_on: struck ? '2026-09-05T19:00:00Z' : null,
    });
    await context.route('**/*', async route => {
      const req = route.request(), url = new URL(req.url());
      if (url.origin !== origin) return route.abort();
      if (url.pathname === '/auth/whoami') return route.fulfill({ json: { authed: true, email: 'fixture@example.test', tier: 'org_viewer' } });
      if (!url.pathname.startsWith('/v1/') && !url.pathname.startsWith('/specialist-360/')) return route.continue();
      requests.push({ method: req.method(), path: url.pathname });
      if (req.method() !== 'GET') return route.abort();
      const learner = url.pathname.match(/\/learner\/([ABC])$/);
      if (learner) {
        if (learner[1] === 'B' && delayB) await new Promise(resolve => { releaseB = resolve; markBRequested(); });
        return route.fulfill({ json: profile(learner[1]) });
      }
      const record = url.pathname.match(/\/specialist\/(42|43)\/training-record$/);
      if (record) {
        if (record[1] === '42' && delayARecord) await new Promise(resolve => { releaseARecord = resolve; markARecordRequested(); });
        return route.fulfill({ json: { course_states: [], attempts: record[1] === '42' ? [
          attempt('Offline fail for A', 'fail'), attempt('Offline attendance for A', 'done'),
          attempt('Corrected A attempt', 'pass', true),
        ] : [] } });
      }
      if (url.pathname.endsWith('/summary') || url.pathname.endsWith('/sync-status')) return route.fulfill({ json: { last_synced_at: stamp, partial: false } });
      if (url.pathname.endsWith('/legend')) return route.fulfill({ json: { levels: [] } });
      return route.fulfill({ json: {} });
    });
    const page = await context.newPage();
    page.on('pageerror', error => errors.push(error.message));
    const history = page.getByRole('region', { name: 'Training record', exact: true });
    const open = code => page.goto(`${origin}/dashboard/v2/#TrainingAcademy/learner/${code}`);
    const switchTo = code => page.evaluate(code => { location.hash = `#TrainingAcademy/learner/${code}`; }, code);
    const check = async (name, fn) => {
      try { await fn(); results.push({ name, pass: true }); console.log(`PASS ${name}`); }
      catch (error) { results.push({ name, pass: false, error: error.message }); throw error; }
    };

    await check('offline-only learner renders shared history and honest attempt counts', async () => {
      await open('A');
      await history.getByText('Offline fail for A', { exact: true }).waitFor();
      assert.match(await page.locator('#learner').innerText(), /No courses assigned yet/);
      assert.match(await history.innerText(), /Attempts \(MPLE\) 0 · attempts \(in-person\) 3/);
      assert.doesNotMatch(await history.innerText(), /Certified \(MPLE\)/);
      assert.equal(await history.locator('[data-struck="true"]').count(), 1);
      assert.match(await history.locator('[data-struck="true"]').innerText(), /corrected on 6 Sept? 2026/);
      assert.match(await page.locator('.cardhead').innerText(), /Copy and CSV include MPLE assignments only/);
      assert.equal(await history.evaluate(el => getComputedStyle(el).getPropertyValue('--surface-card').trim()), '#FFFFFF');
      assert.ok(await history.locator('.er-table').evaluate(el => el.getBoundingClientRect().width > 500));
    });
    await check('learner switch removes old identity while new profile is pending', async () => {
      delayB = true;
      await switchTo('B');
      await history.waitFor({ state: 'detached' });
      assert.doesNotMatch(await page.locator('#learner').innerText(), /Learner A|Offline fail for A/);
      await bRequested;
    });
    // Release only after checking the pending state; no timer-dependent race.
    assert.ok(releaseB);
    releaseB(); delayB = false;
    await check('new learner receives only their empty history', async () => {
      await history.getByText(/No attempts on either stream yet/).waitFor();
      assert.doesNotMatch(await history.innerText(), /Offline fail for A/);
    });
    await check('unmapped learner shows absence without requesting a null identity', async () => {
      const before = requests.filter(r => r.path.endsWith('/training-record')).length;
      await switchTo('C');
      await page.getByText('No linked FieldSpecialist identity; in-person training history is unavailable.', { exact: true }).waitFor();
      assert.equal(requests.filter(r => r.path.endsWith('/training-record')).length, before);
    });
    await check('obsolete training response cannot appear after learner switch', async () => {
      delayARecord = true;
      await switchTo('A');
      await history.getByText('Loading training record…', { exact: true }).waitFor();
      await aRecordRequested;
      await switchTo('B');
      await history.getByText(/No attempts on either stream yet/).waitFor();
      assert.ok(releaseARecord);
      releaseARecord();
      await page.evaluate(() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve))));
      assert.doesNotMatch(await history.innerText(), /Offline fail for A/);
    });
    assert.deepEqual(errors, []);
    assert.equal(requests.some(r => r.method !== 'GET'), false);
  } finally {
    fs.writeFileSync(process.env.ACADEMY_TEST_RESULTS || '/private/tmp/shared-training-history-browser-results.json', JSON.stringify({ results, errors,
      mode: 'Local Vite; synthetic fixture APIs only; no production access' }, null, 2));
    await browser.close();
  }
})().catch(error => { console.error(error); process.exitCode = 1; });
