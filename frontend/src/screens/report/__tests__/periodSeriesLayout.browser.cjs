// Synthetic report APIs; real app/CSS, layout, drill tokens and downloads.
const { chromium } = require(process.env.PLAYWRIGHT_MODULE || 'playwright');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');

const origin = process.env.REPORT_TEST_ORIGIN || 'http://127.0.0.1:15174';
const output = process.env.REPORT_TEST_RESULTS || '/tmp/report-table-layout.json';
const metricOrder = ['vpp-per-1000', 'vpp-absolute', 'mpp-per-1000', 'mpp-absolute',
  'hematoma-per-1000', 'hematoma-absolute', 'orders-completed', 'specialist-nps',
  'nps-detractors', 'nps-surveys', 'nps-response-rate', 'painful-prick-events',
  'vpp-per-1000-paediatric', 'vpp-per-1000-geriatric'];
const channelValues = [
  { value: 'D2C', label: 'D2C', channel: 'Direct to consumer', wire_state: 'live' },
  { value: 'B2B', label: 'B2B', channel: 'Business to business', wire_state: 'live' },
  { value: 'eClinic', label: 'eClinic', channel: 'eClinic', wire_state: 'needs_live_wire' },
];
const envelope = { as_of: '2026-09-06T10:00:00Z', data_as_of: '2026-09-06T09:00:00Z',
  provisional: false, scope: { kind: 'national' }, test_excluded: { specialist: 0, hubs: 0 },
  test_rule: 'Synthetic entities only', denominator_basis: 'Synthetic completed orders',
  wire_state: { hematoma: 'live', difficult_vein: 'needs_live_wire', reschedule_reason: 'needs_live_wire' } };

function series(url) {
  const dimension = url.searchParams.get('dimension') || 'city';
  const periodType = url.searchParams.get('period_type') || 'iso_week';
  const order = periodType === 'incentive' ? ['trainer-incentive-vpp-per-1000', 'orders-completed'] : metricOrder;
  const cells = order.map((id, index) => ({ metric_id: id,
    value: id === 'orders-completed' ? 41300 : id === 'nps-response-rate' ? 7.9 : index + 1.2,
    numerator: id === 'orders-completed' ? 41300 : 12 + index, denominator: 41300,
    n_too_low: false, wire_state: id === 'trainer-incentive-vpp-per-1000' ? 'needs_live_wire' : 'live' }));
  const dims = dimension === 'total' ? [null] : dimension === 'channel' ? ['D2C', 'B2B']
    : dimension === 'city_tenure' ? ['Bengaluru × 0–90 days'] : ['Bengaluru', 'Mumbai'];
  return { ...envelope, period: { grain: periodType, since: '2026-08-17', until: '2026-09-06', clamped_to_floor: false },
    period_type: periodType, dimension, dimension_value: null, dimension_values: dims,
    metric_order: order, rem5_floor_orders: 100, blocked_on: [],
    periods: [36, 35, 34].map((week, index) => ({ period_key: `2026-W${week}`, period_label: `Week ${week}`,
      period_start: periodType === 'incentive' ? '2026-08-21' : '2026-08-31',
      period_end: periodType === 'incentive' ? '2026-09-20' : '2026-09-06',
      state_code: 3110, state_alias: 'settled', provisional: index === 0, partial: index === 2, degraded: false,
      rows: dims.map(dim => ({ dim_value: dim, cells })) })),
    sentence_slots: { scope_label: 'National', period_type_label: 'ISO week', period_number: 36,
      period_start: '2026-08-31', period_end: '2026-09-06', is_provisional: true,
      vpp_per_1000: 1.2, mpp_per_1000: 3.2, hematoma_per_1000: 5.2, orders_completed: 41300,
      nps_surveys: 3250, nps_response_rate: 7.9, specialist_nps: 71, nps_detractors: 210,
      vpp_per_1000_pediatric: 6.8, vpp_per_1000_geriatric: 5.1, test_excluded_specialists: 0, test_excluded_hubs: 0 } };
}

