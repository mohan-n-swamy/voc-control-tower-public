// Actual Hotspots screen with synthetic APIs, followed by isolated CSS cascade
// checks of SummaryBullets in real screen wrappers. The latter are not workflows.
const { chromium } = require(process.env.PLAYWRIGHT_MODULE || 'playwright');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');

const origin = process.env.SUMMARY_TEST_ORIGIN || 'http://127.0.0.1:15174';
const output = process.env.SUMMARY_TEST_RESULTS || '/tmp/specialist-summary-layout.json';
const wrappers = [
  ['record', 'specialistRecord/record.css', ['er-app', 'er-verdict'], true],
  ['waves', 'waves/waves.css', ['waves-app', 'wv-verdict'], true],
  ['exit', 'exitEvidence/exit.css', ['exit-root', 'exit-page', 'exit-verdict', 'exit-verdict-stack'], true],
  ['fleet', 'fleet/fleet.css', ['fleet', 'fleet-verdict', 'fleet-verdict-text']],
  ['visit', 'visit/visit.css', ['vt', 'vt-lead']],
  ['effect', 'effectiveness/effectiveness.css', ['eff-app', 'eff-verdict']],
  ['definitions', 'defs/defs.css', ['defs-app', 'defs-verdict', 'defs-verdict-main']],
  ['raw', 'raw/raw.css', ['raw-app', 'raw-artboard', 'raw-verdict', 'raw-verdict-text']],
  ['scorecard', 'scorecard/scorecard.css', ['sc-root sc-page', 'sc-card', 'sc-verdict']],
  ['governance', 'governance/gov.css', ['gov', 'gov-verdict', 'gov-verdict-main']],
  ['log', 'log/log.css', ['log-app', 'log-body']],
];
const columns = ['vpp', 'mpp', 'hematoma', 'dv_vpp', 'dv_reschedules', 'orders_total'];
const cells = columns.map((column, index) => ({ column, rate_per_1000: index === 0 ? 4.8 : index === 2 ? 0.6 : 1.7,
  numerator: 12, denominator: 1000, band: 'h1', floor_state: 'ok', suppressed: false,
  multi_specialist: false, ci_low: null, ci_high: null, wire_state: 'live' }));
Object.assign(cells[1], { rate_per_1000: null, denominator: 75, floor_state: 'n_too_low', suppressed: true });
Object.assign(cells[3], { rate_per_1000: null, numerator: null, denominator: null, floor_state: 'needs_live_wire', wire_state: 'needs_live_wire' });
Object.assign(cells[4], { rate_per_1000: null, numerator: 4, floor_state: 'below_review_floor', suppressed: true });
const grid = { scope: 'national', scope_label: 'National', period_type: 'rolling', period_days: 90,
  period_start: '2026-06-09', period_end: '2026-09-07', period_label: '90d', channel: 'all', segment: 'all', mode: 'per_1000',
  is_provisional: false, as_of: '2026-09-06T10:00:00Z', test_excluded: { specialist: 0, hubs: 0 },
  sentence_slots: { concentrated_specialist_count: 25, fleet_share_pct: 12.5, drew_in_window_base: 200,
    painful_share_pct: 35.7, above_floor_count: 20, persisted_count: 7, avoidance_risk_count: 2,
    dv_pain_count: 3, suppressed_cell_count: 2, rostered_idle_count: 4, test_excluded_specialists: 0,
    test_excluded_hubs: 0, period_label: '90 days', scope_label: 'National' },
  cities: [{ city_code: 'BLR', city_name: 'Bengaluru', hub_count: 1, specialist_count: 1,
    hubs: [{ hub_id: 10, hub_name: 'Synthetic hub', channel_chip: 'At-Home', hmo_name: 'Synthetic HMO', specialist_count: 1,
      rows: [{ specialist_id: 101, emp_id: 'QA101', name: 'Synthetic FieldSpecialist', is_hmo: false, drew: true,
        cells, remarks: ['Synthetic acceptance scenario'], cohort_badges: [] }] }] }],
  footer: { drew_count: 1, idle_count: 0, suppressed_cells: 2 },
  reschedule_group: { state: 'needs_live_wire', label: 'Source coverage tracked separately' },
  legend: { pending_registry_columns: ['mpp'], floors: { orders: 100 }, bands: {} }, degraded: null };

