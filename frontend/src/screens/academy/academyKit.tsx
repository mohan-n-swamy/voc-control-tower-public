// academyKit — React port of the vendored design's app.js component library,
// preserving EXACT classNames + DOM structure so academy-design.css (copied
// verbatim from the design) styles them identically to the claude.ai/design mocks
// (project 93e1b612). Do NOT re-layout or rename classes — the CSS is the contract.
//
// Ported components (1:1 with design/app.js): AcademyShell (GKShell),
// GKBanner, GKBadge, GKAvatar, GKVal, meter, stackBar, GKTable, donut, hbars,
// stackRows, lineChart, histo, toast. Fake GK.* data is replaced by real props.

import { AcademyShell as DesignShell, type AcademyView as DesignView } from './AcademyShell'
import { Fragment, createContext, useContext, useEffect, useState, type ReactNode } from 'react'
import { CopyExportButtons } from '../../components/CopyExportButtons'
import { assignmentAttributionCoverageNote } from '../../lib/assignment-attribution'
import {
  getLegend,
  localLegendFallback,
  meUrl,
  type AssignmentAttributionCoverage,
  type LegendResponse,
  type LadderLevelDefinition,
  type MeResponse,
} from '../../lib/academy-api'
import { useApi } from '../../api/client'
import { COMPLETION_BANDS, completionBand, completionColor } from '../../lib/completionColors'
import { LADDER_TINT, LADDER_ORDER_ASC, type LadderLevel } from '../../lib/ladder-levels'

// Legacy nav-segment names -> the design's own view ids. The mock addresses its
// sections as dash/dept/learner/course/report/team/config; this app's hash
// family grew different words for the same screens. One map, so the two
// vocabularies cannot drift apart in seven separate call sites.
const SEGMENT_TO_VIEW: Record<string, DesignView> = {
  dashboard: 'dash',
  dash: 'dash',
  departments: 'dept',
  dept: 'dept',
  learner: 'learner',
  course: 'course',
  trainings: 'course',
  report: 'report',
  team: 'team',
  me: 'team',
  people: 'people',
  config: 'config',
}

const VIEW_TO_HASH: Record<DesignView, string> = {
  dash: '#TrainingAcademy',
  dept: '#TrainingAcademy/departments',
  learner: '#TrainingAcademy/learner',
  course: '#TrainingAcademy/course',
  report: '#TrainingAcademy/report',
  team: '#TrainingAcademy/team',
  people: '#TrainingAcademy/people',
  config: '#TrainingAcademy/config',
}

const AcademySyncContext = createContext<string | null>(null)
type AcademyLegendContextValue = {
  legend: LegendResponse
  error: boolean
  retry: () => void
}

const FALLBACK_LEGEND = localLegendFallback()
const AcademyLegendContext = createContext<AcademyLegendContextValue>({
  legend: FALLBACK_LEGEND,
  error: false,
  retry: () => undefined,
})

function stackLadder(levels: LadderLevelDefinition[]) {
  return [...levels]
    .sort((a, b) => b.sort_order - a.sort_order)
    .map((level) => ({
      level: level.level as LadderLevel,
      name: level.label,
      color: level.color,
      tint: LADDER_TINT[level.level] ?? '#F1F2F3',
      desc: level.description,
    }))
}

// Offline first-paint fallback. Runtime components use GET /legend through context.
export const LADDER = stackLadder(localLegendFallback().levels)

function useStackLadder() {
  return stackLadder(useContext(AcademyLegendContext).legend.levels)
}

/**
 * Own the runtime ladder contract above every lazy-loaded TrainingAcademy screen.
 * Bundled values are first-paint/error fallback only; badges, charts and score
 * thresholds all consume this same context after GET /legend resolves.
 */
