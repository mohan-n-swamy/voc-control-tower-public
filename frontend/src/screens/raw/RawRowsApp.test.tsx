// C7 frontend pins for V2-RAW. This repo's vitest runs in the NODE environment (no
// jsdom, no @testing-library — see vite.config.ts), so the screen is rendered through
// react-dom/server with the API hooks mocked, and the binary source rules (no forbidden
// tokens, no max-width rule, no hand-built #rows hrefs) are tested as source contracts.
import { readFileSync, readdirSync } from 'node:fs'
import { fileURLToPath } from 'node:url'
import { renderToStaticMarkup } from 'react-dom/server'
import { describe, expect, it, vi } from 'vitest'

import type { EnrichedRow, RowsResponse } from '../../api/rows'
import { EMPTY_STATE_TEXT, NO_HMO_TEXT, paginationText, rawFooterLines, sentenceParts } from './rawHelpers'

const EM_DASH = String.fromCharCode(8212)
const here = (p: string) => fileURLToPath(new URL(p, import.meta.url))

let payload: RowsResponse | null = null
let failure: { status: number; message: string; detail: string | null; reason: string | null } | null = null

vi.mock('../../api/rows', async () => {
  const actual = await vi.importActual<typeof import('../../api/rows')>('../../api/rows')
  return {
    ...actual,
    useRows: () => ({ data: payload, loading: false, error: failure }),
    logPngExport: vi.fn(),
  }
})
vi.mock('../../api/client', async () => {
  const actual = await vi.importActual<typeof import('../../api/client')>('../../api/client')
  return { ...actual, useApi: () => ({ data: null, loading: false, error: null, authExpired: false, retry: () => {} }), apiDownload: vi.fn() }
})

const { default: RawRowsApp } = await import('./RawRowsApp')

function row(over: Partial<EnrichedRow> = {}): EnrichedRow {
  return {
    request_id: 'BLR1007556',
    alnum_request_id: 'BLR1007556',
    created_at: '2026-07-03T04:10:00Z',
    completed_at: '2026-07-03T06:00:00Z',
    e_date: '2026-07-03',
    specialist_id: 40,
    emp_id: 'OH1040',
    name: 'Ravi K',
    tenure_months: 7,
    doj: '2026-01-05',
    hub_id: 12,
    hub_name: 'Westside',
    city: 'BLR',
    channel: 'At-Home',
    collection_type: 'At-Home',
    hmo_name: 'HMO One',
    hmo_emp_id: 'OH77',
    area_manager_name: null,
    area_manager_emp_id: null,
    nps: 2,
    needle_prick_experience: 'Painful',
    prick_count: 'One',
    is_painful: true,
    is_mpp: false,
    nps_lte3: true,
    is_hematoma: null,
    feedback_comment: null,
    patient_age: 34,
    patient_age_min: 34,
    patient_age_max: 34,
    age_segment: 'neither',
    is_paediatric: false,
    is_geriatric: false,
    grooming_violation_count: 0,
    penalty_issue_type: null,
    voc_case_id: null,
    case_status: null,
    cohort_name: null,
    wave: null,
    trained_at: null,
    in_cohort_at_event_time: false,
    patient_number_masked: '****3210',
    row_state_code: 3020,
    row_state_alias: 'Active',
    ...over,
  }
}

