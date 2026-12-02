import { SummaryBullets } from '../../components/SummaryBullets'
import { summaryPoints } from '../../lib/summary'
import { NEEDS_LIVE_WIRE } from '../raw/rawHelpers'
// TabBottom.tsx — V2-VISIT tab 2 (pack C11b): design states 3 and 4.
// design-gate: ignore — port of specs/217-specialist-360-v2/design/V2-VISIT.html.
//
// Live over specialist_wbr.order_fact through /v1/visit/ranking — never the old
// hub_org ranked endpoint (RNK-1 window defect). Ranking key = the VPP 95% CI lower
// bound; "bottom 10% (fixed policy)" is a label, never a control (R9/R12).
// Period floor 1 Jan 2026 (R5). Mounted only while the tab is active (V-gate).
import { useEffect, useMemo, useState } from 'react'
import {
  fetchMembers, fetchRanking,
  type Grain, type Member, type MembersResponse, type RankMode, type RankedPlace, type RankingResponse,
} from '../../api/visit'
import { defHref, fmtDate, fmtNum, fmtPct, logInterventionHref, rawRowsHref } from './floor'
import type { CsvQuery, TabEnvelope } from './VisitApp'

interface Props {
  scope: string
  scopeKind: string
  onEnvelope: (e: TabEnvelope, q?: CsvQuery) => void
  onCsv: () => void
  onPng: () => void
}

export const PERIOD_FLOOR = '2026-01-01'

const isoDate = (d: Date) => d.toISOString().slice(0, 10) // ist-lint-exempt: non-display — serialize UTC calendar arithmetic as an API date key.
function defaultPeriod(grain: Grain, today = new Date()): { since: string; until: string } {
  const t = new Date(Date.UTC(today.getUTCFullYear(), today.getUTCMonth(), today.getUTCDate()))
  if (grain === 'iso_week') {
    const dow = (t.getUTCDay() + 6) % 7 // Monday = 0
    const monday = new Date(t); monday.setUTCDate(t.getUTCDate() - dow)
    return { since: isoDate(monday), until: isoDate(t) }
  }
  return { since: isoDate(new Date(Date.UTC(t.getUTCFullYear(), t.getUTCMonth(), 1))), until: isoDate(t) }
}

// Colour states a state, not the rank (design state 3 caption): from ci_lo only.
function tone(ciLo: number | null, medianCiLo: number | null, inBottom: boolean): string {
  if (ciLo === null) return 'vt-metric--suppressed'
  if (inBottom) return 'vt-metric--danger'
  if (medianCiLo !== null && ciLo <= medianCiLo) return 'vt-metric--success'
  return 'vt-metric--accent'
}

function Metric({ label, value, n, resp, ciLo, cls, def }: {
  label: string; value: number | null; n: number | null; resp: number | null; ciLo: number | null; cls: string; def: string
}): React.JSX.Element {
  const suppressed = value === null
  return (
    <span className={`vt-metric ${suppressed ? 'vt-metric--suppressed' : cls}`}>
      <span className="vt-metric-label"><a href={defHref(def)} className="vt-faint">{label}</a></span>
      <span className="vt-metric-value" title={suppressed ? 'The value is unavailable, not zero.' : undefined}>{suppressed ? NEEDS_LIVE_WIRE : fmtNum(value)}</span>
      <span className="vt-metric-sub">{suppressed ? `n ${n ?? '—'} orders` : `n ${n ?? '—'} · resp ${fmtPct(resp)} · CI≥ ${fmtNum(ciLo)}`}</span>
    </span>
  )
}