export function AcademyLegendProvider({ children }: { children: ReactNode }) {
  const [legend, setLegend] = useState<LegendResponse>(FALLBACK_LEGEND)
  const [error, setError] = useState(false)
  const [attempt, setAttempt] = useState(0)

  useEffect(() => {
    let mounted = true
    getLegend()
      .then((nextLegend) => {
        if (!mounted) return
        setLegend(nextLegend)
        setError(false)
      })
      .catch(() => {
        if (mounted) setError(true)
      })
    return () => { mounted = false }
  }, [attempt])

  return (
    <AcademyLegendContext.Provider
      value={{ legend, error, retry: () => setAttempt((value) => value + 1) }}
    >
      {children}
    </AcademyLegendContext.Provider>
  )
}

// eslint-disable-next-line react-refresh/only-export-components -- shared runtime legend hook
export function useLadderColorMap(): Record<string, string> {
  const { levels } = useContext(AcademyLegendContext).legend
  const colors = Object.fromEntries(levels.map((level) => [level.level, level.color]))
  colors.not_started = colors.not_started ?? '#98A0A6'
  return colors
}

// eslint-disable-next-line react-refresh/only-export-components -- shared runtime threshold hook
export function useLadderThresholds(): LegendResponse['thresholds'] {
  return useContext(AcademyLegendContext).legend.thresholds
}

export function AssignmentAttributionNotice({
  coverage,
}: {
  coverage: AssignmentAttributionCoverage
}) {
  return (
    // .cfgnote is the design's inline advisory note (used on the config view
    // for exactly this purpose: a small caveat under a data surface).
    <div className="cfgnote" role="status">
      {assignmentAttributionCoverageNote(coverage)}
    </div>
  )
}

// ─── toast (design toast()) ───
let _toastSetter: ((m: string | null) => void) | null = null
// eslint-disable-next-line react-refresh/only-export-components -- design helper shared by kit components
export function toast(msg: string) {
  _toastSetter?.(msg)
}
function Toast() {
  const [msg, setMsg] = useState<string | null>(null)
  useEffect(() => {
    _toastSetter = setMsg
    return () => { _toastSetter = null }
  }, [])
  useEffect(() => {
    if (msg == null) return
    const t = setTimeout(() => setMsg(null), 1600)
    return () => clearTimeout(t)
  }, [msg])
  return <div className={'toast' + (msg ? ' show' : '')} id="gk-toast">{msg}</div>
}

// ─── AcademyShell (design GKShell) — left rail + main, exact markup ───
// NAV = design NAV array. VoC section links back out (‹ VoC / real VoC hashes).
// Nav inventory lives in AcademyRail (NAV) — see the note on that export. The
// mobile select below renders the same list so the two surfaces cannot drift.

/**
 * Two-letter avatar for the rail's `.mine` block, matching the design's `.mav`
 * (which renders initials, e.g. "MN"). Falls back to one letter for a
 * single-word name and to '?' for an empty one, so the circle is never blank.
 */
function initialsOf(name: string): string {
  const parts = name.trim().split(/\s+/).filter(Boolean)
  if (parts.length === 0) return '?'
  if (parts.length === 1) return parts[0].slice(0, 1).toUpperCase()
  return (parts[0][0] + parts[parts.length - 1][0]).toUpperCase()
}

/**
 * AcademyShell — thin adapter onto the design's real shell.
 *
 * The body of this component used to be an INVENTED chrome: .gk-root wrapper,
 * .gk-mobile-nav bar, a .crumb breadcrumb, a .pagehead block and an always-on
 * learner search. None of those exist in the locked mock, and because every
 * screen rendered inside them, no amount of fixing the inner markup could ever
 * reach pixel-exact — the container itself was wrong. Five attempts died here.
 *
 * The real shell now lives in AcademyShell.tsx, ported element-for-element from
 * specs/075-TrainingAcademy-lms-v3/design/design.body.html. This wrapper exists only so
 * the screens that still pass the old props keep compiling while they are
 * migrated one at a time; it forwards to the real shell and drops the props the
 * design has no place for.
 *
 * Each screen supplies its own <section id="…"> as children, exactly as the
 * mock does. Page titles live in that section's own .head block — not here.
 */
