/**
 * V2-SCORECARD duty table — ONE table component for all three grains (R34).
 * Implemented FROM specs/217-specialist-360-v2/design/V2-SCORECARD.html (states 1-4).
 * design-gate: ignore
 *
 * Columns are the fixed R19 order (DUTY_LEG_ORDER on the server); the caller
 * never rearranges them. Cell colour is a state, never a rank shade.
 */
import { useState } from 'react'
import type { Duty, Grain, LegCell, TableRow } from '../../api/scorecard'
import { NEEDS_LIVE_WIRE } from '../raw/rawHelpers'
import { definitionHref, drillHref, type DrillContext } from './scorecardHelpers'
import { TrainerRequestSheet } from './TrainerRequestSheet'

// [metric_id, label, definition tooltip, drills] — labels + tooltips verbatim
// from the design artboard. NPS response rate renders inside the NPS column.
const LEG_COLUMNS: { id: string; label: string; definition: string; width: number; danger?: boolean; muted?: boolean; wire?: boolean; drills: Array<'n' | 'd'> }[] = [
  { id: 'vpp-per-1000', label: 'VPP/1k', width: 84, definition: 'Vein puncture pain reports per 1000 completed orders in the window. Test entities excluded at the fact table.', drills: ['n', 'd'] },
  { id: 'mpp-per-1000', label: 'MPP/1k', width: 84, definition: 'Multiple prick reports per 1000 completed orders in the window.', drills: ['n', 'd'] },
  { id: 'hematoma-per-1000', label: 'Hematoma/1k', width: 104, definition: 'Hematoma reports per 1000 completed orders in the window.', drills: ['n', 'd'] },
  { id: 'specialist-nps', label: 'FieldSpecialist NPS', width: 120, definition: 'FieldSpecialist-level NPS in the window, shown with its response rate. A rate below the floor is suppressed, never zero.', drills: ['n', 'd'] },
  { id: 'grooming-fatal', label: 'Fatal', width: 84, danger: true, definition: 'Grooming violation, Fatal class. Any Fatal violation is a needs-action state on its own.', drills: ['n'] },
  { id: 'grooming-non-fatal', label: 'Non-F', width: 84, definition: 'Grooming violation, Non-Fatal class.', drills: ['n'] },
  { id: 'grooming-attitude', label: 'Attitude', width: 84, definition: 'Grooming violation, Attitude class.', drills: ['n'] },
  { id: 'grooming-integrity', label: 'Integrity', width: 84, definition: 'Grooming violation, Integrity class.', drills: ['n'] },
  { id: 'specialist-reschedules-per-1000', label: 'FieldSpecialist resch/1k', width: 148, wire: true, definition: `FieldSpecialist-initiated reschedules per 1000 completed orders. Reason breakdown on hover. ${NEEDS_LIVE_WIRE}: missing values are unknown, not zero.`, drills: [] },
  { id: 'dv-reschedules-per-1000', label: 'DV resch/1k', width: 148, wire: true, definition: `Doorstep-visit reschedules per 1000, with a persistence badge when the same FieldSpecialist repeats across windows. ${NEEDS_LIVE_WIRE}: missing values are unknown, not zero.`, drills: [] },
  { id: 'ontime-pct', label: 'On-time %', width: 96, definition: 'Share of visits arrived within the 15-minute grace window.', drills: ['n', 'd'] },
  { id: 'learning-completion', label: 'Compl. %', width: 96, muted: true, definition: 'Training compliance, completion share against the 95% benchmark. Certified (MPLE) and certified (offline) are separate columns on Fleet and certification and are never blended.', drills: [] },
  { id: 'learning-never-started', label: 'Never st. %', width: 96, muted: true, definition: 'Share of assigned courses never started.', drills: [] },
  { id: 'learning-overdue', label: 'Overdue %', width: 92, muted: true, definition: 'Share of assigned courses past due date.', drills: [] },
]