// Runs in the page: include inherited styles and background layers when checking
// text contrast, so dark wrappers cannot falsely pass using a white background.
function summaryStyle(element) {
  const rgba = value => {
    const canvas = document.createElement('canvas');
    canvas.width = canvas.height = 1;
    const ctx = canvas.getContext('2d');
    ctx.fillStyle = value;
    ctx.fillRect(0, 0, 1, 1);
    return [...ctx.getImageData(0, 0, 1, 1).data];
  };
  const luminance = color => color.slice(0, 3).map(value => {
    const c = value / 255;
    return c <= 0.04045 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4;
  }).reduce((sum, value, index) => sum + value * [0.2126, 0.7152, 0.0722][index], 0);
  return {
    listStyle: getComputedStyle(element).listStyleType,
    text: element.textContent,
    bounds: { left: element.getBoundingClientRect().left, right: element.getBoundingClientRect().right, viewport: innerWidth },
    items: [...element.children].map(item => {
      const style = getComputedStyle(item), layers = [];
      for (let parent = item; parent; parent = parent.parentElement) layers.push(rgba(getComputedStyle(parent).backgroundColor));
      const background = layers.reverse().reduce((base, layer) => base.map((value, index) =>
        value * (1 - layer[3] / 255) + layer[index] * layer[3] / 255), [255, 255, 255]);
      const foreground = rgba(style.color);
      const light = luminance(foreground), dark = luminance(background);
      return { fontSize: style.fontSize, fontWeight: style.fontWeight, display: style.display, whiteSpace: style.whiteSpace,
        color: style.color, background, contrast: (Math.max(light, dark) + 0.05) / (Math.min(light, dark) + 0.05),
        overflow: item.scrollWidth > item.clientWidth + 1 };
    }),
  };
}

function stylesPass(snapshot) {
  return snapshot.listStyle === 'disc' && snapshot.items.length > 0 && snapshot.items.every(item =>
    item.fontSize === '14px' && item.fontWeight === '400' && item.display === 'list-item'
    && item.whiteSpace !== 'nowrap' && !item.overflow && item.contrast >= 4.5);
}