export function AcademyShell({
  active,
  view,
  lastSyncedAt,
  children,
}: {
  /** Legacy prop: nav segment name ('report', 'departments', …). */
  active?: string
  /** Design view id ('dash' | 'dept' | …). Preferred over `active`. */
  view?: DesignView
  title?: string
  sub?: string
  lastSyncedAt?: string | null
  showCompletionLegend?: boolean
  selectedEmployeeCode?: string | null
  children: ReactNode
}) {
  const resolved: DesignView = view ?? SEGMENT_TO_VIEW[active ?? ''] ?? 'dash'
  const { error: legendError, retry: retryLegend } = useContext(AcademyLegendContext)

  /*
    The design's rail carries a `.mine` block — "My learning" and "My team" —
    and DesignShell renders it only when it is given a `me`. NO screen ever
    passed one, so that block was dead on every page and there was no route to
    My team anywhere in the product (reported 2026-07-29).

    Fetching it HERE rather than in each screen is deliberate: the rail is shell
    furniture, identical on all seven views, so one request in the shared adapter
    beats seven call sites that can drift. On failure `me` stays null and the
    block simply does not render — the design has no signed-out state for it, and
    a "My learning" link for an unidentified user would be a dead end.
  */
  const me = useApi<MeResponse>(meUrl())
  const profile = me.data?.profile_linked ? me.data.profile : null
  const mine = profile
    ? {
        name: profile.name,
        code: profile.employee_code,
        initials: initialsOf(profile.name),
      }
    : null

  return (
    <AcademySyncContext.Provider value={lastSyncedAt ?? null}>
      <DesignShell
        view={resolved}
        onNavigate={(next) => {
          window.location.hash = VIEW_TO_HASH[next]
        }}
        lastSynced={lastSyncedAt ?? null}
        me={mine}
        onOpenTour={() => window.dispatchEvent(new CustomEvent('TrainingAcademy:open-tour'))}
      >
        {/*
          GET /legend failed, so every ladder colour on screen is the bundled
          fallback rather than the server's. Saying so is not optional: the
          colours ARE the vocabulary on a compliance surface, and silently
          showing stale ones would present a guess as fact.
        */}
        {legendError && (
          <div className="cfgnote" role="alert">
            <b>Achievement ladder could not be verified.</b> Bundled colors are shown only as a fallback.{' '}
            <button type="button" className="btn sm" onClick={retryLegend}>
              Retry legend
            </button>
          </div>
        )}
        {children}
      </DesignShell>
      <Toast />
    </AcademySyncContext.Provider>
  )
}

export function FilterPanel({
  children,
  activeCount = 0,
  label = 'Filters',
}: {
  children: ReactNode
  activeCount?: number
  label?: string
}) {
  const [open, setOpen] = useState(false)
  return (
    // The design has no collapsible filter panel: filters sit inline in each
    // section's .head as .filters > .chip controls. This keeps the disclosure
    // behaviour for the screens that still rely on it, but dressed in the
    // design's own .exp / .expmenu vocabulary (its only open-close surface).
    <div className={`exp${open ? ' open' : ''}`}>
      <button
        type="button"
        className="chip"
        aria-expanded={open}
        onClick={() => setOpen((value) => !value)}
      >
        {label}
        {activeCount > 0 ? ` (${activeCount} active)` : ''}
      </button>
      <div className="expmenu">{children}</div>
    </div>
  )
}

/**
 * Definitions — golden rule 10. Every screen ends with a collapsed block
 * carrying its own formulas, notes and sources, so a reader with no context can
 * work out what each number means without asking.
 *
 * Shared rather than copied per screen: the content differs, the shape must not.
 * Formulas take dt/dd pairs (term then meaning); notes and sources are lists.
 * Any section left empty is omitted rather than rendered as an empty heading.
 */