function MemberRow({ m, since, until, scope }: { m: Member; since: string; until: string; scope: string }): React.JSX.Element {
  const dv = m.dv_status === 'NEEDS_LIVE_WIRE'
  return (
    <div className="vt-member">
      <span className="vt-member-title">
        <span className="vt-member-name">{m.name}</span>
        <span className="vt-emp">{m.emp_id ?? '—'}</span>
        <span className="vt-draws">draws <span className="vt-mono">{m.draws}</span></span>
      </span>
      <span className="vt-mm">
        <span className="vt-mm-cell"><span className="vt-mm-label">VPP</span><span className="vt-mm-value">{fmtNum(m.vpp_per_1000)}</span></span>
        <span className="vt-mm-cell"><span className="vt-mm-label">MPP</span><span className="vt-mm-value">{fmtNum(m.mpp_per_1000)}</span></span>
        <span className="vt-mm-cell"><span className="vt-mm-label">Hema</span><span className="vt-mm-value" title={m.hematoma_per_1000 === null ? 'The value is unavailable, not zero.' : undefined}>{m.hematoma_per_1000 === null ? NEEDS_LIVE_WIRE : fmtNum(m.hematoma_per_1000)}</span></span>
        <span className={`vt-mm-cell ${dv ? 'vt-mm-cell--dashed' : ''}`} title={dv ? 'Missing source data means the value is unknown, not zero.' : undefined}><span className="vt-mm-label">DV VPP</span><span className="vt-mm-value">{dv ? NEEDS_LIVE_WIRE : fmtNum(m.dv_vpp_per_1000)}</span></span>
        <span className={`vt-mm-cell ${dv ? 'vt-mm-cell--dashed' : ''}`} title={dv ? 'Missing source data means the value is unknown, not zero.' : undefined}><span className="vt-mm-label">DV resch</span><span className="vt-mm-value">{dv ? NEEDS_LIVE_WIRE : fmtNum(m.dv_reschedules_per_1000)}</span></span>
      </span>
      <span className="vt-member-foot">
        <span className="vt-caption">last intervention <span className="vt-mono">{m.last_intervention_on ? `${fmtDate(m.last_intervention_on)} · ${m.last_intervention_course ?? '—'}` : 'none logged'}</span></span>
        <a className="vt-rows vt-rows--inline" href={rawRowsHref({ metric: 'vpp-per-1000', side: 'num', scope, since, until, specialist_id: m.specialist_id })}>→ <span className="vt-mono">{m.rows_num}</span>/<span className="vt-mono">{m.rows_den}</span> rows</a>
        <a className="vt-link" href={logInterventionHref(m.specialist_id)}>Log intervention</a>
      </span>
    </div>
  )
}