function cellText(cell: LegCell | undefined): string {
  if (!cell) return '—'
  switch (cell.state) {
    case 'low_n':
      return 'n too low'
    case 'no_draws':
      return 'no draws'
    case 'blocked':
      return '—'
    case 'needs_live_wire':
      return NEEDS_LIVE_WIRE
    case 'not_attributable':
      return 'not attributable'
    default:
      return cell.value === null || cell.value === undefined ? '—' : String(cell.value)
  }
}

function UnitCell({ row }: { row: TableRow }) {
  const meta = row.meta ?? {}
  const footnote = meta.footnote as string | undefined
  const empId = meta.emp_id as string | undefined
  const hub = meta.hub as string | undefined
  const hmoName = meta.hmo_name as string | undefined
  const persistent = meta.persistent as string | undefined
  if (row.row_kind === 'specialist') {
    return (
      <td className="sc-td-unit">
        {empId && <span className="sc-unit-id">{empId}</span>}
        <span className="sc-unit-label">{row.label}</span>
        {hub && <span className="sc-unit-note"> · {hub}</span>}
        {persistent && <span className="sc-badge-persist"> {persistent}</span>}
      </td>
    )
  }
  return (
    <td className="sc-td-unit">
      <span className="sc-unit-label" title={row.row_kind === 'lm_group' ? "Level mapped by the reporting hierarchy. 'Area Sales Manager' in Darwinbox is a different chain and is not this level. Scheduler carries no manager above HMO." : row.row_kind === 'occ_group' ? 'ServiceHub FieldSpecialist have no HMO by design: they report to the Logistic Manager directly. This group is a design fact, not missing data.' : undefined}>
        {row.label}
      </span>
      {hmoName && <span className="sc-unit-note"> · HMO {hmoName}</span>}
      {footnote && <span className="sc-unit-note"> · {footnote}</span>}
    </td>
  )
}

function SpecialistActions({
  row,
  short,
  scopeLabel,
  requestedBy,
}: {
  row: TableRow
  short?: boolean
  scopeLabel: string
  requestedBy: string | null
}) {
  const [sheetOpen, setSheetOpen] = useState(false)
  if (!row.actions.length || !row.unit_id) return null
  return (
    <span className="sc-actions">
      {row.actions.includes('log_intervention') && (
        <button
          type="button"
          onClick={() => {
            // R65: hand-off to V2-LOG with the person pre-ticked — no in-place sheet.
            window.location.hash = `#log?specialist=${row.unit_id}`
          }}
        >
          {short ? 'Log' : 'Log intervention'}
        </button>
      )}
      {row.actions.includes('request_trainer_visit') && (
        <button type="button" onClick={() => setSheetOpen(true)}>
          {short ? 'Request visit' : 'Request trainer visit'}
        </button>
      )}
      {sheetOpen && (
        <TrainerRequestSheet
          specialistId={row.unit_id}
          specialistLabel={row.label}
          scopeLabel={scopeLabel}
          requestedBy={requestedBy}
          onClose={() => setSheetOpen(false)}
        />
      )}
    </span>
  )
}