export function Definitions({
  formulas = [],
  notes = [],
  sources = [],
}: {
  formulas?: { term: string; meaning: ReactNode }[]
  notes?: ReactNode[]
  sources?: ReactNode[]
}): JSX.Element {
  return (
    <details className="defs">
      <summary>Definitions, formulas, notes and sources</summary>
      <div className="defsbody">
        {formulas.length > 0 && (
          <div className="defcol">
            <h4>Formulas</h4>
            <dl>
              {formulas.map((f) => (
                <Fragment key={f.term}>
                  <dt>{f.term}</dt>
                  <dd>{f.meaning}</dd>
                </Fragment>
              ))}
            </dl>
          </div>
        )}
        {notes.length > 0 && (
          <div className="defcol">
            <h4>Notes</h4>
            <ul>{notes.map((n, i) => <li key={i}>{n}</li>)}</ul>
          </div>
        )}
        {sources.length > 0 && (
          <div className="defcol">
            <h4>Sources</h4>
            <ul>{sources.map((s, i) => <li key={i}>{s}</li>)}</ul>
          </div>
        )}
      </div>
    </details>
  )
}

export function CompletionLegend() {
  return (
    // .bkey is the design's chart key strip (used above every .bars block):
    //   <div class="bkey"><span><i class="bar" style="…"></i>Label</span>…</div>
    <div className="bkey" role="list" aria-label="Course completion and adoption health scale">
      {COMPLETION_BANDS.map((band) => (
        <span role="listitem" key={band.key}>
          <i className="bar" style={{ background: band.color }} />
          {band.label}
        </span>
      ))}
    </div>
  )
}

// ─── GKBadge (design GKBadge) — ladder level badge by index ───
export function GKBadge({ lvl }: { lvl: number }) {
  const ladder = useStackLadder()
  const l = ladder[lvl] ?? ladder[0]
  return (
    // .pill is the design's status badge (uppercase, 8.5px, rounded).
    <span className="pill" title={l.desc} style={{ background: l.tint, color: l.color }}>
      {l.name}
    </span>
  )
}

// ─── GKAvatar (design GKAvatar) — initials circle ───
export function GKAvatar({ name, color, lg }: { name: string; color?: string; lg?: boolean }) {
  const initials = name.split(' ').map((x) => x[0]).join('').slice(0, 2)
  // .av is the design's initials circle. Its large variant is contextual in the
  // mock (.tmH .av), so a caller wanting the big one nests it there rather than
  // adding a modifier class the CSS does not define.
  return (
    <div className="av" style={color ? { background: color } : undefined} data-lg={lg ? '' : undefined}>
      {initials}
    </div>
  )
}

export function GKLoading({ label = 'Loading' }: { label?: string }) {
  // The design has no skeleton component; .xempty is its placeholder surface
  // for "nothing to show here yet". Announcing politely keeps the loading state
  // audible to screen readers without inventing a visual the mock lacks.
  return (
    <div className="xempty" role="status" aria-live="polite">
      {label}
    </div>
  )
}

// ─── meter (design meter) ───
export function Meter({ pct, color }: { pct: number; color?: string }) {
  const value = Math.max(0, Math.min(100, pct))
  const band = completionBand(value)
  return (
    <div
      className="meter"
      role="progressbar"
      aria-label={`Completion ${value}% (${band.label})`}
      aria-valuemin={0}
      aria-valuemax={100}
      aria-valuenow={value}
    >
      <i style={{ width: `${value}%`, background: color || completionColor(value) }} />
    </div>
  )
}