(async () => {
  fs.mkdirSync(path.dirname(output), { recursive: true });
  const browser = await chromium.launch({ executablePath: process.env.CHROME_PATH, headless: true });
  const results = [], errors = [], unexpected = [];
  for (const width of [1440, 390]) {
    const gridResponse = structuredClone(grid);
    const exportLogs = [];
    let heldFilter = null;
    const context = await browser.newContext({ viewport: { width, height: 1100 } });
    const page = await context.newPage();
    let reactUrl, reactDomUrl;
    page.setDefaultTimeout(10000);
    page.on('pageerror', error => errors.push({ width, message: error.message }));
    page.on('request', request => {
      const name = new URL(request.url()).pathname;
      if (name.endsWith('/react.js')) reactUrl = request.url();
      if (name.endsWith('/react-dom_client.js')) reactDomUrl = request.url();
    });
    await context.route('**/*', async route => {
      const request = route.request(), url = new URL(request.url()), endpoint = url.pathname;
      if (['fonts.googleapis.com', 'fonts.gstatic.com'].includes(url.hostname) && request.method() === 'GET') return route.continue();
      if (url.origin === origin && endpoint.endsWith('/heatmap/export-log') && request.method() === 'POST') {
        exportLogs.push(request.postDataJSON());
        return route.fulfill({ json: { ok: true } });
      }
      if (url.origin !== origin || request.method() !== 'GET') {
        unexpected.push({ endpoint, method: request.method() });
        return route.abort();
      }
      if (endpoint === '/auth/whoami') return route.fulfill({ json: { authed: true, email: 'summary-qa@example.test', tier: 'admin' } });
      if (endpoint === '/v1/people/shell/context') return route.fulfill({ json: {
        identity: { email: 'summary-qa@example.test', name: 'QA reviewer', tier: 'admin', role_label: 'Admin', specialist_id: null },
        scope: { options: [{ value: 'national', label: 'National', state: 3210, disabled_reason: null }], resolution: 'national', default: 'national', city: null },
        landing: { route: 'hotspots', scope: 'national' }, no_scope_message: null } });
      if (endpoint === '/v1/people/shell/as-of') return route.fulfill({ json: { as_of: grid.as_of, build_run_state: 3130, run_id: 'synthetic-summary', degraded: false } });
      if (endpoint.endsWith('/heatmap/grid') || endpoint.endsWith('/heatmap/cell')) {
        const kind = endpoint.endsWith('/grid') ? 'grid' : 'cell';
        const snapshot = structuredClone(gridResponse);
        const pending = heldFilter;
        if (pending && url.searchParams.get('channel') === pending.channel
          && url.searchParams.get('segment') === pending.segment) {
          await new Promise(resolve => {
            pending.release[kind] = resolve;
            pending.received[kind]();
          });
        }
        if (kind === 'grid') return route.fulfill({ json: snapshot });
        const cell = snapshot.cities[0].hubs[0].rows[0].cells.find(item => item.column === url.searchParams.get('column'));
        return route.fulfill({ json: { specialist_id: 101, name: 'Synthetic FieldSpecialist', column: cell.column, cell,
          numerator_n: cell.numerator, denominator_n: cell.denominator, persistence: {}, last_intervention: null,
          dv_sentence: null, wire_state: cell.wire_state, drill: { numerator: '', denominator: '' },
          period_start: snapshot.period_start, period_end: snapshot.period_end } });
      }
      if (endpoint.endsWith('/heatmap/audit')) return route.fulfill({ json: { column: 'vpp', curve: [], low_n_exclusions: [], low_n_count: 0 } });
      if (endpoint.startsWith('/v1/') || endpoint.startsWith('/specialist-360/')) {
        unexpected.push({ endpoint, method: request.method() });
        return route.fulfill({ status: 503, json: { detail: 'Synthetic endpoint not configured' } });
      }
      return route.continue();
    });
    try {
      await page.goto(`${origin}/dashboard/v2/#hotspots`);
      await page.locator('.hm-main .summary-bullets li').first().waitFor();
      await page.evaluate(() => document.fonts.ready);
      const summary = await page.locator('.hm-main .summary-bullets').evaluate(summaryStyle);
      const unavailable = page.locator('.hm-cell[data-col="dv_vpp"]');
      const title = await unavailable.getAttribute('title');
      const checks = { sixBodyBullets: summary.items.length === 6 && stylesPass(summary),
        decimalSlotsPreserved: summary.text.includes('12.5%') && summary.text.includes('35.7%'),
        noSummaryH1: await page.locator('.hm-main h1').count() === 0,
        sixMetricCells: await page.locator('.hm-row .hm-cell').count() === 6,
        liveRatePreserved: (await page.locator('.hm-cell[data-col="vpp"] .hm-cell__rate').innerText()) === '4.8',
        floorPreserved: (await page.locator('.hm-cell[data-col="mpp"]').innerText()).includes('n too low'),
        unavailableExplained: (await unavailable.innerText()).includes('Source unavailable')
          && title.includes('Source data is unavailable') && title.includes('not a zero'),
        summaryFitsViewport: summary.bounds.right <= width + 1 && summary.bounds.left >= 0 };
      await page.locator('.hm-main').screenshot({ path: output.replace(/\.json$/, `-${width}-heatmap.png`) });
      const captureBefore = await page.locator('.hm-main').evaluate(element => ({ width: element.getBoundingClientRect().width,
        inlineWidth: element.style.width, gridWidth: element.querySelector('.hm-grid').scrollWidth }));
      const pngEvent = page.waitForEvent('download');
      const exportEvent = page.waitForResponse(response => response.url().includes('/heatmap/export-log') && response.status() === 200);
      await page.getByRole('button', { name: 'PNG', exact: true }).click();
      const png = await pngEvent;
      await exportEvent;
      const pngBytes = fs.readFileSync(await png.path());
      const captureAfter = await page.locator('.hm-main').evaluate(element => ({ width: element.getBoundingClientRect().width, inlineWidth: element.style.width }));
      checks.pngIncludesFullGrid = pngBytes.readUInt32BE(16) >= captureBefore.gridWidth * 2;
      checks.pngRestoresLayout = captureAfter.inlineWidth === captureBefore.inlineWidth
        && Math.abs(captureAfter.width - captureBefore.width) < 2;
      checks.syntheticExportLogged = exportLogs.length === 1 && exportLogs[0].kind === 'png';
      await png.saveAs(output.replace(/\.json$/, `-${width}-heatmap-export.png`));
      const dvCell = gridResponse.cities[0].hubs[0].rows[0].cells[3];
      Object.assign(dvCell, { numerator: 1, denominator: 19, rate_per_1000: null,
        floor_state: 'n_too_low', wire_state: 'live', suppressed: true });
      await page.getByRole('combobox', { name: 'Period', exact: true }).selectOption('30');
      await unavailable.getByText('n too low', { exact: true }).waitFor();
      checks.coveredDvFloorPreserved = !(await unavailable.innerText()).includes('Source unavailable');
      Object.assign(dvCell, { numerator: 1, denominator: 200, rate_per_1000: 5,
        floor_state: 'ok', wire_state: 'live', suppressed: false });
      await page.getByRole('combobox', { name: 'Period', exact: true }).selectOption('60');
      await unavailable.locator('.hm-cell__rate').waitFor();
      checks.coveredDvRatePreserved = (await unavailable.locator('.hm-cell__rate').innerText()) === '5'
        && (await unavailable.locator('.hm-cell__n').innerText()) === 'n=200';
      gridResponse.period_days = 60;
      gridResponse.period_start = '2026-07-09';
      await page.locator('.hm-grid .hm-cell[data-col="dv_vpp"]').click();
      await page.locator('.hm-drill-links a').first().waitFor();
      const delayedFilters = [];
      for (const scenario of [
        { control: 'Channel', value: 'ServiceHub', channel: 'ServiceHub', segment: 'all', numerator: 3, denominator: 250, rate: 12 },
        { control: 'Segment', value: 'pediatric', channel: 'ServiceHub', segment: 'pediatric', numerator: 7, denominator: 350, rate: 20 },
      ]) {
        gridResponse.channel = scenario.channel;
        gridResponse.segment = scenario.segment;
        Object.assign(dvCell, { numerator: scenario.numerator, denominator: scenario.denominator, rate_per_1000: scenario.rate });
        heldFilter = { channel: scenario.channel, segment: scenario.segment, release: {}, received: {} };
        const arrivals = ['grid', 'cell'].map(kind => new Promise(resolve => { heldFilter.received[kind] = resolve; }));
        await page.getByRole('combobox', { name: scenario.control, exact: true }).selectOption(scenario.value);
        await Promise.race([Promise.all(arrivals), page.waitForTimeout(10000).then(() => {
          throw new Error(`Expected both held ${scenario.control} requests`);
        })]);
        const pending = { gridCells: await page.locator('.hm-grid .hm-cell').count(), links: await page.locator('.hm-drill-links a').count() };
        heldFilter.release.grid();
        await page.waitForFunction(rate => document.querySelector('.hm-grid .hm-cell[data-col="dv_vpp"] .hm-cell__rate')?.textContent === String(rate), scenario.rate);
        const gridReadyLinks = await page.locator('.hm-drill-links a').count();
        heldFilter.release.cell();
        await page.locator('.hm-drill-links a').first().waitFor();
        const links = await page.locator('.hm-drill-links a').evaluateAll(nodes => nodes.map(node => ({ text: node.textContent, href: node.getAttribute('href') })));
        const contexts = links.map(link => Object.fromEntries(decodeURIComponent(link.href.slice('#rows/'.length)).split(';').map(part => part.split('='))));
        const checksForFilter = {
          oldGridAndLinksHidden: pending.gridCells === 0 && pending.links === 0,
          oldLinksHiddenUntilCellReady: gridReadyLinks === 0,
          returnedCountsMatch: links[0]?.text.includes(`${scenario.numerator} rows`) && links[1]?.text.includes(`${scenario.denominator} rows`),
          returnedContextMatches: contexts.length === 2 && contexts.every((ctx, index) =>
            ctx.metric_id === 'vpp-per-1000-difficult-vein' && ctx.side === (index === 0 ? 'numerator' : 'denominator')
            && ctx.scope === 'national' && ctx.specialist_id === '101' && ctx.channel === scenario.channel
            && ctx.age_segment === (scenario.segment === 'all' ? undefined : scenario.segment)
            && ctx.period_type === 'custom' && ctx.period_start === gridResponse.period_start
            && ctx.period_end === '2026-09-06' && ctx.rate === String(scenario.rate)),
        };
        delayedFilters.push({ scenario, pass: Object.values(checksForFilter).every(Boolean), checks: checksForFilter, pending, gridReadyLinks, links, contexts });
        heldFilter = null;
      }
      checks.delayedChannelAndSegmentStayConsistent = delayedFilters.every(result => result.pass);
      results.push({ width, screen: 'heatmap', scope: 'Actual screen; synthetic authenticated APIs', pass: Object.values(checks).every(Boolean), checks, summary, unavailableTitle: title,
        delayedFilters, export: { before: captureBefore, after: captureAfter, pngWidth: pngBytes.readUInt32BE(16), pngHeight: pngBytes.readUInt32BE(20), syntheticLog: exportLogs } });
      assert(reactUrl && reactDomUrl, 'Could not locate app React runtime URLs');
      await page.evaluate(async ({ wrappers, reactUrl, reactDomUrl }) => {
        const { default: React } = await import(reactUrl), { default: { createRoot } } = await import(reactDomUrl);
        const { SummaryBullets } = await import('/dashboard/v2/src/components/SummaryBullets.tsx');
        await import('/dashboard/v2/src/screens/specialistRecord/app-ds.css');
        for (const [, css] of wrappers) await import(`/dashboard/v2/src/screens/${css}`);
        document.getElementById('root').hidden = true;
        const container = document.createElement('div');
        container.id = 'summary-cascade-qa';
        // Mirror the real V2Shell ancestor that supplies semantic theme tokens.
        container.className = 'v2-shell';
        container.dataset.theme = 'light';
        document.body.appendChild(container);
        createRoot(container).render(React.createElement(React.Fragment, null, ...wrappers.map(([name, , parents, inverse]) => {
          let content = React.createElement(SummaryBullets, {
            className: inverse ? 'summary-bullets--inverse' : '',
            items: ['Synthetic summary: 4.8 per 1000, 34 people, and 2 completed sessions.',
              'A longer source sentence must retain its figures and wrap as regular body text inside this screen container.'],
          });
          for (const className of [...parents].reverse()) content = React.createElement('div', { className }, content);
          return React.createElement('section', { key: name, 'data-summary-case': name }, content);
        })));
      }, { wrappers, reactUrl, reactDomUrl });
      await page.locator('[data-summary-case] .summary-bullets').first().waitFor();
      for (const [screen] of wrappers) {
        const target = page.locator(`[data-summary-case="${screen}"]`);
        const snapshot = await target.locator('.summary-bullets').evaluate(summaryStyle);
        results.push({ width, screen, scope: 'Summary component in actual wrapper CSS; workflow not mounted', pass: stylesPass(snapshot), summary: snapshot });
        await target.screenshot({ path: output.replace(/\.json$/, `-${width}-${screen}-cascade.png`) });
      }
    } catch (error) {
      results.push({ width, pass: false, error: error.stack || String(error) });
    } finally {
      if (heldFilter) for (const release of Object.values(heldFilter.release)) release();
      await context.close();
    }
  }
  await browser.close();
  fs.writeFileSync(output, JSON.stringify({ scope: 'No production reads/writes or SSO. Actual Heatmap screen is distinct from CSS wrapper smoke checks.', results, errors, unexpected }, null, 2));
  assert(results.length === 24 && results.every(result => result.pass) && !errors.length && !unexpected.length,
    `Summary layout failures: ${output}`);
})().catch(error => { console.error(error.stack || error); process.exitCode = 1; });
