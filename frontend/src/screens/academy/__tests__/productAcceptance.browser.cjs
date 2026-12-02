// Local Vite only. Synthetic APIs; block writes update this fixture, never a server.
const { chromium } = require(process.env.PLAYWRIGHT_MODULE || 'playwright');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');

(async () => {
  const origin = process.env.ACADEMY_TEST_ORIGIN || 'http://127.0.0.1:15174';
  const output = process.env.ACADEMY_TEST_RESULTS || '/private/tmp/TrainingAcademy-product-acceptance-browser.json';
  const browser = await chromium.launch({ executablePath: process.env.CHROME_PATH, headless: true });
  const results = [], errors = [], writes = [];
  const stamp = '2026-09-06T10:00:00Z';
  const names = ['Safety A', 'Safety B', 'Safety C', 'Safety D'];
  const policies = names.map(course_name => ({ course_name, completion_window_days: 7, validity_months: 6,
    tier: 'Mandatory', dept_mandatory: ['ServiceHub'], role_mandatory: ['specialist'], last_edited_by: 'Fixture', last_edited_at: stamp }));
  const policyBefore = JSON.stringify(policies);
  let block = { block_id: '11111111-1111-4111-8111-111111111111', block_name: 'Safety block', description: null,
    audience: 'Both', tier: 'Mandatory', active: true, created_by: 'Fixture', created_at: stamp,
    last_edited_by: 'Fixture', last_edited_at: stamp,
    members: names.slice(0, 3).map((course_name, index) => ({ course_name, position: index + 1 })) };
  let failMembers = false;
  const teamRow = { department: 'ServiceHub', city: 'Bangalore', manager_email: 'manager@example.test', manager_name: 'Fixture Manager',
    assigned: 3, completed: 1, pending: 2, completion_pct: 33.3, not_started_pct: 33.3, overdue_pct: 0, courses: [] };
  const summary = { last_synced_at: stamp, headcount_assigned: 3, enrolled_users: 3, learners_adopted: 2,
    learners_completed: 1, learners_completed_all: 1, learners_doing: 1, learners_not_started: 1,
    pct_adopted: 66.7, pct_completed: 33.3, avg_completion_pct: 50, avg_score: null,
    department_coverage: { known: 3, unknown: 0, total: 3, pct_known: 100 }, by_ladder: {}, by_training: [],
    by_module_type: [], ladder_by_training: [], by_dept: [{ dept_code: 'ServiceHub', dept_name: 'ServiceHub', enrolled_users: 3,
      headcount_assigned: 3, headcount_completed: 1, pct_completed: 33.3, pct_adopted: 66.7 }],
    course_takeups: 2, courses_covered: [{ course_count: 0, learners: 1 }, { course_count: 1, learners: 2 }],
    delivery_monthly: [{ period_start: '2026-09-01', unique_people_trained: 1, courses_delivered: 1 }],
    delivery_weekly: [{ period_start: '2026-08-31', unique_people_trained: 1, courses_delivered: 1 }],
    filter_options: { locations: ['Bangalore'], hubs: [], departments: ['ServiceHub'] } };
  const check = async (name, fn) => {
    try { results.push({ name, pass: true, evidence: await fn() }); }
    catch (error) { results.push({ name, pass: false, error: error.message }); }
    console.log(JSON.stringify(results.at(-1)));
  };
  try {
    const context = await browser.newContext({ viewport: { width: 1440, height: 1000 } });
    await context.addInitScript(() => {
      localStorage.setItem('TrainingAcademy-tour-seen-v1', '1');
      // App.tsx renders this toolbar only under import.meta.env.DEV. It is absent
      // from production and otherwise overlaps the collapsed rail's theme buttons.
      document.addEventListener('DOMContentLoaded', () => {
        const style = document.createElement('style');
        style.textContent = 'nav[aria-label="Developer screen jumper"]{display:none!important}';
        document.head.append(style);
      });
    });
    await context.route('**/*', async route => {
      const request = route.request(), url = new URL(request.url());
      if (url.origin !== origin) return route.abort();
      if (url.pathname === '/auth/whoami') return route.fulfill({ json: { authed: true, email: 'fixture@example.test', tier: 'rbac_admin' } });
      if (!url.pathname.startsWith('/v1/') && !url.pathname.startsWith('/specialist-360/')) return route.continue();
      if (request.method() !== 'GET') {
        writes.push({ method: request.method(), path: url.pathname, body: request.postDataJSON() });
        assert.equal(request.method(), 'PUT');
        assert.equal(url.pathname, `/v1/TrainingAcademy/course-blocks/${block.block_id}/members`);
        if (failMembers) return route.fulfill({ status: 503, json: { detail: 'Fixture membership save failed' } });
        const next = request.postDataJSON().course_names;
        assert.equal(new Set(next).size, next.length);
        assert.ok(next.every(name => names.includes(name)));
        block = { ...block, members: next.map((course_name, index) => ({ course_name, position: index + 1 })) };
        return route.fulfill({ json: block });
      }
      let data = {};
      if (url.pathname.endsWith('/summary')) data = summary;
      else if (url.pathname.endsWith('/sync-status')) data = { last_synced_at: stamp, partial: false };
      else if (url.pathname.endsWith('/legend')) data = { levels: [] };
      else if (url.pathname.endsWith('/me')) data = { employee_code: 'A', name: 'Fixture Learner', is_manager: true };
      else if (url.pathname.endsWith('/course-config/')) data = { courses: policies, role_options: ['specialist'], tier_options: ['Mandatory'], dept_options: ['ServiceHub'] };
      else if (url.pathname.endsWith('/course-config/unconfigured')) data = { courses: [] };
      else if (url.pathname.endsWith('/course-blocks')) data = { blocks: [block] };
      else if (url.pathname.endsWith('/departments/ServiceHub/agents')) data = { dept_code: 'ServiceHub', dept_name: 'ServiceHub', agents: [],
        headcount_active: 3, pct_completed: 33.3, department_coverage_known: 3, department_coverage_total: 3, department_coverage_pct: 100, last_synced_at: stamp };
      else if (url.pathname.endsWith('/learner/A')) data = { employee_code: 'A', specialist_id: null, name: 'Fixture Learner',
        designation: 'FieldSpecialist', dept: 'ServiceHub', completion_pct: 0, enrollments_completed: [], enrollments_in_progress: [],
        enrollments_not_started: [], enrollment_history: [], last_synced_at: stamp };
      else if (url.pathname.endsWith('/trainings')) data = { trainings: [{ training_id: 'A', training_name: 'Safety A' }],
        filter_options: { locations: ['Bangalore'], departments: ['ServiceHub'] } };
      else if (url.pathname.endsWith('/trainings/A/learners')) data = { rows: [] };
      else if (url.pathname.endsWith('/trainings/A')) data = { training_id: 'A', training_name: 'Safety A', headcount_assigned: 3,
        headcount_adopted: 2, headcount_completed: 1, headcount_certified: 0, module_count: 1, ladder_counts: { completed: 1, incomplete: 1, not_started: 1 },
        module_funnel: [], department_breakdown: [], last_synced_at: stamp };
      else if (url.pathname.endsWith('/all-teams')) data = { teams: [{ manager_email: 'manager@example.test', manager_name: 'Fixture Manager', city: 'Bangalore', direct_reports_count: 3 }], current_manager_email: 'manager@example.test' };
      else if (url.pathname.endsWith('/my-team')) data = { manager_name: 'Fixture Manager', direct_reports_count: 3,
        team_completion_pct: 33.3, team_compliance_pct: null, reports: [], last_synced_at: stamp,
        assignment_attribution: { assignment_waves: 0, department_exact: 0, department_pct_exact: null,
          designation_exact: 0, designation_pct_exact: null, location_exact: 0, location_pct_exact: null,
          manager_exact: 0, manager_pct_exact: null } };
      else if (url.pathname.endsWith('/compliance-report')) data = { report_type: 'weekly', period_start: '2026-08-31', period_end: '2026-09-06',
        courses_in_scope: ['Safety A'], assigned: 3, completed: 1, pending: 2, overall_completion_pct: 33.3, benchmark: 95,
        benchmark_met: false, released_at: stamp, due_on: '2026-09-13', needs_intervention: [teamRow], meeting_the_bar: [],
        teams: [teamRow], excluded_learner_count: 0, courses_missing_window: [], as_of: stamp };
      else if (url.pathname.endsWith('/people/movements')) data = { joiners: [], leavers: [], ghosts: [], review: { unresolved: 0, open_conflicts: 0, items: [] }, generated_at: stamp };
      return route.fulfill({ json: data });
    });
    const page = await context.newPage();
    page.on('pageerror', error => errors.push(error.message));
    const go = route => page.goto(`${origin}/dashboard/v2/#TrainingAcademy${route}`);
    const screens = [['Dashboard', '', 'dash'], ['Departments', '/departments/ServiceHub', 'dept'], ['My Team', '/team', 'team'],
      ['Learner Profile', '/learner/A', 'learner'], ['Course', '/course/A', 'course'], ['Course Config', '/config', 'config'],
      ['Compliance Report', '/report', 'report'], ['People Movements', '/people', 'people']];
    for (const width of [1440, 1280, 900, 390]) for (const theme of ['light', 'dark']) for (const [name, route, id] of screens) {
      await check(`${name} ${theme} ${width}px summary typography and wrapping`, async () => {
        await page.setViewportSize({ width, height: 1000 });
        await go(route);
        await page.locator(`#${id} > .head .summary-bullets`).first().waitFor();
        await page.getByRole('button', { name: theme === 'light' ? 'Light' : 'Dark', exact: true }).click();
        await page.locator(`html[data-theme="${theme}"]`).waitFor();
        await page.evaluate(() => Promise.all(document.getAnimations()
          .filter(animation => animation.effect?.getComputedTiming().iterations !== Infinity)
          .map(animation => animation.finished.catch(() => {}))));
        const evidence = await page.locator(`#${id} .summary-bullets`).evaluateAll(lists => lists.map(list => {
          const style = getComputedStyle(list), rect = list.getBoundingClientRect();
          return { text: list.textContent, fontSize: style.fontSize, fontWeight: style.fontWeight, lineHeight: style.lineHeight,
            marker: style.listStyleType, whiteSpace: style.whiteSpace, width: rect.width, right: rect.right,
            wrapping: Array.from(list.children).every(item => item.scrollWidth <= item.clientWidth + 1),
            emphasis: Array.from(list.querySelectorAll('strong')).map(item => getComputedStyle(item).fontWeight) };
        }));
        assert.ok(evidence.length > 0);
        for (const item of evidence) {
          assert.equal(item.fontSize, '14px'); assert.equal(item.fontWeight, '400'); assert.equal(item.lineHeight, '21px');
          assert.equal(item.marker, 'disc'); assert.notEqual(item.whiteSpace, 'nowrap'); assert.equal(item.wrapping, true);
          assert.ok(item.width > 0 && item.right <= width + 1, JSON.stringify(item));
          assert.ok(item.emphasis.every(weight => weight === '600'));
        }
        assert.doesNotMatch(await page.locator(`#${id}`).innerText(), /\bHEADCOUNT\b|\bHeadcount\b/);
        if (id === 'dash') {
          assert.equal(await page.locator('#dash .card').first().evaluate(card => getComputedStyle(card).backgroundColor),
            theme === 'light' ? 'rgb(255, 255, 255)' : 'rgb(21, 24, 26)');
        }
        if (width <= 900) {
          assert.equal(await page.locator('[data-TrainingAcademy-shell]').evaluate(app => app.classList.contains('rc')), true);
          assert.equal(await page.locator('.rail').evaluate(rail => Math.round(rail.getBoundingClientRect().width)), 54);
          assert.equal(await page.locator('.rail > .legend').isVisible(), false);
          assert.equal(await page.getByRole('button', { name: 'Expand menu', exact: true }).getAttribute('aria-expanded'), 'false');
          assert.equal(await page.getByRole('button', { name: 'Dashboard', exact: true }).isVisible(), true);
          assert.equal(await page.locator('.rail').evaluate(rail => {
            const toggle = rail.querySelector('.railtog').getBoundingClientRect();
            const emblem = rail.querySelector('.brand .emb').getBoundingClientRect();
            return toggle.bottom <= emblem.top && getComputedStyle(rail.querySelector('.railtog')).transform === 'none';
          }), true);
        }
        if (width === 390 && theme === 'light') await page.screenshot({ path: path.join(path.dirname(output), `TrainingAcademy-summary-${id}-390.png`), fullPage: true });
        return { summaries: evidence.length, fontSize: '14px', fontWeight: '400', lineHeight: '21px', marker: 'disc', wrapping: true };
      });
    }
    await check('Narrow rail responds to resize and keyboard without overwriting either desktop preference', async () => {
      const railWidth = () => page.locator('.rail').evaluate(rail => Math.round(rail.getBoundingClientRect().width));
      const waitRail = async (collapsed, width) => {
        await page.waitForFunction(collapsed => document.querySelector('[data-TrainingAcademy-shell]')?.classList.contains('rc') === collapsed, collapsed);
        await page.evaluate(() => Promise.all(document.getAnimations().filter(animation => animation.effect?.getComputedTiming().iterations !== Infinity).map(animation => animation.finished.catch(() => {}))));
        assert.equal(await railWidth(), width);
      };
      for (const saved of ['0', '1']) {
        await page.setViewportSize({ width: 1440, height: 1000 });
        await page.evaluate(saved => localStorage.setItem('lms-rail', saved), saved);
        await page.reload();
        await waitRail(saved === '1', saved === '1' ? 54 : 196);
        await page.setViewportSize({ width: 900, height: 1000 });
        await waitRail(true, 54);
        const expand = page.getByRole('button', { name: 'Expand menu', exact: true });
        await expand.focus(); await page.keyboard.press('Enter');
        await waitRail(false, 196);
        assert.equal(await page.locator('.rail > .legend').isVisible(), true);
        await page.setViewportSize({ width: 390, height: 1000 });
        await waitRail(false, 196);
        await page.getByRole('button', { name: 'Collapse menu', exact: true }).focus();
        await page.keyboard.press('Space'); await waitRail(true, 54);
        assert.equal(await page.evaluate(() => localStorage.getItem('lms-rail')), saved);
        await page.getByRole('button', { name: 'Expand menu', exact: true }).click();
        await waitRail(false, 196);
        await page.setViewportSize({ width: 1440, height: 1000 });
        await waitRail(saved === '1', saved === '1' ? 54 : 196);
        assert.equal(await page.evaluate(() => localStorage.getItem('lms-rail')), saved);
      }
      await page.getByRole('button', { name: 'Expand menu', exact: true }).click();
      await waitRail(false, 196);
      return { narrowWidths: [900, 390], collapsedWidth: 54, expandedWidth: 196, keyboard: ['Enter', 'Space'], desktopPreferences: ['0', '1'], restored: true };
    });
    await page.setViewportSize({ width: 1440, height: 1000 });
    const openBlock = async (reload = false) => { await go('/config'); if (reload) await page.reload(); await page.getByRole('tab', { name: 'Course blocks', exact: true }).click(); await page.getByRole('button', { name: 'Manage', exact: true }).click(); };
    const members = () => page.locator('#config table').filter({ has: page.getByRole('button', { name: 'Move Safety A up', exact: true }) });
    const order = () => members().locator('tbody tr td:nth-child(2)').allTextContents();
    const awaitOrder = async expected => { await page.waitForFunction(expected => {
      const table = Array.from(document.querySelectorAll('#config table')).find(table => table.querySelector('[aria-label="Move Safety A up"]'));
      return table && JSON.stringify(Array.from(table.querySelectorAll('tbody tr td:nth-child(2)'), el => el.textContent)) === JSON.stringify(expected);
    }, expected); assert.deepEqual(await order(), expected); };
    await check('Block click ordering persists through reload without changing course policy', async () => {
      await openBlock();
      assert.equal(await page.getByRole('button', { name: 'Move Safety A up', exact: true }).isDisabled(), true);
      assert.equal(await page.getByRole('button', { name: 'Move Safety C down', exact: true }).isDisabled(), true);
      await page.getByRole('button', { name: 'Move Safety B up', exact: true }).click();
      await awaitOrder(['Safety B', 'Safety A', 'Safety C']);
      await openBlock(true); await awaitOrder(['Safety B', 'Safety A', 'Safety C']);
      assert.equal(JSON.stringify(policies), policyBefore);
    });
    await check('Block drag reorders existing membership and transfers an available course', async () => {
      await members().locator('tbody tr').filter({ hasText: 'Safety C' }).dragTo(members().locator('tbody tr').filter({ hasText: 'Safety B' }));
      await awaitOrder(['Safety C', 'Safety B', 'Safety A']);
      const available = page.locator('#config table').filter({ has: page.getByRole('button', { name: 'Add', exact: true }) });
      await available.locator('tbody tr').filter({ hasText: 'Safety D' }).dragTo(members().locator('tbody tr').filter({ hasText: 'Safety B' }));
      await awaitOrder(['Safety C', 'Safety D', 'Safety B', 'Safety A']);
      assert.equal(JSON.stringify(policies), policyBefore);
    });
    await check('Failed block save keeps last persisted order and restores controls', async () => {
      failMembers = true;
      await page.getByRole('button', { name: 'Move Safety A up', exact: true }).click();
      await page.getByRole('alert').filter({ hasText: 'Fixture membership save failed' }).waitFor();
      await awaitOrder(['Safety C', 'Safety D', 'Safety B', 'Safety A']);
      assert.equal(await page.getByRole('button', { name: 'Move Safety A up', exact: true }).isEnabled(), true);
      failMembers = false;
    });
    await check('Delivery grain type-ahead switches chart period without losing source counts', async () => {
      await go(''); await page.locator('#dhGrain').click();
      await page.getByRole('textbox', { name: 'Search delivery grain options', exact: true }).fill('week');
      await page.getByRole('textbox', { name: 'Search delivery grain options', exact: true }).press('Enter');
      await page.locator('#dhPer').click(); await page.getByRole('option', { name: 'Last 2 weeks', exact: true }).click();
      assert.match(await page.locator('#dash').innerText(), /last 1 weeks/);
    });
  } finally {
    fs.writeFileSync(output, JSON.stringify({ mode: 'local Vite; synthetic APIs only; fixture writes never reach a server', results, errors, writes }, null, 2));
    await browser.close();
  }
  if (results.some(result => !result.pass) || errors.length) process.exitCode = 1;
})().catch(error => { console.error(error); process.exitCode = 1; });