// ─── stackBar (design stackBar) — inline ladder-mix bar from keyed counts ───
export function StackBar({ counts }: { counts: Record<LadderLevel, number> }) {
  const ladder = useStackLadder()
  // Render order comes from LADDER_ORDER_ASC; the component derives order from the canonical
  // constant, never from object key iteration order and never from an index.
  const renderOrder = LADDER_ORDER_ASC.map((level) => ladder.find((l) => l.level === level)).filter(
    (l): l is ReturnType<typeof stackLadder>[number] => l != null,
  )
  // Design ladder-mix cell (design.body.html #dept "Ladder mix" column):
  //   <div class="lseg"><i style="flex:N;background:…"></i>…</div>
  //   <div class="lcnt"><span><i style="background:…"></i><b>N</b></span>…</div>
  // .lseg is a 4px flex strip — golden rule 8 ("meters ~4px, never chunky") is
  // in the CSS, so segments size by flex-grow rather than a width percentage.
  return (
    <>
      <div className="lseg" role="img" aria-label={ladderCountsLabel(counts, renderOrder)}>
        {renderOrder.map((rung) => {
          const c = counts[rung.level] ?? 0
          return c ? (
            <i
              key={rung.level}
              title={`${rung.name}: ${c}`}
              style={{ flex: c, background: rung.color }}
            />
          ) : null
        })}
      </div>
      <LadderCounts counts={counts} renderOrder={renderOrder} />
    </>
  )
}

function ladderCountsLabel(
  counts: Record<LadderLevel, number>,
  renderOrder: ReturnType<typeof stackLadder>,
): string {
  return renderOrder.map((rung) => `${rung.name}: ${counts[rung.level] ?? 0}`).join(', ')
}

function LadderCounts({
  counts,
  renderOrder,
}: {
  counts: Record<LadderLevel, number>
  renderOrder: ReturnType<typeof stackLadder>
}) {
  return (
    <div className="lcnt" aria-label="Exact achievement ladder counts">
      {renderOrder.map((rung) => (
        <span key={rung.level}>
          <i style={{ background: rung.color }} aria-hidden="true" />
          {rung.name}: <b>{counts[rung.level] ?? 0}</b>
        </span>
      ))}
    </div>
  )
}

// ─── GKTable (design GKTable) — table w/ Copy + CSV bar, exact classNames ───
export type GKCol<R> = {
  label: string
  num?: boolean
  render?: (r: R) => ReactNode
  key?: keyof R
  csv?: (r: R) => string | number
}
export function GKTable<R>({
  title,
  cols,
  rows,
  note,
  exportNote,
  rowKey,
  renderExpandedRow,
}: {
  title: string
  cols: GKCol<R>[]
  rows: R[]
  note?: string
  exportNote?: string
  rowKey?: (row: R, index: number) => string | number
  renderExpandedRow?: (row: R, index: number) => ReactNode
}) {
  const asOf = useContext(AcademySyncContext)
  const rawCell = (c: GKCol<R>, r: R): string => {
    const v = c.csv ? c.csv(r) : c.key != null ? (r[c.key] as unknown) : ''
    return v == null ? '' : String(v)
  }
  const headers = cols.map((c) => c.label)
  const dataRows = rows.map((r) => cols.map((c) => rawCell(c, r)))
  const exportHeaders = exportNote ? ['Export note', ...headers] : headers
  const exportRows = exportNote
    ? [
        [exportNote, ...headers.map(() => '')],
        ...dataRows.map((row) => ['', ...row]),
      ]
    : dataRows
  return (
    // Design table shape (design.body.html #dept / #learner):
    //   .card.tablewrap > .sech(h2 + em) > table.ctab > thead/tbody,
    // an expanded row is tr.drow, and the empty state is .xempty.
    // .tablewrap sets overflow-x:hidden on purpose — golden rule 4 says the
    // view must fit, so a wide table wraps its cells rather than growing a
    // horizontal scrollbar. That is why there is no scroll container here.
    <div className="card tablewrap">
      <div className="sech">
        <h2>
          {title} ({rows.length})
        </h2>
        {note && <em>{note}</em>}
        <CopyExportButtons
          filename={(title || 'TrainingAcademy').replace(/\W+/g, '_').toLowerCase()}
          headers={exportHeaders}
          rows={exportRows}
          asOf={asOf}
          label={title}
        />
      </div>
      <table className="ctab">
        <thead>
          <tr>{cols.map((c, i) => <th key={i} className={c.num ? 'r' : undefined}>{c.label}</th>)}</tr>
        </thead>
        <tbody>
          {rows.length ? (
            rows.map((r, ri) => {
              const expanded = renderExpandedRow?.(r, ri)
              return (
                <Fragment key={rowKey?.(r, ri) ?? ri}>
                  <tr className={expanded != null ? 'arow' : undefined}>
                    {cols.map((c, ci) => {
                      const v = c.render ? c.render(r) : c.key != null ? (r[c.key] as ReactNode) : null
                      return <td key={ci} className={c.num ? 'num' : undefined} data-label={c.label}>{v == null ? 'Not available' : v}</td>
                    })}
                  </tr>
                  {expanded !== null && expanded !== undefined && (
                    <tr className="drow">
                      <td colSpan={cols.length}>{expanded}</td>
                    </tr>
                  )}
                </Fragment>
              )
            })
          ) : (
            <tr>
              <td colSpan={cols.length}>
                <div className="xempty">No rows match the current filters</div>
              </td>
            </tr>
          )}
        </tbody>
      </table>
    </div>
  )
}