function DataRow({
  row,
  child,
  drill,
  scopeLabel,
  requestedBy,
  expanded,
  onExpand,
}: {
  row: TableRow
  child?: boolean
  drill: DrillContext
  scopeLabel: string
  requestedBy: string | null
  expanded: string | null
  onExpand: (unitId: string | null) => void
}) {
  const meta = row.meta ?? {}
  const idle = meta.drew === false
  const standing = (meta.standing as string | undefined) ?? null
  const openLabel = row.row_kind === 'hub' ? 'Open team' : row.row_kind === 'occ_group' ? 'Open group' : row.row_kind === 'city' ? 'Open city' : null
  const isOpen = row.expandable && expanded === row.unit_id
  if (row.row_kind === 'no_hmo_empty') {
    // Plain data-quality row with its owner — never an error banner (R40).
    return (
      <tr className="sc-row--no_hmo_empty">
        <td colSpan={LEG_COLUMNS.length + 3}>
          {row.label}
          {meta.hmo_ids_unresolved != null && meta.hmo_ids_total != null && (
            <span className="sc-unit-note">
              {' '}
              <span className="sc-mono">{String(meta.hmo_ids_unresolved)}</span> of{' '}
              <span className="sc-mono">{String(meta.hmo_ids_total)}</span> HMO ids do not resolve to a person in the register. This
              is a data-quality gap in the hub register, not an error on this screen.
            </span>
          )}
        </td>
      </tr>
    )
  }
  return (
    <>
      <tr className={`sc-row--${row.row_kind}${child ? ' sc-row--child' : ''}${idle ? ' sc-row--idle' : ''}`}>
        <UnitCell row={row} />
        {LEG_COLUMNS.map(col => {
          const cell = row.legs[col.id]
          const state = cell?.state ?? 'zero'
          const isNps = col.id === 'specialist-nps'
          return (
            <td key={col.id} className={`sc-td-cell sc-cell--${state}${col.id === 'vpp-per-1000' || col.id === 'grooming-fatal' || col.id === 'ontime-pct' ? ' sc-group-sep' : ''}`}>
              {cellText(cell)}
              {col.id.startsWith('learning-') && cell?.stream && <span className="sc-resp">{cell.stream}</span>}
              {isNps && <span className="sc-resp">resp {row.legs['nps-response-rate']?.value ?? '—'}%</span>}
            </td>
          )
        })}
        <td className={`sc-td-standing sc-group-sep${standing === 'no intervention logged' ? ' sc-cell--needs_action' : ''}`}>
          {row.rank_in_city ?? standing ?? '—'}
        </td>
        <td className="sc-td-act sc-group-sep">
          {row.row_kind === 'specialist' ? (
            <SpecialistActions row={row} short={child} scopeLabel={scopeLabel} requestedBy={requestedBy} />
          ) : row.expandable && openLabel ? (
            <span className="sc-actions">
              <button type="button" aria-expanded={isOpen} onClick={() => onExpand(isOpen ? null : row.unit_id)}>
                {isOpen ? 'Close' : openLabel}
              </button>
            </span>
          ) : null}
        </td>
      </tr>
      {isOpen && row.children && (
        <>
          <tr className="sc-row--expand-note">
            <td colSpan={LEG_COLUMNS.length + 3}>
              {row.row_kind === 'hub'
                ? "Expanded: this hub's HMO-scope table, one level down — You · Your team · city average · Gap, then its FieldSpecialist rows with both write buttons."
                : row.row_kind === 'city'
                  ? "Expanded: the city's Logistic Manager row, then its HMO rows and the ServiceHub group — the city-scope table one level down."
                  : 'Expanded: the ServiceHub FieldSpecialist who report to the Logistic Manager directly.'}
            </td>
          </tr>
          {row.children.map((c, i) => (
            <DataRow
              key={`${c.row_kind}-${c.unit_id ?? i}`}
              row={c}
              child
              drill={drill}
              scopeLabel={scopeLabel}
              requestedBy={requestedBy}
              expanded={expanded}
              onExpand={onExpand}
            />
          ))}
        </>
      )}
    </>
  )
}

