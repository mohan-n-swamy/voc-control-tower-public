import { SummaryBullets } from '../../components/SummaryBullets'
import { summaryPoints } from '../../lib/summary'
import { NEEDS_LIVE_WIRE } from '../raw/rawHelpers'
// DvAutomationTab — C4 / R27: Known · New · Overall × Pre 30d · Post 30d · Post 31–60d.
// design-gate: ignore — implemented FROM specs/217-specialist-360-v2/design/V2-EFFECT.html
// (state 2). Counts, not rates. Production path is `needs_live_wire` until MEA-5: every
// count is an em dash and the NEEDS_LIVE_WIRE badge names the missing feed. The locked
// R27 figures live only in the mock and the test fixture.
import { useApi } from '../../api/client'
import { dvAutomationUrl, type EffectDvAutomationResponse } from '../../api/effect'
import { composeDvAutomationSentence } from './composeDvAutomationSentence'
import { fmtAsOfIst, num } from './format'
import { RowsLink } from './PopulationRows'
import { DV_NOT_WIRED } from './effectDrill'

const DV_BLOCKED = { blocked: DV_NOT_WIRED } as const

const ROWS = [
  { id: 'known', label: 'Known customers', sub: '· on the watchlist, n', reading: 'The population the automation covers.' },
  { id: 'new', label: 'New customers', sub: '· untracked, not yet covered, n', reading: 'A coverage gap: the rule does not reach them yet.' },
  { id: 'overall', label: 'Overall', sub: '· all DV reschedules in scope, n', reading: 'A mix of the two above, not a verdict on the automation.' },
] as const

function direction(pre: number | null, post60: number | null, id: string): { text: string; cls: string } {
  if (pre == null || post60 == null) return { text: '—', cls: 'eff-band--none' }
  if (post60 < pre) return { text: '▼ falling', cls: id === 'overall' ? 'eff-band--flat' : 'eff-band--improved' }
  if (post60 > pre) return { text: '▲ rising', cls: id === 'overall' ? 'eff-band--flat' : 'eff-band--worsened' }
  return { text: '— flat', cls: 'eff-band--flat' }
}

export function DvAutomationTab({ scope }: { scope: string }): React.JSX.Element {
  const { data, error } = useApi<EffectDvAutomationResponse>(dvAutomationUrl(scope))
  const byPop = new Map(data?.rows.map(r => [r.population, r.counts]) ?? [])
  const excl = data?.test_excluded
  return (
    <>
      <div className="eff-verdict">
        {error && <p className="eff-cap">{error}</p>}
        <SummaryBullets items={[
          'Compare the covered watchlist and the wider population separately.',
          ...summaryPoints(composeDvAutomationSentence(data?.sentence_slots ?? {})),
        ]} />
        <div className="eff-rowlinks">
          <RowsLink n={null} link={DV_BLOCKED} suffix="numerator" />
          <RowsLink n={null} link={DV_BLOCKED} suffix="denominator" />
          <span className="eff-faint">
            Counts, not rates: these are DV reschedule events in each window. Test entities excluded: <span className="eff-mono">{num(excl?.specialist)}</span> FieldSpecialist, <span className="eff-mono">{num(excl?.hubs)}</span> hubs.
          </span>
        </div>
      </div>
      <div className="eff-block" style={{ borderBottom: 0 }}>
        <div className="eff-block-head">
          <h2 className="eff-h2">Three populations, DV reschedule events</h2>
          <span className="eff-cap">Window 30 days before, 30 days after, then days 31 to 60 — printed on every export.</span>
        </div>
        <table className="eff-table">
          <thead>
            <tr aria-hidden="true" style={{ height: 0 }}>
              <th style={{ height: 0, padding: 0, border: 0, width: 430 }} />
              <th style={{ height: 0, padding: 0, border: 0, width: 104 }} />
              <th style={{ height: 0, padding: 0, border: 0, width: 104 }} />
              <th style={{ height: 0, padding: 0, border: 0, width: 120 }} />
              <th style={{ height: 0, padding: 0, border: 0, width: 150 }} />
              <th style={{ height: 0, padding: 0, border: 0, width: 130 }} />
              <th style={{ height: 0, padding: 0, border: 0 }} />
            </tr>
            <tr>
              <th className="eff-left">Population</th>
              <th className="eff-sep"><span className="eff-dotted" title="DV reschedule events in the 30 days before the automation went live. Attributed by event date.">Pre 30d</span></th>
              <th><span className="eff-dotted" title="DV reschedule events in the 30 days after the automation went live.">Post 30d</span></th>
              <th><span className="eff-dotted" title="DV reschedule events in days 31 to 60 after the automation went live. The latest window is provisional.">Post 31–60d</span></th>
              <th className="eff-sep">Direction</th>
              <th className="eff-muted">Rows</th>
              <th className="eff-left eff-sep">Reading</th>
            </tr>
          </thead>
          <tbody>
            {ROWS.map(r => {
              const c = byPop.get(r.id)
              const dir = direction(c?.pre_30d ?? null, c?.post_31_60d ?? null, r.id)
              return (
                <tr key={r.id}>
                  <td className="eff-left">{r.label} <span className="eff-sub">{r.sub} <span className="eff-mono">—</span></span></td>
                  <td className="eff-sep">{num(c?.pre_30d)}</td>
                  <td>{num(c?.post_30d)}</td>
                  <td>{num(c?.post_31_60d)}</td>
                  <td className={`eff-sep eff-change ${dir.cls}`}>{dir.text}</td>
                  <td><RowsLink n={null} link={DV_BLOCKED} /></td>
                  <td className="eff-act" style={{ color: 'var(--text-body)' }}>{r.reading}</td>
                </tr>
              )
            })}
          </tbody>
        </table>
        <div className="eff-lines-sm">
          <span>Events are attributed by event date against the automation go-live date.</span>
          <span>A natural comparator is not randomised; part of the known-customer fall is regression to the mean, so the effect is a range, not a point.</span>
          <span>Coverage: new untracked customers are the population the automation does not yet cover. The gap is a scope gap, not a failure of the rule.</span>
        </div>
        <p className="eff-cap">
          Check a number: <RowsLink n={null} link={DV_BLOCKED} suffix="raw rows for these windows" /> · <a href="#definitions">→ definitions and reconciliation</a>. DV automation counts use the automation's own log. <span className="ui-badge eff-badge-wire">{NEEDS_LIVE_WIRE}</span> means a count is unknown, not zero
          {data?.blocked_on?.length ? `: ${data.blocked_on.join('; ')}` : ''}. Data as of <span className="eff-mono">{fmtAsOfIst(data?.as_of)}</span> IST.
        </p>
      </div>
    </>
  )
}