/**
 * Donut — the design's own implementation, which is a CSS conic-gradient
 * circle, NOT an SVG ring. Structure from design.body.html:
 *
 *   <div class="donutwrap">
 *     <div class="donut" style="--conic"><i><b>73.4%</b><span>ADOPTED</span></i></div>
 *     <div class="dlegend"><span><i style="background:…"></i>Label</span><b>12.3%</b>…</div>
 *   </div>
 *
 * The vendored CSS hardcodes one gradient (the mock had a single fixed value)
 * and a dark-mode partner that swaps only the track colour. Passing the real
 * gradient inline is therefore required to render live data, and the track
 * colour has to follow the theme — hence the CSS variable rather than a
 * baked-in hex, so `html[data-theme="dark"]` still wins.
 */
export function Donut({
  segs,
  center,
  sub,
}: {
  segs: { label: string; pct: number; color: string }[]
  center: string
  sub: string
}) {
  // Build the conic-gradient stop list cumulatively: each segment runs from
  // where the previous one ended to its own cumulative total.
  let acc = 0
  const stops: string[] = []
  for (const s of segs) {
    const from = acc
    acc += Math.max(0, s.pct)
    stops.push(`${s.color} ${from}% ${Math.min(100, acc)}%`)
  }
  if (acc < 100) stops.push(`var(--donut-track, #E9ECED) ${acc}% 100%`)

  return (
    <div className="donutwrap">
      <div
        className="donut"
        style={{ background: `conic-gradient(${stops.join(',')})` }}
        role="img"
        aria-label={`${sub}: ${center}. ${segs
          .map((s) => `${s.label} ${s.pct.toFixed(1)} percent`)
          .join(', ')}`}
      >
        <i>
          <b>{center}</b>
          <span>{sub}</span>
        </i>
      </div>
      <div className="dlegend">
        {segs.map((s) => (
          <Fragment key={s.label}>
            <span>
              <i
                style={{
                  width: 9,
                  height: 9,
                  borderRadius: 3,
                  background: s.color,
                  flex: 'none',
                }}
              />
              {s.label}
            </span>
            <b>{s.pct.toFixed(1)}%</b>
          </Fragment>
        ))}
      </div>
    </div>
  )
}

