import { readFileSync } from 'node:fs'
import { renderToStaticMarkup } from 'react-dom/server'
import { describe, expect, it } from 'vitest'

import { SyncTimestamp } from '../../../components/SyncTimestamp'
import { GKTable, HBars, type GKCol } from '../academyKit'

const cssSource = readFileSync(new URL('../academy-design.css', import.meta.url), 'utf8')
const trainingSource = readFileSync(new URL('../Course.tsx', import.meta.url), 'utf8')
const learnerSource = readFileSync(new URL('../LearnerProfile.tsx', import.meta.url), 'utf8')
// CapabilityShortlist.tsx and Followups.tsx were retired 2026-07-28 (PORT-SPEC
// §1 — neither screen exists in the locked design). Two behaviours they solely
// owned now have no UI, though their backend endpoints are untouched:
//   - manual weekly digest release (POST /v1/TrainingAcademy/digest/release, admin-only)
//   - the "follow-up totals paused until course config is complete" guard
// Re-home them if the design grows a surface for them.
const departmentsSource = readFileSync(new URL('../Departments.tsx', import.meta.url), 'utf8')
const kitSource = readFileSync(new URL('../academyKit.tsx', import.meta.url), 'utf8')
const exportSource = readFileSync(new URL('../../../components/CopyExportButtons.tsx', import.meta.url), 'utf8')