function response(over: Partial<RowsResponse> = {}, ctxOver: Partial<RowsResponse['context']> = {}): RowsResponse {
  return {
    context: {
      metric_id: 'vpp-per-1000',
      metric_label: 'VPP / 1000',
      definition_url: '#definitions:vpp-per-1000',
      side: 'numerator',
      scope: 'BLR',
      scope_label: 'BLR',
      period_type: 'month',
      period_start: '2026-07-01',
      period_end: '2026-07-31',
      period_label: 'Jul 2026',
      filters_applied: { hub_id: '12' },
      saved_filter: null,
      is_provisional: true,
      as_of: '2026-08-26T20:45:00Z',
      test_excluded: { specialist: 430, hubs: 21 },
      sentence_slots: {
        'scope-label': 'BLR',
        'period-label': 'Jul 2026',
        'metric-label': 'VPP / 1000',
        rate: null,
        'numerator-n': 6,
        'numerator-phrase': 'painful pricks',
        'denominator-n': 1224,
        'denominator-phrase': 'completed orders',
        side: 'numerator',
        'side-n': 6,
        'as-of': '2026-08-26T20:45:00Z',
      },
      numerator_n: 6,
      denominator_n: 1224,
      ...ctxOver,
    },
    rows: [row(), row({ request_id: 'BLR1007557', alnum_request_id: 'BLR1007557', hmo_name: null })],
    total_rows: 6,
    page: 1,
    page_size: 50,
    saved_filters: [
      { key: 'painful_pricks', label: 'Painful pricks', wire_state: 'live', reason: null },
      { key: 'dv_reschedules', label: 'DV reschedules', wire_state: 'needs_live_wire', reason: 'feed not landed' },
    ],
    degraded: null,
    superseded_note: null,
    inactive_note: null,
    ...over,
  }
}

const TOKEN = encodeURIComponent('metric_id=vpp-per-1000;side=numerator;scope=BLR;period_type=month;period_start=2026-07-01;hub_id=12')

function render(sub = `/${TOKEN}`): string {
  return renderToStaticMarkup(<RawRowsApp sub={sub} />)
}

describe('RawRowsApp (C1 / C6)', () => {
  it('renders the caller context chips, the locked sentence, both side counts and the definitions link', () => {
    payload = response()
    failure = null
    const html = render()
    expect(html).toContain('Metric: VPP / 1000')
    expect(html).toContain('Period: Jul 2026')
    expect(html).toContain('Side: numerator')
    expect(html).toContain('Filters: hub_id = 12')
    expect(html).toContain('Test entities excluded: 430 FieldSpecialist, 21 hubs')
    expect(html).toContain(`href="#definitions:vpp-per-1000"`)
    expect(html).toContain(`BLR, Jul 2026, VPP / 1000 = ${EM_DASH}.`)
    expect(html).toContain('6 painful pricks over 1,224 completed orders.')
    expect(html).toContain('Showing the 6 numerator rows.')
    expect(html).toContain('Numerator (6)')
    expect(html).toContain('Denominator (1,224)')
    expect(html).toContain('Jul 2026 provisional')
  })

  it('renders ten group headers in lld §2 order and the ServiceHub grouping for a null HMO', () => {
    payload = response()
    const html = render()
    const groups = [...html.matchAll(/class="raw-th-group"[^>]*>([^<]+)</g)].map(m => m[1])
    expect(groups).toEqual(['Event', 'FieldSpecialist', 'Placement', 'Leadership', 'Signal', 'Patient', 'Governance', 'Complaint', 'Cohort', 'PII'])
    expect(html).toContain('In cohort at event')
    expect(html).toContain(NO_HMO_TEXT)
    expect(html).toContain('****3210')
  })

  it('renders the dashed source-unavailable chip for dv_reschedules with aria-disabled', () => {
    payload = response()
    const html = render()
    expect(html).toMatch(/raw-chip-dashed[^>]*aria-disabled="true"[^>]*>DV reschedules</)
    expect(html).toContain('Source unavailable')
    expect(html).not.toContain('NEEDS_LIVE_WIRE')
  })

  it('empty state renders the locked string and the definitions link — distinct from degraded', () => {
    payload = response({ rows: [], total_rows: 0 })
    const html = render()
    expect(html).toContain('No rows match.')
    expect(html).toContain('If a count on the previous screen said otherwise, open an issue against the metric.')
    expect(EMPTY_STATE_TEXT).toBe('No rows match. If a count on the previous screen said otherwise, open an issue against the metric.')
    expect(html).toContain('Definitions: VPP / 1000')
    expect(html).not.toContain('raw-banner-danger')
  })

  it('a 3040 partition renders the degraded banner, never an empty table', () => {
    payload = response({ rows: [], total_rows: 0, degraded: { state_code: 3040, state_alias: 'Suspended', message: 'build failed for a partition in range — rows incomplete', partitions: ['2026-07-01'] } })
    const html = render()
    expect(html).toContain('raw-banner-danger')
    expect(html).toContain('rows incomplete')
    expect(html).not.toContain('No rows match.')
  })

  it('a 503 renders the STOP string from the server, not a fallback list', () => {
    payload = null
    failure = { status: 503, message: 'API 503: x', detail: 'fact table not built — specialist_wbr.order_fact absent; run the MEA-1 build', reason: null }
    const html = render()
    expect(html).toContain('STOP')
    expect(html).toContain('fact table not built')
    expect(html).not.toContain('raw-table')
    failure = null
  })

  it('an unreadable token renders an error, never a swallowed default list', () => {
    payload = null
    const html = render(`/${encodeURIComponent('metric_id=x;hub=1')}`)
    expect(html).toContain('This link cannot be read.')
  })
})