// ─── hbars (design hbars) — labelled horizontal meters ───
export function HBars({
  items,
  fmt = (v: number) => v + '%',
  max = 100,
  color,
}: {
  items: { label: string; value: number | null; color?: string; href?: string }[]
  fmt?: (v: number) => string
  max?: number
  color?: string
}) {
  return (
    <div style={{ display: 'grid', gap: 8 }}>
      {items.map((it, i) => {
        const formattedValue = it.value === null ? 'Not available' : fmt(it.value)
        const content = (
          <>
            <span title={it.label} style={{ fontSize: 11, fontWeight: 600, color: 'var(--ink2)', whiteSpace: 'normal', overflowWrap: 'anywhere', wordBreak: 'break-word', lineHeight: 1.3 }}>{it.label}</span>
            <div
              className="meter"
              style={{ height: 12 }}
              role="progressbar"
              aria-label={`${it.label}: ${formattedValue}`}
              aria-valuemin={0}
              aria-valuemax={max}
              aria-valuenow={it.value ?? undefined}
            >
              <i style={{ width: it.value === null ? '0%' : `${(100 * it.value) / max}%`, background: it.value === null ? 'var(--line)' : it.color || color || completionColor(it.value) }} />
            </div>
            <b style={{ fontSize: 11, textAlign: 'right', fontVariantNumeric: 'tabular-nums' }}>{formattedValue}</b>
          </>
        )
        return it.href ? (
          <a
            key={i}
            className="row"
            href={it.href}
            aria-label={`Open ${it.label} details: ${formattedValue}`}
          >
            {content}
          </a>
        ) : (
          <div key={i} className="row">{content}</div>
        )
      })}
    </div>
  )
}

// ─── stackRows (design stackRows) — labelled ladder-mix stacks + total ───
export function StackRows({ items }: { items: { label: string; counts: Record<LadderLevel, number> }[] }) {
  const ladder = useStackLadder()
  const renderOrder = LADDER_ORDER_ASC.map((level) => ladder.find((l) => l.level === level)).filter(
    (l): l is ReturnType<typeof stackLadder>[number] => l != null,
  )
  return (
    <div style={{ display: 'grid', gap: 8 }}>
      {items.map((it, i) => {
        const total = Object.values(it.counts).reduce((a, b) => a + b, 0)
        const denominator = total || 1
        return (
          <div key={i} className="row">
            <span title={it.label} style={{ fontSize: 11, fontWeight: 600, color: 'var(--ink2)', whiteSpace: 'normal', overflowWrap: 'anywhere', wordBreak: 'break-word', lineHeight: 1.3 }}>{it.label}</span>
            <div className="lseg" role="img" aria-label={ladderCountsLabel(it.counts, renderOrder)}>
              {renderOrder.map((rung) => {
                const c = it.counts[rung.level] ?? 0
                return c ? <i key={rung.level} title={`${rung.name}: ${c} (${Math.round((100 * c) / denominator)}%)`} style={{ width: `${(100 * c) / denominator}%`, background: rung.color }} /> : null
              })}
            </div>
            <span style={{ fontSize: 10.5, color: 'var(--mut)', textAlign: 'right' }}>{total}</span>
            <LadderCounts counts={it.counts} renderOrder={renderOrder} />
          </div>
        )
      })}
    </div>
  )
}