export function TabBottom({ scope, scopeKind, onEnvelope, onCsv, onPng }: Props): React.JSX.Element {
  const [grain, setGrain] = useState<Grain>('calendar_month')
  const [rankMode, setRankMode] = useState<RankMode>('bottom')
  const [period, setPeriod] = useState(() => defaultPeriod('calendar_month'))
  const [custom, setCustom] = useState(period)
  const [data, setData] = useState<RankingResponse | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [openId, setOpenId] = useState<number | null>(null)
  const [members, setMembers] = useState<MembersResponse | null>(null)
  const [membersError, setMembersError] = useState<string | null>(null)

  const customInvalid = grain === 'custom' && (custom.since < PERIOD_FLOOR || custom.until < custom.since)

  const pickGrain = (g: Grain) => {
    setGrain(g)
    if (g !== 'custom') setPeriod(defaultPeriod(g))
  }
  const confirmCustom = () => { if (!customInvalid) setPeriod({ ...custom }) }

  useEffect(() => {
    let alive = true
    setData(null)
    setError(null)
    setOpenId(null)
    fetchRanking({ scope, rank_mode: rankMode, grain, since: period.since, until: period.until })
      .then(d => {
        if (!alive) return
        setData(d)
        onEnvelope({ as_of: d.as_of, provisional: d.provisional }, { rank_mode: rankMode, grain, since: period.since, until: period.until })
      })
      .catch(e => { if (alive) setError(String((e as Error)?.message ?? e)) })
    return () => { alive = false }
  }, [scope, rankMode, grain, period, onEnvelope])

  useEffect(() => {
    if (openId === null) { setMembers(null); return }
    let alive = true
    setMembers(null)
    setMembersError(null)
    fetchMembers(openId, { since: period.since, until: period.until })
      .then(d => { if (alive) setMembers(d) })
      .catch(e => { if (alive) setMembersError(String((e as Error)?.message ?? e)) })
    return () => { alive = false }
  }, [openId, period])

  const medianCiLo = useMemo(() => {
    const xs = (data?.places ?? []).map(p => p.vpp_ci_lo).filter((v): v is number => v !== null).sort((a, b) => a - b)
    return xs.length ? xs[Math.floor(xs.length / 2)] : null
  }, [data])

  const routeByCity = useMemo(() => {
    const m = new Map<string, number>()
    for (const p of data?.places ?? []) m.set(p.city_code || '—', (m.get(p.city_code || '—') ?? 0) + 1)
    return [...m.entries()].sort((a, b) => b[1] - a[1])
  }, [data])

  const controls = (
    <div className="vt-controls">
      <div className="vt-controls-row">
        <span className="vt-seg" role="group" aria-label="Period grain">
          <button type="button" aria-pressed={grain === 'iso_week'} onClick={() => pickGrain('iso_week')}>ISO week</button>
          <button type="button" aria-pressed={grain === 'calendar_month'} onClick={() => pickGrain('calendar_month')}>Month</button>
          <button type="button" aria-pressed={grain === 'custom'} onClick={() => pickGrain('custom')}>Custom</button>
        </span>
        <span className="vt-seg" role="group" aria-label="Rank mode">
          <button type="button" aria-pressed={rankMode === 'top'} onClick={() => setRankMode('top')}>Top</button>
          <button type="button" aria-pressed={rankMode === 'bottom'} onClick={() => setRankMode('bottom')}>Bottom</button>
        </span>
        <span className="vt-actions-right">
          <button type="button" className="vt-btn vt-btn--secondary vt-btn--sm" onClick={onCsv}>CSV</button>
          <button type="button" className="vt-btn vt-btn--secondary vt-btn--sm" onClick={onPng}>PNG</button>
        </span>
      </div>
      {grain === 'custom' && (
        <div className="vt-dates">
          <input type="date" aria-label="Since" min={PERIOD_FLOOR} value={custom.since} aria-invalid={custom.since < PERIOD_FLOOR} onChange={e => setCustom({ ...custom, since: e.target.value })} />
          <span>to</span>
          <input type="date" aria-label="Until" min={PERIOD_FLOOR} value={custom.until} aria-invalid={custom.until < custom.since} onChange={e => setCustom({ ...custom, until: e.target.value })} />
          <button type="button" className="vt-btn vt-btn--secondary vt-btn--sm" disabled={customInvalid} onClick={confirmCustom}>Confirm</button>
          {customInvalid && <span className="vt-danger">Floor is 1 Jan 2026 (R5).</span>}
        </div>
      )}
      <p className="vt-caption">
        {data?.policy_line ?? 'Bottom 10% is computed within the active scope.'} The ranking key is the CI lower bound, not the point estimate. Custom range floor: 1 Jan 2026.{' '}
        <a href={defHref('hub-bottom-x-pct')}>{data?.policy_label ?? 'bottom 10% (fixed policy)'}</a> · period <span className="vt-mono">{period.since}</span> to <span className="vt-mono">{period.until}</span>
      </p>
    </div>
  )

  if (error) {
    const notBuilt = /^API 503\b/.test(error)
    return (
      <>
        {controls}
        <div className="vt-lead">
          <p className="vt-sentence">{notBuilt ? 'Fact table not built' : 'Ranking unavailable'}</p>
          {notBuilt
            ? <p className="vt-caption"><span className="vt-badge vt-badge--muted">{NEEDS_LIVE_WIRE}</span> specialist_wbr.order_fact has not been built by the MEA-1 fact build. Counts are unknown, not zero. Roster denominators are never substituted.</p>
            : <p className="vt-error">{error}</p>}
        </div>
      </>
    )
  }
  if (!data) return <>{controls}<p className="vt-note">Loading ranking…</p></>

  const isHmo = scopeKind === 'hubs' || data.scope.kind === 'hmo'
  const rowsFilter = { scope, since: period.since, until: period.until }

  return (
    <>
      {controls}

      {isHmo && (
        <div className="vt-lead">
          {data.hmo_none_sentence
            ? <SummaryBullets items={summaryPoints(data.hmo_none_sentence)} />
            : <SummaryBullets items={[`${data.places.filter(p => p.in_city_bottom_10).length} of your ${data.places.length} hubs ${data.places.filter(p => p.in_city_bottom_10).length === 1 ? 'is' : 'are'} in ${data.scope.city_code ?? 'the city'}'s bottom 10% for ${period.since} to ${period.until}.`]} />}
          <p className="vt-caption">A bottom 10% cut inside a handful of hubs is meaningless, so at your scope the list shows your own hubs with their position in the city ranking, and flags any that fall in the city&apos;s bottom 10%.</p>
        </div>
      )}

      {data.places.length === 0 && (
        <p className="vt-note">No hub in this scope has {'≥'}100 completed orders in the period; nothing is ranked. {data.low_n_excluded.length} places are listed below as n too low.</p>
      )}

      {data.places.map((p: RankedPlace) => {
        const open = openId === p.place_id
        const bottomRow = rankMode === 'bottom' && (isHmo ? p.in_city_bottom_10 : true)
        const vppCls = tone(p.vpp_ci_lo, medianCiLo, bottomRow)
        return (
          <div key={p.place_id} className={open ? 'vt-open' : undefined}>
            {isHmo ? (
              <div className="vt-hmo-row">
                <span className="vt-place-title">
                  <span className="vt-place-name">{p.place_name}</span>
                  <span className="vt-badge">{p.channel || (p.place_kind === 'occ' ? 'ServiceHub' : 'At-Home')}</span>
                  <span className="vt-hmo-rank">city rank <span className="vt-mono">{p.city_rank ?? '—'}</span> of <span className="vt-mono">{p.city_eligible ?? '—'}</span></span>
                </span>
                <span className="vt-metrics">
                  <Metric label="VPP/1k" value={p.vpp_per_1000} n={p.vpp_n} resp={p.vpp_response_rate} ciLo={p.vpp_ci_lo} cls={vppCls} def="vpp-per-1000" />
                  <Metric label="MPP/1k" value={p.mpp_per_1000} n={p.mpp_n} resp={p.mpp_response_rate} ciLo={p.mpp_ci_lo} cls="" def="mpp-per-1000" />
                  <Metric label="Hema/1k" value={p.hematoma_per_1000} n={p.hematoma_n ?? p.draws} resp={p.hematoma_response_rate} ciLo={p.hematoma_ci_lo} cls="" def="hematoma-per-1000" />
                </span>
                <span className="vt-caption">{p.in_city_bottom_10 ? `in ${data.scope.city_code ?? 'the city'}'s bottom 10%` : medianCiLo !== null && p.vpp_ci_lo !== null && p.vpp_ci_lo <= medianCiLo ? 'at or better than the city median' : 'below the city median; not in the bottom 10%'}</span>
                <a className="vt-rows vt-rows--inline" href={rawRowsHref({ metric: 'vpp-per-1000', side: 'num', ...rowsFilter, place_id: p.place_id })}>→ <span className="vt-mono">{p.rows_num}</span>/<span className="vt-mono">{p.rows_den}</span> rows</a>
              </div>
            ) : (
              <button type="button" className="vt-rank" aria-expanded={open} onClick={() => setOpenId(open ? null : p.place_id)}>
                <span className="vt-place-title">
                  <span className="vt-rank-no">#{p.rank}</span>
                  <span className="vt-place-name">{p.place_name}</span>
                  <span className={`vt-badge ${open ? 'vt-badge--page' : ''}`}>{p.channel || (p.place_kind === 'occ' ? 'ServiceHub' : 'At-Home')}</span>
                  <span className="vt-city">{p.city_code || '—'} city</span>
                  <span className="vt-caret">{open ? '▾' : '▸'}</span>
                </span>
                <span className="vt-caption">{p.hmo_name ? <>HMO <span className="vt-mono">{p.hmo_name}</span></> : 'no HMO — ServiceHub'}</span>
                <span className="vt-metrics">
                  <Metric label="VPP/1k" value={p.vpp_per_1000} n={p.vpp_n} resp={p.vpp_response_rate} ciLo={p.vpp_ci_lo} cls={vppCls} def="vpp-per-1000" />
                  <Metric label="MPP/1k" value={p.mpp_per_1000} n={p.mpp_n} resp={p.mpp_response_rate} ciLo={p.mpp_ci_lo} cls={tone(p.mpp_ci_lo, null, false)} def="mpp-per-1000" />
                  <Metric label="Hema/1k" value={p.hematoma_per_1000} n={p.hematoma_n ?? p.draws} resp={p.hematoma_response_rate} ciLo={p.hematoma_ci_lo} cls="" def="hematoma-per-1000" />
                </span>
                <span className="vt-persist">
                  {p.persistence && <span className="vt-badge vt-badge--danger">{p.persistence}</span>}
                  {p.contributors.length > 0 && (
                    <span className="vt-caption">contributors {p.contributors.map((c, i) => <span key={c.name}>{i > 0 && ' · '}<span className="vt-mono">{c.name}</span> (<span className="vt-mono">{c.share_pct}</span>%, <span className="vt-mono">{c.count}</span>)</span>)}</span>
                  )}
                </span>
                <span className="vt-rows">→ <span className="vt-mono">{p.rows_num}</span>/<span className="vt-mono">{p.rows_den}</span> rows</span>
              </button>
            )}
            {open && !isHmo && (
              <>
                <div className="vt-member" style={{ gap: 2 }}>
                  <a className="vt-rows vt-rows--inline" href={rawRowsHref({ metric: 'vpp-per-1000', side: 'num', ...rowsFilter, place_id: p.place_id })}>→ <span className="vt-mono">{p.rows_num}</span> rows (numerator)</a>
                  <a className="vt-rows vt-rows--inline" href={rawRowsHref({ metric: 'vpp-per-1000', side: 'den', ...rowsFilter, place_id: p.place_id })}>→ <span className="vt-mono">{p.rows_den}</span> rows (denominator)</a>
                </div>
                <div className="vt-overline">Members</div>
                {membersError && <p className="vt-error">{membersError}</p>}
                {!members && !membersError && <p className="vt-note">Loading members…</p>}
                {members && members.members.length === 0 && <p className="vt-note">No completed orders for this hub in the period.</p>}
                {members && members.members.map(m => <MemberRow key={m.specialist_id} m={m} since={period.since} until={period.until} scope={scope} />)}
              </>
            )}
          </div>
        )
      })}

      {data.low_n_excluded.length > 0 && (
        <div className="vt-route">
          <h2>n too low (under 100 completed orders) — listed, never ranked</h2>
          {data.low_n_excluded.map(x => (
            <div key={x.place_id} className="vt-route-row"><span>{x.place_name}</span><span>{x.draws} orders</span></div>
          ))}
        </div>
      )}

      {!isHmo && (
        <div className="vt-route">
          <h2>Route, {rankMode === 'bottom' ? 'bottom' : 'top'} 10% by city</h2>
          {routeByCity.map(([city, n]) => (
            <div key={city} className="vt-route-row"><span>{city} city</span><span>{n} places</span></div>
          ))}
          <p className="vt-caption"><a className="vt-rows" href={rawRowsHref({ metric: 'hub-rank-position', side: 'den', ...rowsFilter })}>→ raw rows for this ranking</a> · a suppressed cell means n too low, never zero.</p>
        </div>
      )}
      {isHmo && (
        <p className="vt-note"><a className="vt-rows" href={rawRowsHref({ metric: 'hub-rank-position', side: 'den', ...rowsFilter })}>→ raw rows for the city ranking</a> · scope is a parameter: this is the same layout with fewer rows and within-scope wording, not a second screen.</p>
      )}
      <p className="vt-note">Test entities excluded: <span className="vt-mono">{data.test_excluded.specialist}</span> FieldSpecialist, <span className="vt-mono">{data.test_excluded.hubs}</span> hubs.</p>
    </>
  )
}