(async () => {
  fs.mkdirSync(path.dirname(output), { recursive: true });
  const browser = await chromium.launch({ executablePath: process.env.CHROME_PATH, headless: true });
  const results = [], errors = [], unexpected = [];
  for (const width of [1440, 1024, 390]) {
    const context = await browser.newContext({ viewport: { width, height: 1000 } });
    const page = await context.newPage();
    page.setDefaultTimeout(10000);
    page.on('pageerror', error => errors.push({ width, message: error.message }));
    await context.route('**/*', async route => {
      const request = route.request(), url = new URL(request.url()), endpoint = url.pathname;
      if (['fonts.googleapis.com', 'fonts.gstatic.com'].includes(url.hostname) && request.method() === 'GET') return route.continue();
      if (url.origin !== origin || request.method() !== 'GET') {
        unexpected.push({ origin: url.origin, endpoint, method: request.method() });
        return route.abort();
      }
      if (endpoint === '/auth/whoami') return route.fulfill({ json: { authed: true, email: 'report-qa@example.test', tier: 'admin' } });
      if (endpoint === '/v1/people/shell/context') return route.fulfill({ json: {
        identity: { email: 'report-qa@example.test', name: 'QA reviewer', tier: 'admin', role_label: 'Admin', specialist_id: null },
        scope: { options: [{ value: 'national', label: 'National', state: 3210, disabled_reason: null }],
          resolution: 'national', default: 'national', city: null }, landing: { route: 'report', scope: 'national' }, no_scope_message: null } });
      if (endpoint === '/v1/people/shell/as-of') return route.fulfill({ json: { as_of: envelope.as_of, build_run_state: 3130, run_id: 'synthetic-report', degraded: false } });
      if (endpoint.endsWith('/report/series')) return route.fulfill({ json: series(url) });
      if (endpoint.endsWith('/report/values')) return route.fulfill({ json: { ...envelope,
        dimension: url.searchParams.get('dimension'), values: url.searchParams.get('dimension') === 'channel' ? channelValues
          : ['Bengaluru', 'Mumbai'].map(value => ({ value, label: value, wire_state: 'live' })) } });
      if (endpoint.endsWith('/report/export.csv')) return route.fulfill({ contentType: 'text/csv',
        headers: { 'Content-Disposition': 'attachment; filename="synthetic-report.csv"' }, body: 'metric,value\norders-completed,41300\n' });
      if (endpoint.startsWith('/v1/') || endpoint.startsWith('/specialist-360/')) {
        unexpected.push({ endpoint, method: request.method() });
        return route.fulfill({ status: 503, json: { detail: 'Synthetic endpoint not configured' } });
      }
      return route.continue();
    });
    try {
      await page.goto(`${origin}/dashboard/v2/#report`);
      await page.locator('.rpt-table tbody tr').first().waitFor();
      await page.evaluate(() => document.fonts.ready);
      for (const mode of ['city', 'channel', 'incentive']) {
        if (mode === 'channel') await page.getByRole('group', { name: 'Dimension', exact: true }).getByRole('button', { name: 'Channel', exact: true }).click();
        if (mode === 'incentive') await page.getByRole('button', { name: 'Incentive period', exact: true }).click();
        await page.waitForFunction(count => document.querySelectorAll('.rpt-table thead th').length === count,
          mode === 'city' ? 15 : mode === 'channel' ? 5 : 4);
        await page.locator('.rpt-table tbody tr').first().waitFor();
        const table = page.locator('.rpt-table'), scroll = page.locator('.rpt-scroll').first();
        const snapshot = await table.evaluate(element => ({
          headers: Array.from(element.querySelectorAll('thead th')).map(th => ({
            text: th.innerText, width: th.clientWidth, scrollWidth: th.scrollWidth,
            overflow: th.scrollWidth > th.clientWidth + 1 })),
          rowText: element.querySelector('tbody tr').innerText,
          cellValues: Array.from(element.querySelectorAll('tbody tr:first-child td')).map(td =>
            Array.from(td.childNodes).filter(node => node.nodeType === Node.TEXT_NODE).map(node => node.textContent).join('').trim()),
          definitionHrefs: Array.from(element.querySelectorAll('thead a')).map(link => link.getAttribute('href')),
          drillHrefs: Array.from(element.querySelectorAll('tbody tr:first-child a.rpt-drill')).map(link => link.getAttribute('href')),
          layout: getComputedStyle(element).tableLayout,
          fontsReady: document.fonts.check('600 12.6px Montserrat'),
        }));
        const summary = await page.locator('.rpt .summary-bullets').first().evaluate(element => ({
          listStyle: getComputedStyle(element).listStyleType,
          items: Array.from(element.children).map(item => {
            const style = getComputedStyle(item);
            return { fontSize: style.fontSize, fontWeight: style.fontWeight, display: style.display,
              whiteSpace: style.whiteSpace, overflow: item.scrollWidth > item.clientWidth + 1 };
          }),
        }));
        const before = await scroll.evaluate(element => ({ width: element.clientWidth, total: element.scrollWidth,
          left: element.getBoundingClientRect().left, periodLeft: element.querySelector('tbody tr td').getBoundingClientRect().left }));
        await scroll.evaluate(element => { element.scrollLeft = element.scrollWidth; });
        const after = await scroll.evaluate(element => ({ periodLeft: element.querySelector('tbody tr td').getBoundingClientRect().left,
          lastRight: element.querySelector('thead th:last-child').getBoundingClientRect().right,
          right: element.getBoundingClientRect().right }));
        await scroll.screenshot({ path: output.replace(/\.json$/, `-${width}-${mode}-end.png`) });
        await scroll.evaluate(element => { element.scrollLeft = 0; });
        await scroll.screenshot({ path: output.replace(/\.json$/, `-${width}-${mode}.png`) });
        const checks = {
          headersContained: snapshot.headers.every(header => !header.overflow),
          periodStaysVisible: Math.abs(before.periodLeft - after.periodLeft) < 2,
          lastColumnReachable: after.lastRight <= after.right + 2,
          columnsPreserved: snapshot.headers.length === (mode === 'city' ? 15 : mode === 'channel' ? 5 : 4),
          numericalDataPreserved: snapshot.rowText.includes('41,300'),
          statusPreserved: mode === 'channel' ? snapshot.rowText.includes('channel not yet split')
            : mode === 'incentive' ? snapshot.rowText.includes('Source unavailable') : snapshot.rowText.includes('provisional'),
          definitionsPreserved: snapshot.definitionHrefs.length === (mode === 'city' ? 13 : mode === 'channel' ? 4 : 2)
            && snapshot.definitionHrefs.every(href => href.startsWith('#definitions:')),
          drillLinksPreserved: snapshot.drillHrefs.length === (mode === 'city' ? 18 : mode === 'channel' ? 4 : 1)
            && snapshot.drillHrefs.every(href => href.startsWith('#rows/')),
          summaryBodyStyle: summary.listStyle === 'disc' && summary.items.length > 0
            && summary.items.every(item => item.fontSize === '14px' && item.fontWeight === '400'
              && item.display === 'list-item' && item.whiteSpace !== 'nowrap' && !item.overflow),
        };
        const exports = {};
        if (mode === 'city') {
          checks.exactMetricValues = JSON.stringify(snapshot.cellValues.slice(2)) === JSON.stringify(
            metricOrder.filter(id => id !== 'nps-response-rate').map(id => {
              const value = metricOrder.indexOf(id) + 1.2;
              return id === 'orders-completed' ? '41,300' : id === 'specialist-nps' ? value.toFixed(2)
                : id.includes('per-1000') ? value.toFixed(1) : String(Math.round(value));
            }));
          const csvEvent = page.waitForEvent('download');
          await page.getByRole('button', { name: 'CSV', exact: true }).click();
          const csv = await csvEvent;
          exports.csvName = csv.suggestedFilename();
          exports.csvBytes = fs.readFileSync(await csv.path(), 'utf8');
          checks.serverCsvPreserved = exports.csvName === 'synthetic-report.csv'
            && exports.csvBytes === 'metric,value\norders-completed,41300\n';
          const pngEvent = page.waitForEvent('download');
          await page.getByRole('button', { name: 'PNG', exact: true }).click();
          const png = await pngEvent;
          const pngBytes = fs.readFileSync(await png.path());
          exports.pngWidth = pngBytes.readUInt32BE(16);
          exports.pngHeight = pngBytes.readUInt32BE(20);
          checks.pngIncludesAllColumns = exports.pngWidth >= before.total * 2;
          await png.saveAs(output.replace(/\.json$/, `-${width}-export.png`));
          await table.getByRole('button', { name: 'Hematoma / 1000', exact: true }).click();
          checks.metricSelectionPreserved = await table.getByRole('button', { name: 'Hematoma / 1000', exact: true }).getAttribute('aria-pressed') === 'true';
          await page.getByRole('img', { name: 'Hematoma / 1000 trend', exact: true }).waitFor();
        }
        results.push({ width, mode, pass: Object.values(checks).every(Boolean), checks, snapshot, summary, before, after, exports });
        console.log(JSON.stringify({ width, mode, checks }));
      }
    } catch (error) {
      results.push({ width, pass: false, error: error.stack || String(error) });
    } finally {
      await context.close();
    }
  }
  await browser.close();
  const result = { scope: 'Synthetic API and authenticated identity; real app/CSS/browser only. No SSO, production data or product-wide acceptance.', results, errors, unexpected };
  fs.writeFileSync(output, JSON.stringify(result, null, 2));
  assert(results.length === 9 && results.every(result => result.pass) && !errors.length && !unexpected.length,
    `Layout checks failed; see ${output}`);
})().catch(error => { console.error(error.stack || error); process.exitCode = 1; });