export function DutyTable({
  rows,
  grain,
  learningHeaderTag,
  drill,
  scopeLabel,
  requestedBy,
  expanded,
  onExpand,
}: {
  rows: TableRow[]
  grain: Grain
  learningHeaderTag: string | null
  dvTag: string
  rankBy: Duty | null
  scopeLabel: string
  requestedBy: string | null
  drill: DrillContext
  expanded: string | null
  onExpand: (unitId: string | null) => void
}) {
  const unitCaption =
    grain === 'hmo' ? 'Row · rate carries its n' : grain === 'city' ? "This unit · city peers' average · gap" : "This unit · peers' average · gap"
  const standingLabel = grain === 'national' ? 'Teams flagged' : 'Rank in city'
  const standingTitle =
    grain === 'national'
      ? 'Count of HMO teams in this city flagged against their own city average. A count, never a rank colour.'
      : 'Position of this hub among the city hubs on the duty selected above. Position is a standing, not a colour.'
  return (
    <div className="sc-table-scroll">
      <table className="sc-table">
        <thead>
          <tr style={{ height: 0 }}>
            <th style={{ width: grain === 'hmo' ? 246 : 290, height: 0, padding: 0, border: 0 }} />
            {LEG_COLUMNS.map(col => (
              <th key={col.id} style={{ width: col.width, height: 0, padding: 0, border: 0 }} />
            ))}
            <th style={{ width: 150, height: 0, padding: 0, border: 0 }} />
            <th style={{ width: 190, height: 0, padding: 0, border: 0 }} />
          </tr>
          <tr className="sc-duty-groups">
            <th className="sc-th-overline sc-th-overline--muted">Unit</th>
            <th className="sc-th-overline sc-group-sep" colSpan={4}>
              Performance
            </th>
            <th className="sc-th-overline sc-group-sep" colSpan={7}>
              Discipline
            </th>
            <th className="sc-th-overline sc-group-sep" colSpan={3}>
              Learning {learningHeaderTag && <span className="sc-chip sc-chip--danger">{learningHeaderTag}</span>}
            </th>
            <th className="sc-th-overline sc-th-overline--muted sc-group-sep">Standing</th>
            <th className="sc-th-overline sc-th-overline--muted sc-group-sep">Act</th>
          </tr>
          <tr className="sc-leg-heads">
            <th className="sc-th-caption">{unitCaption}</th>
            {LEG_COLUMNS.map(col => (
              <th key={col.id} className={`sc-th-leg${col.id === 'vpp-per-1000' || col.id === 'grooming-fatal' || col.id === 'ontime-pct' ? ' sc-group-sep' : ''}`}>
                <span className={`sc-th-label${col.danger ? ' sc-th-label--danger' : ''}${col.muted ? ' sc-th-label--muted' : ''}`} title={col.definition}>
                  <a href={definitionHref(col.id)}>{col.label}</a>
                </span>
                {col.wire ? (
                  <span className="sc-wire-tag">{NEEDS_LIVE_WIRE}</span>
                ) : (
                  <span className="sc-th-drills">
                    {/* → N rows on numerator and denominator separately (R3/R20, INV-1) */}
                    {col.drills.includes('n') && <a href={drillHref(col.id, 'numerator', drill)}>→ n</a>}
                    {col.drills.includes('d') && <a href={drillHref(col.id, 'denominator', drill)}>→ d</a>}
                  </span>
                )}
              </th>
            ))}
            <th className="sc-th-leg sc-th-leg--left sc-group-sep">
              <span className="sc-th-label" title={standingTitle}>
                {standingLabel}
              </span>
            </th>
            <th className="sc-th-caption sc-group-sep">Write surface</th>
          </tr>
        </thead>
        <tbody>
          {rows.map((row, i) => (
            <DataRow
              key={`${row.row_kind}-${row.unit_id ?? i}`}
              row={row}
              drill={drill}
              scopeLabel={scopeLabel}
              requestedBy={requestedBy}
              expanded={expanded}
              onExpand={onExpand}
            />
          ))}
        </tbody>
      </table>
    </div>
  )
}

export function StateLegend() {
  return (
    <div className="sc-legend">
      <span>
        <span className="sc-swatch sc-swatch--red" /> needs action
      </span>
      <span>
        <span className="sc-swatch sc-swatch--amber" /> watch
      </span>
      <span>
        <span className="sc-swatch sc-swatch--green" /> at or better than the comparator
      </span>
      <span>
        <span className="sc-swatch sc-swatch--zero" /> zero events
      </span>
      <span>
        <span className="sc-swatch sc-swatch--hatch" /> n too low
      </span>
      <span>
        <span className="sc-swatch sc-swatch--wire" /> {NEEDS_LIVE_WIRE}
      </span>
      <span className="sc-muted">Unavailable values are unknown, not zero. Colour states a state, never a rank.</span>
    </div>
  )
}
