# Vendor — third-party libraries for V2 dashboard

> Pre-vendored per Task #14 (LOCKED 2026-05-15 per cd packet README §Implementation Notes #7).
> Rendering stack for S9 Metrics dashboard. Consumed by the eventual Vite production build (#15) and any in-flight prototype that wants real charts.

## Contents

| File | Version | Size | License | Purpose |
|---|---|---|---|---|
| `chart-4.4.0.umd.min.js` | Chart.js 4.4.0 | 205 KB | MIT | Core chart library — line / bar / doughnut |
| `chartjs-plugin-datalabels-2.2.0.min.js` | 2.2.0 | 13 KB | MIT | Per-point value labels on line + bar charts (S9 paired-card grid) |
| `chartjs-plugin-annotation-3.0.1.min.js` | 3.0.1 | 35 KB | MIT | RAG threshold lines, target-line annotations (dashed orange) |

Total: 253 KB minified, ~70 KB gzipped.

## SRI hashes (SHA-384)

For `<script>` tag integrity attributes:

```html
<script src="/dashboard/vendor/chart-4.4.0.umd.min.js"
        integrity="sha384-e6nUZLBkQ86NJ6TVVKAeSaK8jWa3NhkYWZFomE39AvDbQWeie9PlQqM3pmYW5d1g"
        crossorigin="anonymous"></script>
<script src="/dashboard/vendor/chartjs-plugin-datalabels-2.2.0.min.js"
        integrity="sha384-y49Zu59jZHJL/PLKgZPv3k2WI9c0Yp3pWB76V8OBVCb0QBKS8l4Ff3YslzHVX76Y"
        crossorigin="anonymous"></script>
<script src="/dashboard/vendor/chartjs-plugin-annotation-3.0.1.min.js"
        integrity="sha384-oNtu+d18330MVFpltUTve1DatxCkkctlpA2AC3GulbVFOSqhHdDat3qHse/Lbuek"
        crossorigin="anonymous"></script>
```

## Load order

1. Chart.js core MUST load FIRST (plugins attach to `window.Chart`)
2. Plugins in any order after that
3. Register plugins explicitly:
   ```js
   Chart.register(ChartDataLabels);
   Chart.register(window['chartjs-plugin-annotation']);
   ```

## Why these versions

- **Chart.js 4.4.0** — voc-dashboard production parity (per cd packet `docs/ui-kits/v2-design-from-cd/README.md` §Implementation Notes #7). Same major version AuditLead's team is used to.
- **chartjs-plugin-datalabels 2.2.0** — last 4.x-compatible release (3.x is for Chart.js 5+).
- **chartjs-plugin-annotation 3.0.1** — Chart.js 4.x compatible.

## Source URLs

Downloaded 2026-05-15 from jsdelivr CDN:
- https://cdn.jsdelivr.net/npm/chart.js@4.4.0/dist/chart.umd.min.js
- https://cdn.jsdelivr.net/npm/chartjs-plugin-datalabels@2.2.0/dist/chartjs-plugin-datalabels.min.js
- https://cdn.jsdelivr.net/npm/chartjs-plugin-annotation@3.0.1/dist/chartjs-plugin-annotation.min.js

## Upgrade procedure

1. Update version + SHA-384 hash in this README
2. Re-download via `curl -sSLo <name>-<new>.min.js https://cdn.jsdelivr.net/...`
3. Compute new hash: `openssl dgst -sha384 -binary <file> | openssl base64 -A`
4. Update consuming HTML `<script>` tags with new filename + hash
5. Visual regression test against S9 dashboard

## V-gate (Task #14 part B)

- ✓ 3 libraries vendored at locked versions
- ✓ SRI hashes computed + documented
- ✓ Load order + plugin-register pattern documented
- ✓ Source URLs + upgrade procedure documented