describe('helpers (C3 / C6 pins)', () => {
  it('sentenceParts re-joins to the locked sentence with grouped numbers and an IST stamp', () => {
    const { headline, bullets } = sentenceParts(response().context.sentence_slots)
    expect(headline).toBe(`BLR, Jul 2026, VPP / 1000 = ${EM_DASH}.`)
    expect(bullets).toEqual(['6 painful pricks over 1,224 completed orders.', 'Showing the 6 numerator rows.', 'Data as of 27 Aug 02:15 IST.'])
  })

  it('PNG footer carries ≥4 lines: scope, period, side+filters, as-of; provisional named', () => {
    const lines = rawFooterLines(response().context)
    expect(lines.length).toBeGreaterThanOrEqual(4)
    expect(lines[0]).toBe('scope: BLR')
    expect(lines[1]).toBe('period: Jul 2026 (provisional)')
    expect(lines[2]).toBe('side: numerator · filters: hub_id = 12')
    expect(lines[3]).toContain('data as of 27 Aug 02:15 IST')
    expect(lines.join('\n')).toContain('provisional')
  })

  it('pagination states the real total; em dash while unknown', () => {
    expect(paginationText(1, 50, 6, 6, 42)).toBe('6 of 6 rows · 42 columns')
    expect(paginationText(2, 50, 1224, 50, 42)).toBe('Rows 51 to 100 of 1,224 · page 2 of 25 · 42 columns')
    expect(paginationText(1, 50, null, 0, 42)).toBe(`Rows ${EM_DASH} of ${EM_DASH} · 42 columns`)
  })
})

describe('source contracts (C1 §6, C3 §6, R64)', () => {
  const dir = here('.')
  const files = readdirSync(dir).filter(f => /\.(tsx?|css)$/.test(f) && !f.includes('.test.'))
  const sources = Object.fromEntries(files.map(f => [f, readFileSync(here(`./${f}`), 'utf8')]))

  it('no forbidden tokens on the production path', () => {
    const forbidden = /sampleData|placeholder="lorem|lorem|fakeUser|dummy|TODO: wire later/
    for (const [f, src] of Object.entries(sources)) {
      if (f.endsWith('.tsx') || f.endsWith('.ts')) expect(src, f).not.toMatch(forbidden)
    }
    expect(readFileSync(here('../../api/rows.ts'), 'utf8')).not.toMatch(forbidden)
  })

  it('raw.css has no max-width media rule (desktop 1440 only)', () => {
    expect(sources['raw.css']).not.toMatch(/@media \(max-width/)
  })

  it('no client-side CSV assembly or second PNG implementation', () => {
    for (const [f, src] of Object.entries(sources)) {
      expect(src, f).not.toMatch(/text\/csv|toCsv|html2canvas|toPng\(/)
    }
  })

  it('no unmasked patient_number field name in the screen folder', () => {
    for (const [f, src] of Object.entries(sources)) {
      expect(src, f).not.toMatch(/\bpatient_number\b(?!_masked)|patientNumber\b/)
    }
  })

  it('no hand-built #rows href — every drill goes through lib/drill.ts', () => {
    for (const [f, src] of Object.entries(sources)) {
      expect(src, f).not.toMatch(/['"]#rows\//)
    }
  })
})
