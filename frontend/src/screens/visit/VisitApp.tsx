// VisitApp.tsx — V2-VISIT page shell (spec 217, pack C8). Faithful port of
// specs/217-specialist-360-v2/design/V2-VISIT.html (sticky header + three tabs).
// design-gate: ignore — the vendored design pack lives under specs/217-specialist-360-v2/design/.
//
// One route `#visit`, three tabs on the hash: `#visit` (Due, default — R63),
// `#visit#bottom`, `#visit#requests`; `?scope=` rides on the same hash and is
// owned by V2Shell (lib/v2shell readScopeHash / writeScopeHash). Scope is one
// parameter, never three screens (R34). Tab 2 mounts only when active, so its
// heavier query never blocks tab 1's first paint (hld §3 V-gate).
import { useCallback, useEffect, useRef, useState } from 'react'
import { useV2Shell } from '../../lib/v2shell'
import { downloadVisitCsv } from '../../api/visit'
import { exportVisitPng, fmtAsOfIst, type VisitTab } from './floor'
import { readVisitTab, writeVisitTab } from './visitHash'
import { TabDue } from './TabDue'
import { TabBottom } from './TabBottom'
import { TabRequests } from './TabRequests'
import './visit.css'

const TABS: { id: VisitTab; label: string }[] = [
  { id: 'due', label: 'Due' },
  { id: 'bottom', label: 'Bottom 10%' },
  { id: 'requests', label: 'Requests' },
]

export interface TabEnvelope { as_of: string | null; provisional: boolean }
/** CSV query the active tab wants the twin to carry (period etc.). */
export type CsvQuery = Record<string, string | undefined>

export default function VisitApp(): React.JSX.Element {
  const { shell, asOf, scope } = useV2Shell()
  const [tab, setTab] = useState<VisitTab>(() => readVisitTab())
  const [env, setEnv] = useState<TabEnvelope>({ as_of: null, provisional: true })
  const [csvQuery, setCsvQuery] = useState<CsvQuery>({})
  const rootRef = useRef<HTMLDivElement>(null)

  useEffect(() => {
    const onHash = () => setTab(readVisitTab())
    window.addEventListener('hashchange', onHash)
    return () => window.removeEventListener('hashchange', onHash)
  }, [])

  // Shell scope value → API scope parameter (national | <city_code> | hmo).
  const shellScope = scope ?? shell?.scope.default ?? 'national'
  const apiScope = shellScope === 'hubs'
    ? 'hmo'
    : shellScope === 'city'
      ? (shell?.scope.city ?? 'national')
      : 'national'
  const scopeChip = shell?.scope.options.find(o => o.value === shellScope)?.label ?? 'Scope: National'
  const asOfIso = env.as_of ?? asOf?.as_of ?? null

  const onEnvelope = useCallback((e: TabEnvelope, q: CsvQuery = {}) => {
    setEnv(e)
    setCsvQuery(q)
  }, [])

  const csvTab = tab === 'bottom' ? 'ranking' : tab
  const onCsv = () => { void downloadVisitCsv(csvTab, { scope: apiScope, ...csvQuery }) }
  const onPng = () => {
    if (rootRef.current) void exportVisitPng(rootRef.current, tab, apiScope, asOfIso, env.provisional)
  }

  return (
    <div className="vt" ref={rootRef} data-tab={tab}>
      <div className="vt-head">
        <div className="vt-head-row">
          <span className="vt-badge vt-badge--scope">{scopeChip}</span>
          <span className="vt-asof">as of <span className="vt-mono">{fmtAsOfIst(asOfIso)}</span> IST</span>
          {env.provisional && <span className="vt-badge vt-badge--accent vt-badge--right">provisional</span>}
        </div>
        <div role="tablist" aria-label="Visit plan tabs" className="vt-tabs">
          {TABS.map(t => (
            <button
              key={t.id}
              type="button"
              role="tab"
              className="vt-tab"
              aria-selected={tab === t.id}
              onClick={() => writeVisitTab(t.id)}
            >
              {t.label}
            </button>
          ))}
        </div>
      </div>
      <div className="vt-body">
        {tab === 'due' && <TabDue scope={apiScope} onEnvelope={onEnvelope} onCsv={onCsv} onPng={onPng} />}
        {tab === 'bottom' && <TabBottom scope={apiScope} scopeKind={shellScope} onEnvelope={onEnvelope} onCsv={onCsv} onPng={onPng} />}
        {tab === 'requests' && <TabRequests scope={apiScope} onEnvelope={onEnvelope} onCsv={onCsv} onPng={onPng} />}
      </div>
      <div className="vt-png-footer" data-png-footer hidden />
    </div>
  )
}
