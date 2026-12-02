// Local Vite, synthetic APIs only. Run with PLAYWRIGHT_MODULE and CHROME_PATH.
const { chromium } = require(process.env.PLAYWRIGHT_MODULE || 'playwright');
const assert = require('node:assert/strict');
const fs = require('node:fs');

(async () => {
  const browser = await chromium.launch({ executablePath: process.env.CHROME_PATH, headless: true });
  const results = [], errors = [];
  const email = 'fixture@example.test';
  const envelope = { as_of: '2026-09-06T10:00:00Z', test_excluded: { specialist: 0, hubs: 0 }, can_write: true, blocked_on: [] };
  const wave = id => ({ wave_id: id, cohort_id: 1, cohort_type: 'hematoma', cohort_name: 'Fixture', wave_no: id,
    badge_color: 'red', badge_label: 'Hematoma', scope: 'national', state_code: 2110, state_label: 'Draft', delivery_mode: 'in_person',
    course_name: null, selection_window_start: '2026-05-09', selection_window_end: '2026-07-31', member_count: 0,
    trained_on: null, trained_on_planned: '2026-09-15', selection_rule: 'Fixture rule' });
  const member = id => ({ member_id: id, specialist_id: id, emp_id: `EMP${id}`, name: `Fixture ${id}`, hub: 'Test Hub', city: 'BLR',
    draws_n: 0, baseline_rate: null, n_too_low: true, reason: 'uploaded roster', mple_completion: null,
    offline_attendance: null, state_code: 2210, late_joiner: false });
  const proposal = (overrides = {}) => ({ from: 'effectiveness', actor_email: email, created_at: Date.now(),
    cohort_type: 'hematoma', source_wave_id: 6, selection_rule: 'Review source criterion', specialist_ids: [101, 202],
    rows: [101, 202].map(id => ({ specialist_id: id, emp_id: `EMP${id}`, name: `Candidate ${id}`, hub_name: 'Test Hub',
      city_code: 'BLR', baseline_n: 0, baseline_rate: null })), ...overrides });
  const effectMember = id => ({ specialist_id: id, emp_id: `EMP${id}`, name: `Candidate ${id}`, hub_name: 'Test Hub', city_code: 'BLR',
    member_state_code: null, baseline_rate: null, baseline_n: 0, outcome_rate: null, outcome_n: 0, recurred: false,
    had_any_intervention_in_window: false, nomination_source: null, late_joiner_excluded: false });
  const effectVerdict = (cohortType, ids) => {
    const row = (population, n) => ({ population, label: population, n_specialists: n, before_rate_per_1000: 2,
      after_rate_per_1000: 1, change_pct: -50, before_numerator: 1, before_denominator: 500,
      after_numerator: 1, after_denominator: 1000, floor_state: 'ok', change_band: 'improved', drill_before: null, drill_after: null });
    return { as_of: envelope.as_of, provisional: false, scope: { kind: 'national', city_code: null, hub_ids: null, hmo_specialist_id: null },
      test_excluded: envelope.test_excluded, cohort_type: cohortType, wave_id: 6, wave_no: 6, wave_state_code: 2150,
      trained_on: '2026-06-01', window_weeks: 12, window_label: 'Fixture window', attribution_line: 'Fixture attribution',
      limitation_line: 'Fixture limitation', sentence_slots: { scope_label: 'National', cohort_type_label: cohortType, wave_no: 6,
        cohort_n: 2, cohort_before_rate: 2, cohort_after_rate: 1, recurrence_k: 0, recurrence_n: 2,
        overall_before_rate: 2, overall_after_rate: 1, never_trained_n: 1, never_trained_before_rate: 2,
        never_trained_after_rate: 1, comparator_n: ids.length, comparator_before_rate: 2, comparator_after_rate: 1,
        floor_state: 'ok', city_member_n: null, window_weeks: 12, period_label: 'Fixture window' },
      populations: [row('overall', 4), row('cohort', 2), row('not_in_cohort', ids.length)],
      recurrence: { k: 0, n: 2, pct: 0, floor_state: 'ok' }, comparator: { kind: 'natural', rule: 'fixture', note: 'fixture' },
      metric_id: 'hematoma', sibling_wave_ids: [6], sibling_waves: [{ wave_id: 6, wave_no: 6, state_code: 2150, trained_on: '2026-06-01' }],
      late_joiners_excluded_n: 0, degraded: null };
  };
  async function check(name, fn, { writable = true } = {}) {
    const context = await browser.newContext({ viewport: { width: 1440, height: 1000 } });
    const page = await context.newPage();
    page.setDefaultTimeout(7000);
    page.on('pageerror', e => errors.push({ name, error: e.message }));
    const writes = [], waves = [wave(7), wave(8)], members = new Map([[7, []], [8, []]]);
    const scopedWaves = new Map([['national', waves]]), heldRoutes = [], failedEffectCandidates = new Set();
    const env = { ...envelope, can_write: writable, provisional: null };
    let rejectAppend = false;
    const holdNext = matcher => {
      let start, release;
      const started = new Promise(resolve => { start = resolve });
      const response = new Promise(resolve => { release = resolve });
      const held = { matcher, start, response, active: true };
      heldRoutes.push(held);
      return { started, release: value => { held.active = false; release(value) } };
    };
    await context.route('**/*', async route => {
      const req = route.request(), url = new URL(req.url()), path = url.pathname;
      if (url.hostname !== '127.0.0.1') return route.abort();
      const held = heldRoutes.find(h => h.active && h.matcher({ req, url, path }));
      if (held) {
        held.start();
        const response = await held.response;
        if (response) return route.fulfill(response);
      }
      if (path === '/auth/whoami') return route.fulfill({ json: { authed: true, email, tier: writable ? 'training_team' : 'hmo' } });
      if (path === '/v1/people/shell/context') return route.fulfill({ json: {
        identity: { email, name: 'Fixture Trainer', tier: writable ? 'training_team' : 'hmo', role_label: 'Training', specialist_id: null },
        scope: { options: [{ value: 'national', label: 'National', state: 3210, disabled_reason: null },
          { value: 'city', label: 'Bengaluru', state: 3220, disabled_reason: null }], resolution: 'national', default: 'national', city: 'BLR' },
        landing: { route: 'waves', scope: 'national' }, no_scope_message: null,
      } });
      if (path === '/v1/people/shell/as-of') return route.fulfill({ json: { as_of: env.as_of, build_run_state: 3130, run_id: 'fixture', degraded: false } });
      if (path.endsWith('/waves/courses')) return route.fulfill({ json: { courses: [
        { course_name: 'Offline fixture', delivery_mode: 'in_person' }, { course_name: 'Online fixture', delivery_mode: 'online' }], blocked_on: [] } });
      if (path.endsWith('/waves/coverage')) return route.fulfill({ json: { ...env, lines: [], denominator_definition: 'fixture' } });
      if (path.endsWith('/roster/resolve')) {
        const map = JSON.parse(req.postData().match(/name="mapping"\r\n\r\n([^\r]+)/)[1]);
        writes.push({ kind: 'resolve', map });
        return route.fulfill({ json: { header: ['specialist_id'], row_count: 1, unmatched: [], already_member: [], error: null,
          matched: map.specialist_id ? [{ row_no: 2, specialist_id: 101, resolved_emp_id: 'EMP101', resolved_name: 'Fixture 101', resolved_hub: 'Test Hub', matched_on: 'FieldSpecialist ID' }] : [] } });
      }
      if (path.endsWith('/roster/append')) {
        const id = Number(path.split('/').at(-3)), body = req.postDataJSON();
        writes.push({ kind: 'append', id, body });
        if (rejectAppend) return route.fulfill({ status: 422, json: { detail: 'Identity changed; review the roster again' } });
        members.set(id, body.specialist_ids.map(member));
        waves.find(w => w.wave_id === id).member_count = body.specialist_ids.length;
        return route.fulfill({ status: 201, json: { appended: body.specialist_ids.length, specialist_ids: body.specialist_ids, already_member: [] } });
      }
      if (/\/waves\/\d+\/course$/.test(path)) {
        const id = Number(path.split('/').at(-2)), body = req.postDataJSON();
        writes.push({ kind: 'course', id, method: req.method(), body });
        waves.find(w => w.wave_id === id).course_name = body.course_name;
        return route.fulfill({ json: { wave: waves.find(w => w.wave_id === id) } });
      }
      if (path.endsWith('/waves') && req.method() === 'POST') {
        const body = req.postDataJSON();
        writes.push({ kind: 'create', body });
        waves.push({ ...wave(9), ...body, member_count: body.candidate_specialist_ids.length });
        members.set(9, body.candidate_specialist_ids.map(member));
        return route.fulfill({ status: 201, json: { wave_id: 9, cohort_id: 1, wave_no: 9, members_added: body.candidate_specialist_ids.length, state_code: 2110 } });
      }
      if (path.endsWith('/waves')) return route.fulfill({ json: { ...env,
        waves: scopedWaves.get(url.searchParams.get('scope') ?? 'national') ?? [], hmo_scope_hub_ids: null, hmo_empty_message: null } });
      if (/\/waves\/\d+$/.test(path)) {
        const id = Number(path.split('/').at(-1)), w = waves.find(w => w.wave_id === id);
        return route.fulfill({ json: { ...env, wave: w, members: members.get(id) ?? [], course_editable: writable,
          sentence_slots: { wave_name: `Hematoma wave ${id}`, candidates_n: w.member_count, confirmed_n: 0,
            not_selected_n: 0, not_selected_below_floor_n: 0, not_selected_exited_n: 0, wave_state: 'Draft',
            delivery_mode: w.delivery_mode, training_date: null, planned_training_date: w.trained_on_planned,
            offline_recorded_n: 0, offline_unrecorded_n: 0, offline_attended_n: 0, offline_absent_n: 0, offline_passed_n: 0, offline_failed_n: 0, offline_done_n: 0 },
          comparator_note: '', late_joiners: { n: 0, reason: '', specialist_ids: [] }, hmo_scope_hub_ids: null, hmo_empty_message: null } });
      }
      if (path.endsWith('/effect/verdict')) {
        const cohortType = url.searchParams.get('cohort_type') ?? 'hematoma';
        return route.fulfill({ json: effectVerdict(cohortType, cohortType === 'hematoma' ? [101, 202] : [303]) });
      }
      if (path.endsWith('/effect/population/rows')) {
        const cohortType = url.searchParams.get('cohort_type') ?? 'hematoma';
        if (failedEffectCandidates.has(cohortType)) return route.fulfill({ status: 503, json: { detail: 'Delayed candidate fixture failed' } });
        const ids = cohortType === 'hematoma' ? [101, 202] : [303];
        return route.fulfill({ json: { as_of: env.as_of, provisional: false,
          scope: { kind: 'national', city_code: null, hub_ids: null, hmo_specialist_id: null }, test_excluded: env.test_excluded,
          population: 'not_in_cohort', total: ids.length, rows: ids.map(effectMember), next_cursor: null,
          nom1_payload: { cohort_type: cohortType, source_wave_id: 6, specialist_ids: ids, selection_rule: `${cohortType} fixture` } } });
      }
      if (path.startsWith('/v1/') || path.startsWith('/specialist-360/')) return route.fulfill({ status: 503, json: { detail: 'Fixture endpoint not configured' } });
      return route.continue();
    });
    const open = async (hash = '#waves:7', stored = null, key = 'fixture') => {
      await page.goto(`${process.env.WAVES_TEST_ORIGIN || 'http://127.0.0.1:15173'}/dashboard/v2/#waves:7`);
      if (stored) await page.evaluate(({ stored, key }) => sessionStorage.setItem(`effect:nom1:${key}`, JSON.stringify(stored)), { stored, key });
      await page.evaluate(hash => { location.hash = hash }, hash);
      await page.getByRole('heading', { name: 'Members · Hematoma wave 7' }).waitFor();
    };
    try { await fn({ page, writes, open, holdNext, failEffectCandidates: cohort => failedEffectCandidates.add(cohort),
      setProvisional: value => { env.provisional = value }, setScopedWaves: (scope, next) => scopedWaves.set(scope, next), reject: () => { rejectAppend = true } }); results.push({ name, pass: true }); }
    catch (e) { results.push({ name, pass: false, error: e?.stack ?? String(e) }); }
    finally { await context.close(); }
    console.log(JSON.stringify(results.at(-1)));
  }
  for (const provisional of [true, false, null]) {
    await check(`Selection-window badge follows ${provisional} detail freshness`, async ({ page, open, setProvisional }) => {
      setProvisional(provisional);
      await open();
      assert.equal(await page.getByText('Selection window provisional', { exact: true }).count(), provisional === true ? 1 : 0);
      assert.equal(await page.getByText('Latest period provisional', { exact: true }).count(), 0);
    });
  }
  await check('Members-level Add members supports one canonical-ID row', async ({ page, writes, open }) => {
    await open();
    assert.match(await page.locator('.wv-verdict').innerText(), /Planned training date 15 Sep; actual date not recorded/);
    assert.doesNotMatch(await page.locator('.wv-verdict').innerText(), /MPLE module|unwired|DeepSeek/);
    await page.getByRole('button', { name: 'Add members', exact: true }).click();
    const sheet = page.getByRole('dialog', { name: 'Upload roster' });
    await sheet.locator('input[type=file]').setInputFiles({ name: 'one.csv', mimeType: 'text/csv', buffer: Buffer.from('specialist_id\n101\n') });
    await sheet.getByRole('button', { name: 'Re-match with this mapping' }).click();
    await sheet.getByText('Fixture 101', { exact: true }).waitFor();
    assert.deepEqual(writes.filter(w => w.kind === 'resolve').map(w => w.map), [{}, { specialist_id: 'specialist_id' }]);
    await sheet.getByRole('button', { name: 'Add matched rows to candidates' }).click();
    await sheet.waitFor({ state: 'detached' });
    await page.getByText('Fixture 101', { exact: false }).first().waitFor();
    assert.deepEqual(writes.find(w => w.kind === 'append').body, { specialist_ids: [101], nomination_source: 'uploaded' });
  });
  await check('Compatible course setup enables the existing Record training link', async ({ page, writes, open }) => {
    await open();
    assert.equal(await page.getByRole('link', { name: 'Record training', exact: true }).count(), 0);
    await page.getByRole('button', { name: 'Configure course' }).click();
    const sheet = page.getByRole('dialog', { name: 'Configure course' });
    await sheet.getByRole('combobox').selectOption('Offline fixture');
    assert.equal(await sheet.locator('option[value="Online fixture"]').count(), 0);
    await sheet.getByRole('button', { name: 'Save course' }).click();
    await sheet.waitFor({ state: 'detached' });
    const link = page.getByRole('link', { name: 'Record training', exact: true });
    await link.waitFor();
    assert.equal(await link.getAttribute('href'), '#log/new?wave=7&course=Offline%20fixture');
    assert.deepEqual(writes, [{ kind: 'course', id: 7, method: 'PATCH', body: { course_name: 'Offline fixture' } }]);
  });
  await check('Effectiveness candidates are reviewed and only selected IDs reach Create', async ({ page, writes, open }) => {
    await open('#waves?from=effectiveness&nom1=fixture', proposal());
    await page.getByRole('checkbox', { name: 'Select FieldSpecialist 202' }).waitFor();
    assert.equal(writes.length, 0);
    await page.getByRole('checkbox', { name: 'Select FieldSpecialist 202' }).uncheck();
    await page.getByRole('button', { name: 'Create wave with selected' }).click();
    const sheet = page.getByRole('dialog', { name: 'Create a wave' });
    assert.match(await sheet.innerText(), /1 reviewed candidates/);
    await sheet.getByLabel('Until', { exact: true }).fill('2026-07-31');
    await sheet.getByLabel('Course (TrainingAcademy)', { exact: true }).selectOption('Offline fixture');
    assert.equal(await sheet.getByLabel('Delivery', { exact: true }).inputValue(), 'in_person');
    assert.equal(await sheet.getByLabel('Delivery', { exact: true }).isDisabled(), true);
    await sheet.getByRole('button', { name: 'Create', exact: true }).click();
    await page.getByRole('heading', { name: 'Members · Hematoma wave 9' }).waitFor();
    assert.deepEqual(writes[0].body.candidate_specialist_ids, [101]);
    assert.equal(writes[0].body.selection_rule, 'Review source criterion');
    assert.equal(writes[0].body.delivery_mode, 'in_person');
    assert.equal(await page.evaluate(() => sessionStorage.getItem('effect:nom1:fixture')), null);
  });
  await check('Effectiveness append uses the explicitly selected target wave', async ({ page, writes, open }) => {
    await open('#waves?from=effectiveness&nom1=fixture', proposal());
    await page.getByRole('checkbox', { name: 'Select FieldSpecialist 101' }).waitFor();
    await page.getByLabel('Target wave').selectOption('8');
    assert.equal(writes.length, 0);
    await page.getByRole('button', { name: 'Add selected to wave' }).click();
    await page.getByRole('heading', { name: 'Members · Hematoma wave 8' }).waitFor();
    assert.deepEqual(writes, [{ kind: 'append', id: 8, body: { specialist_ids: [101, 202], nomination_source: 'screen_nominated' } }]);
  });
  await check('Failed append retains proposal and exposes the registry rejection', async ({ page, writes, open, reject }) => {
    reject();
    await open('#waves?from=effectiveness&nom1=fixture', proposal());
    await page.getByRole('button', { name: 'Add selected to wave' }).click();
    await page.getByText(/Identity changed; review/).waitFor();
    assert.equal(await page.getByRole('checkbox').count(), 2);
    assert.notEqual(await page.evaluate(() => sessionStorage.getItem('effect:nom1:fixture')), null);
    assert.equal(writes.length, 1);
  });
  for (const [name, stored] of [['missing', null], ['expired', proposal({ created_at: Date.now() - 3600000 })],
    ['foreign', proposal({ actor_email: 'other@example.test' })], ['invalid', proposal({ specialist_ids: [0] })]]) {
    await check(`${name} handoff has no selectable or writable candidates`, async ({ page, writes, open }) => {
      await open('#waves?from=effectiveness&nom1=fixture', stored);
      await page.getByRole('alert').waitFor();
      assert.equal(await page.getByRole('checkbox').count(), 0);
      assert.equal(await page.getByRole('button', { name: 'Add selected to wave' }).count(), 0);
      assert.equal(writes.length, 0);
    });
  }
  await check('Heatmap navigation stays read-only until explicit append', async ({ page, writes, open }) => {
    await open('#waves?source=heatmap&specialist=101&reason=Review+VPP&column=vpp');
    await page.getByRole('checkbox', { name: 'Select FieldSpecialist 101' }).waitFor();
    assert.equal(writes.length, 0);
    await page.getByRole('button', { name: 'Add selected to wave' }).click();
    await page.getByRole('heading', { name: 'Members · Hematoma wave 7' }).waitFor();
    assert.deepEqual(writes[0].body, { specialist_ids: [101], nomination_source: 'screen_nominated' });
  });
  await check('Effectiveness hides stale candidate CTA while changed-filter candidates fail', async ({ page, writes, holdNext, failEffectCandidates }) => {
    await page.goto(`${process.env.WAVES_TEST_ORIGIN || 'http://127.0.0.1:15173'}/dashboard/v2/#effectiveness`);
    const review = page.getByRole('button', { name: /Review 2.*for next wave/ });
    await review.waitFor();
    const delayed = holdNext(({ path, url }) => path.endsWith('/effect/population/rows') &&
      url.searchParams.get('cohort_type') === 'painful_prick_vpp');
    failEffectCandidates('painful_prick_vpp');
    await page.getByRole('tab', { name: 'Painful prick' }).click();
    await delayed.started;
    await review.waitFor({ state: 'detached' });
    assert.equal(await page.getByRole('button', { name: /Review .*for next wave/ }).count(), 0);
    assert.equal(await page.evaluate(() => Object.keys(sessionStorage).filter(k => k.startsWith('effect:nom1:')).length), 0);
    delayed.release();
    await page.getByText('Candidates unavailable.', { exact: true }).waitFor();
    assert.equal(await page.getByRole('button', { name: /Review .*for next wave/ }).count(), 0);
    assert.equal(writes.length, 0);
  });
  await check('Scoped target refresh disables append and drops the removed target', async ({ page, writes, open, holdNext, setScopedWaves }) => {
    await open('#waves?from=effectiveness&nom1=fixture', proposal());
    const target = page.getByLabel('Target wave');
    await target.selectOption('7');
    setScopedWaves('BLR', [wave(8)]);
    const delayed = holdNext(({ path, url, req }) => path.endsWith('/waves') && req.method() === 'GET' && url.searchParams.get('scope') === 'BLR');
    await page.evaluate(() => { location.hash = '#waves?from=effectiveness&nom1=fixture&scope=city' });
    await delayed.started;
    await page.waitForFunction(() => document.querySelector('select[aria-label="Target wave"]')?.disabled === true);
    assert.equal(await target.isDisabled(), true);
    assert.equal(await page.getByRole('button', { name: 'Add selected to wave' }).isDisabled(), true);
    assert.equal(writes.length, 0);
    delayed.release();
    await page.waitForFunction(() => {
      const el = document.querySelector('select[aria-label="Target wave"]');
      return el && !el.disabled && el.value === '8';
    });
    assert.equal(await target.locator('option[value="7"]').count(), 0);
    const visibleTarget = Number(await target.inputValue());
    await page.getByRole('button', { name: 'Add selected to wave' }).click();
    await page.getByRole('heading', { name: 'Members · Hematoma wave 8' }).waitFor();
    assert.equal(writes.at(-1).kind, 'append');
    assert.equal(writes.at(-1).id, visibleTarget);
    assert.notEqual(writes.at(-1).id, 7);
  });
  await check('Wave detail change hides wave 7 actions until wave 8 is current', async ({ page, writes, open, holdNext }) => {
    await open();
    const delayed = holdNext(({ path, req }) => path.endsWith('/waves/8') && req.method() === 'GET');
    await page.getByRole('link', { name: 'Wave 8', exact: true }).click();
    await delayed.started;
    assert.equal(await page.getByRole('heading', { name: 'Members · Hematoma wave 7' }).count(), 0);
    assert.equal(await page.getByRole('button', { name: 'Add members', exact: true }).count(), 0);
    assert.equal(await page.getByRole('button', { name: 'Configure course' }).count(), 0);
    assert.equal(writes.length, 0);
    delayed.release();
    await page.getByRole('heading', { name: 'Members · Hematoma wave 8' }).waitFor();
    await page.getByRole('button', { name: 'Configure course' }).click();
    const sheet = page.getByRole('dialog', { name: 'Configure course' });
    await sheet.getByRole('combobox').selectOption('Offline fixture');
    await sheet.getByRole('button', { name: 'Save course' }).click();
    await sheet.waitFor({ state: 'detached' });
    assert.deepEqual(writes, [{ kind: 'course', id: 8, method: 'PATCH', body: { course_name: 'Offline fixture' } }]);
  });
  await check('Unavailable browser storage surfaces a non-writable candidate error', async ({ page, writes, open }) => {
    await page.addInitScript(() => {
      const getItem = Storage.prototype.getItem;
      Storage.prototype.getItem = function (key) {
        if (String(key).startsWith('effect:nom1:')) throw new DOMException('Storage disabled', 'SecurityError');
        return getItem.call(this, key);
      };
    });
    await open('#waves?from=effectiveness&nom1=fixture');
    await page.getByRole('alert').waitFor();
    assert.match(await page.getByRole('alert').innerText(), /Candidate storage is unavailable/);
    assert.equal(await page.getByRole('checkbox').count(), 0);
    assert.equal(await page.getByRole('button', { name: 'Add selected to wave' }).count(), 0);
    assert.equal(writes.length, 0);
  });
  await check('Read-only viewers cannot add members or configure courses', async ({ page, writes, open }) => {
    await open();
    assert.equal(await page.getByRole('button', { name: 'Add members', exact: true }).count(), 0);
    assert.equal(await page.getByRole('button', { name: 'Configure course' }).count(), 0);
    assert.equal(writes.length, 0);
  }, { writable: false });
  fs.writeFileSync(process.env.WAVE_COMPLETION_RESULTS || '/private/tmp/wave-completion-browser.json', JSON.stringify({ results, errors, mode: 'Synthetic local APIs; no production access' }, null, 2));
  await browser.close();
  if (results.some(r => !r.pass) || errors.length) process.exitCode = 1;
})().catch(e => { console.error(e); process.exitCode = 1 });
