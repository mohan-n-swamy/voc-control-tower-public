// Local Vite + synthetic APIs only. No production writes or external requests.
const { chromium } = require(process.env.PLAYWRIGHT_MODULE || 'playwright');
const assert = require('node:assert/strict');
const fs = require('node:fs');

(async () => {
  const browser = await chromium.launch({ executablePath: process.env.CHROME_PATH, headless: true });
  const results = [], errors = [];
  try {
    const origin = process.env.WAVES_TEST_ORIGIN || 'http://127.0.0.1:15173';
    const context = await browser.newContext({ viewport: { width: 1440, height: 1000 }, timezoneId: 'Asia/Kolkata' });
    const sessionBodies = [], closeBodies = [], correctionBodies = [], requests = [];
    let closed = false, corrected = false;
    const stamp = '2026-09-05T19:00:00Z';
    const eventDay = '2026-09-06';
    const envelope = { as_of: stamp, test_excluded: { specialist: 0, hubs: 0 }, can_write: true, blocked_on: [] };
    const wave = id => ({
      wave_id: id, cohort_id: 1, cohort_type: 'hematoma', cohort_name: 'Training fixture',
      wave_no: 1, badge_color: 'red', badge_label: 'Safety', scope: 'national',
      state_code: closed && id === 7 ? 2150 : 2120, state_label: closed && id === 7 ? 'Closed' : 'Open',
      delivery_mode: 'in_person', course_name: id === 7 ? 'Safety & Care' : 'Other course',
      selection_window_start: '2026-01-01', selection_window_end: '2026-01-31',
      member_count: 3, trained_on_planned: '2026-09-15', trained_on: closed ? eventDay : null,
    });
    const member = (id, state = 2220) => {
      const saved = sessionBodies.at(-1)?.attendees.find(a => a.specialist_id === id);
      return { member_id: id, specialist_id: id, emp_id: `TEST${id}`, name: `Learner ${id}`,
        hub_id: id === 101 ? 12 : 99, hub: id === 101 ? 'Training Hub' : 'Other Hub', city: 'Bangalore',
        state_code: closed && id !== 104 && state === 2220 ? 2250 : state, draws_n: 10, baseline_rate: null,
        mple_completion: null, offline_attendance: saved ? {
          attended: saved.attended, attended_on: eventDay, result: saved.result,
          score: saved.score, max_score: 20,
        } : null,
      };
    };
    await context.route('**/*', async route => {
      const req = route.request(), url = new URL(req.url());
      if (url.origin !== origin) return route.abort();
      if (url.pathname === '/auth/whoami') return route.fulfill({ json: { authed: true, email: 'fixture@example.test', tier: 'training_team' } });
      if (!url.pathname.startsWith('/v1/') && !url.pathname.startsWith('/specialist-360/')) return route.continue();
      requests.push({ method: req.method(), path: url.pathname, date: url.searchParams.get('date') });
      if (url.pathname === '/v1/people/shell/context') return route.fulfill({ json: {
        identity: { email: 'fixture@example.test', name: 'Fixture Trainer', tier: 'training_team', role_label: 'Training team', specialist_id: null },
        scope: { options: [{ value: 'national', label: 'National', state: 3210, disabled_reason: null }], resolution: 'national', default: 'national', city: null },
        landing: { route: 'waves', scope: 'national' }, no_scope_message: null,
      } });
      if (url.pathname === '/v1/people/shell/as-of') return route.fulfill({ json: { as_of: stamp, build_run_state: 3130, run_id: 'fixture', degraded: false } });
      if (url.pathname === '/specialist-360/v1/waves') return route.fulfill({ json: { ...envelope, waves: [wave(7)], hmo_scope_hub_ids: null, hmo_empty_message: null } });
      if (/\/waves\/[78]$/.test(url.pathname)) {
        const id = Number(url.pathname.split('/').at(-1));
        return route.fulfill({ json: { ...envelope, wave: wave(id), sentence_slots: {}, members: id === 7 ? [member(101), member(102), member(103, 2230)] : [member(104)], comparator_note: '', late_joiners: { n: 0, reason: '', specialist_ids: [] }, hmo_scope_hub_ids: null, hmo_empty_message: null } });
      }
      if (url.pathname === '/specialist-360/v1/waves/coverage') return route.fulfill({ json: { ...envelope, lines: [], denominator_definition: 'synthetic fixture' } });
      if (url.pathname === '/specialist-360/v1/log/courses') return route.fulfill({ json: {
        as_of: stamp, write_gate: { trainer_tier_present: true, writes_enabled: true },
        courses: ['Safety & Care', 'Other course'].map(course_name => ({ course_name, kind: 'certifying', delivery_mode: 'in_person', max_score: 20, validity_months: null })),
      } });
      if (url.pathname === '/specialist-360/v1/log/places') return route.fulfill({ json: { places: [
        { place_id: 12, place_name: 'Training Hub', place_kind: 'hub', city_code: 'Bangalore', channel: 'home', is_active: true },
      ] } });
      if (url.pathname === '/specialist-360/v1/log/sessions' && req.method() === 'POST') {
        sessionBodies.push(req.postDataJSON());
        return route.fulfill({ status: 201, json: { session_id: 1, attendance_ids: [1, 2] } });
      }
      if (url.pathname === '/specialist-360/v1/log/sessions') return route.fulfill({ json: { as_of: stamp, sessions: url.searchParams.get('date') === eventDay ? [{
        session_id: 900, occurred_at: stamp, course_name: 'Boundary course', entry_mode: 'field',
        trainer: { specialist_id: null, name: 'Fixture Trainer', emp_id: null }, logged_by: 'fixture@example.test',
        state_code: 4120, state_alias: 'logged', counts: { attended: 1, passed: corrected ? 0 : 1, failed: corrected ? 1 : 0, done: 0, absent: 0 },
        attendees: [{ attendance_id: corrected ? 902 : 901, specialist_id: 901, emp_id: 'TEST901', name: 'Boundary learner',
          attended: true, result: corrected ? 'fail' : 'pass', score: null, remark: null, state_code: 4220, state_alias: 'current',
          superseded_by_id: null, supersedes_id: corrected ? 901 : null, void_reason: null, intervention_id: null }],
      }] : [] } });
      if (url.pathname === '/specialist-360/v1/log/attendance/901/correction') {
        correctionBodies.push(req.postDataJSON()); corrected = true;
        return route.fulfill({ json: { attendance_id: 902 } });
      }
      if (url.pathname === '/specialist-360/v1/waves/7/close') {
        closeBodies.push(req.postDataJSON()); closed = true;
        return route.fulfill({ json: { wave: wave(7), members_archived: 2, emitted: { interventions: 0 } } });
      }
      return route.fulfill({ status: 503, json: { detail: 'Synthetic endpoint unavailable' } });
    });
    const page = await context.newPage();
    page.setDefaultTimeout(10000);
    page.on('pageerror', error => errors.push(error.message));
    const check = async (name, fn) => {
      try { await fn(); results.push({ name, pass: true }); console.log(`PASS ${name}`); }
      catch (error) { results.push({ name, pass: false, error: error.message }); throw error; }
    };
    await page.goto(`${origin}/dashboard/v2/#waves:7`);
    await check('close requires saved evidence and offers the sole training writer', async () => {
      await page.getByRole('button', { name: 'Close wave', exact: true }).click();
      const dialog = page.getByRole('dialog');
      assert.equal(await dialog.getByRole('button', { name: 'Close wave', exact: true }).isEnabled(), false);
      assert.equal(await dialog.locator('input').count(), 0);
      assert.match(await dialog.innerText(), /2 confirmed members still need saved/);
      await dialog.getByRole('link', { name: 'Record training', exact: true }).click();
      await page.getByRole('button', { name: /Training Hub/ }).click();
      assert.match(page.url(), /#log\/new\?wave=7&course=Safety%20%26%20Care/);
    });
    await check('cross-hub confirmed roster needs explicit results and excludes comparator', async () => {
      await page.locator('.log-person').first().waitFor();
      assert.equal(await page.locator('.log-person').count(), 2);
      assert.match(await page.locator('.log-body').innerText(), /Learner 102/);
      assert.doesNotMatch(await page.locator('.log-body').innerText(), /Learner 103/);
      assert.equal(requests.some(r => /\/places\/\d+\/people$/.test(r.path)), false);
      assert.equal(await page.getByRole('button', { name: 'Save', exact: true }).isEnabled(), false);
      await page.locator('.log-person').filter({ hasText: 'Learner 101' }).getByRole('button', { name: 'Pass', exact: true }).click();
      assert.equal(await page.getByRole('button', { name: 'Save', exact: true }).isEnabled(), false);
      await page.locator('.log-person').filter({ hasText: 'Learner 102' }).getByRole('button', { name: 'Absent', exact: true }).click();
      await page.getByLabel('Session date and time').fill('2026-09-06T00:30');
    });
    await check('IST-day session remains visible after correction reload', async () => {
      await page.locator('.log-today summary').press('Enter');
      await page.getByText('Boundary learner · pass', { exact: true }).waitFor();
      assert.equal(requests.filter(r => r.path === '/specialist-360/v1/log/sessions' && r.method === 'GET').at(-1).date, eventDay);
      await page.locator('.log-attendee-row').filter({ hasText: 'Boundary learner' }).getByRole('button', { name: 'Correct', exact: true }).press('Enter');
      const dialog = page.getByRole('dialog', { name: 'Correct this attendance' });
      await dialog.getByRole('button', { name: 'Fail', exact: true }).click();
      await dialog.getByPlaceholder('Why the original row was wrong').fill('Fixture correction');
      const reloaded = page.waitForResponse(r => new URL(r.url()).pathname === '/specialist-360/v1/log/sessions' && r.request().method() === 'GET');
      await dialog.getByRole('button', { name: 'Supersede row', exact: true }).click();
      const response = await reloaded;
      assert.equal(new URL(response.url()).searchParams.get('date'), eventDay);
      await page.getByText('Boundary learner · fail', { exact: true }).waitFor();
      assert.equal(correctionBodies.length, 1);
      assert.equal(correctionBodies[0].result, 'fail');
      await page.locator('.log-today summary').press('Enter');
    });
    await check('single save preserves wave identity and explicit absence in persistent outbox', async () => {
      const sent = page.waitForResponse(r => r.url().endsWith('/v1/log/sessions') && r.request().method() === 'POST');
      await page.getByRole('button', { name: 'Save', exact: true }).click();
      await (await sent).finished();
      assert.equal(sessionBodies.length, 1);
      assert.equal(sessionBodies[0].wave_id, 7);
      assert.equal(sessionBodies[0].course_name, 'Safety & Care');
      assert.equal(sessionBodies[0].trainer_specialist_id, null);
      assert.equal(Date.parse(sessionBodies[0].occurred_at), Date.parse(stamp));
      assert.deepEqual(sessionBodies[0].attendees.map(a => [a.specialist_id, a.attended, a.result]), [[101, true, 'pass'], [102, false, null]]);
      assert.equal(await page.getByRole('button', { name: 'Queued on this device' }).isEnabled(), false);
      const outbox = await page.evaluate(() => JSON.parse(localStorage.getItem('voc-ct-log-outbox-v1')));
      assert.deepEqual(outbox[0].payload, sessionBodies[0]);
    });
    await check('return to wave reviews saved absence and closes without a second training write', async () => {
      await page.getByRole('link', { name: 'Back to wave 7' }).click();
      await page.getByRole('button', { name: 'Close wave', exact: true }).click();
      const dialog = page.getByRole('dialog');
      assert.match(await dialog.innerText(), /Absent/);
      assert.match(await dialog.innerText(), /latest saved session: 6 Sep/);
      assert.equal(await dialog.locator('input').count(), 0);
      assert.equal(await dialog.getByRole('link', { name: 'Record training', exact: true }).count(), 0);
      const done = page.waitForResponse(r => r.url().endsWith('/waves/7/close'));
      await dialog.getByRole('button', { name: 'Close wave', exact: true }).click();
      await (await done).finished();
      assert.deepEqual(closeBodies, [{}]);
      assert.equal(sessionBodies.length, 1);
    });
    await check('new log wave resets old people and ignores an untrusted course query', async () => {
      await page.evaluate(() => { location.hash = '#log/new?wave=8&course=Wrong'; });
      await page.getByRole('button', { name: /Training Hub/ }).click();
      await page.locator('.log-person').first().waitFor();
      assert.equal(await page.locator('.log-person').count(), 1);
      assert.match(await page.locator('.log-body').innerText(), /Learner 104/);
      assert.match(await page.locator('.log-summary').innerText(), /Other course/);
      assert.doesNotMatch(await page.locator('.log-body').innerText(), /Learner 101|Learner 102|Wrong/);
      assert.equal(await page.getByRole('button', { name: 'Save', exact: true }).isEnabled(), false);
    });
    await check('invalid wave context refuses ad-hoc fallback', async () => {
      await page.evaluate(() => { location.hash = '#log/new?wave=bad&course=Safety'; });
      await page.getByText('Invalid wave id.', { exact: true }).waitFor();
      assert.equal(await page.getByRole('button', { name: 'Save', exact: true }).count(), 0);
    });
    assert.deepEqual(errors, []);
  } finally {
    fs.writeFileSync(process.env.WAVE_LOG_TEST_RESULTS || '/private/tmp/wave-log-browser-results.json', JSON.stringify({ results, errors,
      mode: 'Local Vite; synthetic fixture APIs only; no production access' }, null, 2));
    await browser.close();
  }
})().catch(error => { console.error(error); process.exitCode = 1; });