// ─── lineChart (design lineChart) — SVG multi-series line ───
export function LineChart({
  labels,
  series,
  ymax = 100,
  height = 210,
  fmt = (v: number) => v + '%',
}: {
  labels: string[]
  series: { name: string; color: string; values: number[] }[]
  ymax?: number
  height?: number
  fmt?: (v: number) => string
}) {
  const W = 640
  const H = height
  const px = 44
  const py = 16
  const pb = 26
  const ticks = lineChartTicks(ymax)
  const axisMax = ticks[ticks.length - 1]
  const X = (i: number) => labels.length <= 1 ? W / 2 : px + (i * (W - px - 14)) / (labels.length - 1)
  const Y = (v: number) => py + (H - py - pb) * (1 - v / axisMax)
  return (
    <div>
      <svg viewBox={`0 0 ${W} ${H}`} style={{ width: '100%', height: 'auto' }} preserveAspectRatio="xMidYMid meet">
        {ticks.map((g) => (
          <g key={g}>
            <line x1={px} x2={W - 14} y1={Y(g)} y2={Y(g)} stroke="var(--line)" />
            <text x={px - 6} y={Y(g) + 3} textAnchor="end" fontFamily="Montserrat,sans-serif" fontSize="9.5" fontWeight="600" fill="var(--assigned)">{fmt(g)}</text>
          </g>
        ))}
        {labels.map((l, i) => (
          <text key={i} x={X(i)} y={H - 8} textAnchor="middle" fontFamily="Montserrat,sans-serif" fontSize="9.5" fontWeight="600" fill="var(--assigned)">{l}</text>
        ))}
        {series.map((s, si) => (
          <g key={si}>
            <polyline points={s.values.map((v, i) => `${X(i)},${Y(v)}`).join(' ')} fill="none" stroke={s.color} strokeWidth={2.5} strokeLinejoin="round" />
            {s.values.map((v, i) => (
              <circle key={i} cx={X(i)} cy={Y(v)} r={3} fill={s.color}>
                <title>{`${s.name}: ${labels[i]}, ${fmt(v)}`}</title>
              </circle>
            ))}
          </g>
        ))}
      </svg>
      <div style={{ display: 'flex', gap: 14, flexWrap: 'wrap', marginTop: 4 }}>
        {series.map((s, i) => (
          <span key={i} style={{ display: 'inline-flex', alignItems: 'center', gap: 5, fontSize: 10.5, fontWeight: 600, color: 'var(--ink2)' }}>
            <i style={{ width: 12, height: 3, borderRadius: 2, background: s.color }} />{s.name}
          </span>
        ))}
      </div>
    </div>
  )
}

// eslint-disable-next-line react-refresh/only-export-components -- pure chart-axis guard, covered by vitest
export function lineChartTicks(ymax: number): number[] {
  const max = Math.max(1, ymax)
  const roughStep = max / 4
  const magnitude = 10 ** Math.floor(Math.log10(roughStep))
  const normalized = roughStep / magnitude
  const niceFactor = normalized <= 1
    ? 1
    : normalized <= 2
      ? 2
      : normalized <= 2.5
        ? 2.5
        : normalized <= 5
          ? 5
          : 10
  const step = Math.max(1, niceFactor * magnitude)
  const axisMax = Math.ceil(max / step) * step
  const count = Math.round(axisMax / step)
  return Array.from({ length: count + 1 }, (_, index) => index * step)
}

// ─── histo (design histo) — days-to-certify histogram ───
export function Histo({
  values,
  bins = [0, 7, 14, 21, 28, 35, 42, 49, 56, 63],
  color = 'var(--action)',
}: {
  values: number[]
  bins?: number[]
  color?: string
}) {
  const counts = bins.slice(0, -1).map((b, i) => values.filter((v) => v >= b && v < bins[i + 1]).length)
  const max = Math.max(...counts, 1)
  return (
    <div style={{ display: 'flex', alignItems: 'flex-end', gap: 5, height: 120 }}>
      {counts.map((c, i) => (
        <div key={i} title={`${bins[i]}-${bins[i + 1] - 1} days: ${c} people`} style={{ flex: 1, display: 'flex', flexDirection: 'column', alignItems: 'center', gap: 3, height: '100%', justifyContent: 'flex-end' }}>
          <span style={{ fontSize: 9, color: 'var(--mut)', fontWeight: 700 }}>{c || ''}</span>
          <div style={{ width: '100%', borderRadius: '4px 4px 0 0', background: color, opacity: 0.85, height: `${Math.max(2, (90 * c) / max)}px` }} />
          <span style={{ fontSize: 8.5, color: 'var(--mut)' }}>{bins[i]}</span>
        </div>
      ))}
    </div>
  )
}

// pctl helper (design pctl)
// eslint-disable-next-line react-refresh/only-export-components -- design helper shared by screen components
export function pctl(sorted: number[], p: number): number {
  if (!sorted.length) return 0
  const i = (sorted.length - 1) * p
  const lo = Math.floor(i)
  return Math.round(sorted[lo] + (sorted[Math.ceil(i)] - sorted[lo]) * (i - lo))
}