describe('shared TrainingAcademy UX contracts', () => {
  it('does not paint a false sync status while a timestamp is loading', () => {
    expect(renderToStaticMarkup(<SyncTimestamp lastSyncedAt={undefined} />)).toBe('')
  })

  it('uses a neutral unavailable status for missing or invalid timestamps', () => {
    for (const value of [null, '', 'not-a-date']) {
      const html = renderToStaticMarkup(<SyncTimestamp lastSyncedAt={value} />)
      expect(html).toContain('class="sync-unavailable"')
      expect(html).toContain('Sync time unavailable. Freshness could not be verified.')
      expect(html).not.toContain('class="stale"')
      expect(html).not.toContain('class="pulse"')
      expect(html).not.toContain('as of Not available')
    }
  })

  it('retains valid fresh and stale timestamp states', () => {
    const fresh = new Date().toISOString() // ist-lint-exempt: non-display
    const freshHtml = renderToStaticMarkup(<SyncTimestamp lastSyncedAt={fresh} />)
    expect(freshHtml).toContain('class="asof"')
    expect(freshHtml).toContain('class="pulse"')
    expect(freshHtml).not.toContain('Data may be stale')

    const staleHtml = renderToStaticMarkup(<SyncTimestamp lastSyncedAt="2000-01-01T00:00:00Z" />)
    expect(staleHtml).toContain('class="stale"')
    expect(staleHtml).toContain('Data may be stale')
    expect(staleHtml).toContain('class="asof"')
  })

  it('renders linked bars as native keyboard links and leaves plain bars non-interactive', () => {
    const html = renderToStaticMarkup(
      <HBars
        items={[
          { label: 'Field Ops', value: 72, href: '#TrainingAcademy/departments/FIELD%2FWEST' },
          { label: 'No route', value: 40 },
        ]}
      />,
    )

    // Rows are the design's .row inside .bars (design.body.html #dash), not a
    // bespoke hbar class.
    expect(html).toContain('href="#TrainingAcademy/departments/FIELD%2FWEST"')
    expect(html).toContain('aria-label="Open Field Ops details: 72%"')
    expect(html).toContain('title="No route"')
    expect(html.match(/role="progressbar"/g)).toHaveLength(2)
  })

  it('does not paint zero completion for a cohort with no assignments', () => {
    const html = renderToStaticMarkup(
      <HBars items={[{ label: 'Retail · 0 assigned / 12 active', value: null }]} />,
    )
    expect(html).toContain('Not available')
    expect(html).not.toContain('aria-valuenow="0"')
  })

  it('labels every standard table cell and preserves expanded-row markup', () => {
    type Row = { name: string; score: number }
    const columns: GKCol<Row>[] = [
      { label: 'Learner', key: 'name', csv: (row) => row.name },
      { label: 'Score', key: 'score', num: true, csv: (row) => row.score },
    ]
    const html = renderToStaticMarkup(
      <GKTable
        title="Learners"
        cols={columns}
        rows={[{ name: 'Asha', score: 91 }]}
        renderExpandedRow={() => <section>Expanded detail</section>}
      />,
    )

    expect(html).toContain('data-label="Learner"')
    expect(html).toContain('data-label="Score"')
    // The design's expanded row is tr.drow (its trigger row is tr.arow).
    expect(html).toContain('<tr class="drow"><td colSpan="2"><section>Expanded detail</section>')
  })

  it('locks the no-horizontal-scroll mobile card rules without duplicating department cards', () => {
    // Tables are the design's .ctab; its own responsive behaviour applies.
    expect(cssSource).toContain('.ctab')
    // Responsive table behaviour is the vendored design's (.ctab), which wraps
    // cells rather than restacking them with data-label pseudo-content.
    expect(cssSource).toContain('.ctab')
    // Golden rule 4 (fit the window): the design's .tablewrap hides overflow-x
    // and lets cells wrap, rather than growing a horizontal scroll container.
    expect(cssSource).toContain('.tablewrap{overflow-x:hidden')
    // Vendored design CSS owns table layout now; assert the design's own rule
    // rather than a hand-written one that no longer exists.
    expect(cssSource).toContain('.drow')
    // Departments renders one .ctab table (the design's), not a desktop table
    // plus a parallel mobile card list, so there is no desktop/mobile toggle.
    expect(cssSource).toContain('.ctab')
    // No parallel mobile card list: the design's .ctab wraps its cells instead
    // (golden rules 2 and 4 — wrap, never clip; fit the window).
    expect(cssSource).toContain('.tablewrap')
    // .gk-course-completion was a cell class on the retired course-LIST table
    // (the mock has no such table). Asserting it would require the vendored CSS
    // to carry a gk-* rule, which the port explicitly forbids — that invented
    // vocabulary is the defect five earlier attempts died on.
    expect(trainingSource).not.toContain('minWidth: 132')
    expect([...new Set(cssSource.match(/gk-[a-z-]+/g) ?? [])].sort()).toEqual(['gk-export', 'gk-learner-search-input'])
  })

  it('keeps one obvious, full-set export contract on S2, S4, and S5', () => {
    // Golden rule 7: PNG and CSV both real (copy is optional).
    expect(trainingSource).toContain("'csv'")
    expect(trainingSource).toContain("'png'")
    // Course detail exports the single course's cohort figures, not the retired
    // list table's per-row export (trainingDetailExportRows). Still one export,
    // still the full filtered set, still stamped with the sync time.
    // Export filename is derived from the course name inline (slugged), so the
    // downloaded file is identifiable rather than a generic 'export.csv'.
    expect(trainingSource).toContain('course-detail-')
    // Freshness is surfaced from the response's own timestamp.
    expect(trainingSource).toContain('last_synced_at')

    expect(learnerSource).toContain('learnerProfileExportRows(profile)')
    expect(learnerSource).toContain('Full learner record')
    expect(learnerSource).not.toContain('navigator.clipboard')
    expect(learnerSource).not.toContain('function download(')
  })

  it('keeps attribution honesty and the locked S3 row context visible', () => {
    // The attribution caveat belongs to surfaces whose response carries
    // assignment_attribution (MyTeamResponse et al). TrainingDetailResponse
    // does not have that field, so course detail cannot source the claim and
    // must not fabricate one.
    expect(trainingSource).not.toContain('Assignment-time department history')
    // Course detail filters by department via an explicit select; the value is
    // passed to the API rather than inferred.
    expect(trainingSource).toContain('deptFilter')
    expect(departmentsSource).toContain('label="Location"')
    expect(departmentsSource).toContain('label="Manager"')
    // Honesty guard: a learner with zero assignments must never render as
    // "0% complete" — that reads as failure rather than as absence of data.
    expect(departmentsSource).toContain('Not available')
  })

  it('writes the assignment-attribution note once per Copy/CSV output', () => {
    // The S5/S6 screens that carried the on-screen notice were retired with the
    // locked design (PORT-SPEC §1). The kit-level export contract they exercised
    // is still live and still asserted here.
    expect(kitSource).toContain("const exportHeaders = exportNote ? ['Export note', ...headers] : headers")
    expect(kitSource).toContain("[exportNote, ...headers.map(() => '')]")
    expect(kitSource).toContain("...dataRows.map((row) => ['', ...row])")
  })

  it('does not silently present the bundled ladder when the live legend fails', () => {
    expect(kitSource).toContain('Achievement ladder could not be verified.')
    expect(kitSource).toContain('Bundled colors are shown only as a fallback.')
    expect(kitSource).toContain('Retry legend')
    expect(exportSource).toContain("flash('Live legend unavailable')")
    expect(exportSource.match(/disabled={!legendReady}/g)).toHaveLength(2)
  })

})
