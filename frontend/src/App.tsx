import { Suspense, lazy, useState, useEffect } from 'react'
import { TierProvider, useTier } from './lib/tier'
import { parseSlug, slugFor, canonicalizeLocationHash, type ScreenId } from './lib/hash'
import { VOC_HOME_SCREEN } from './lib/vocHome'
import { S0Login } from './screens/S0Login'
import { S2CasePage, S3Paste, S4Investigation, S5Resolve, S6Promise } from './screens/S2S7CaseFlow'
import { S8Search, S9Metrics, S10Admin, S11Similar } from './screens/S8S11'
import { E1Search } from './screens/E1Search'
import { E2Profile } from './screens/E2Profile'
import { E3Draw, E4Fallback } from './screens/E3E4Draw'
import { UsersRoles } from './screens/UsersRoles'
import { HubRanking } from './screens/HubRanking'
import { HubDetail } from './screens/HubDetail'
import { PageSkeleton } from './components/UXStates'
import type { Case } from './data/vocData'
import { GoldenFlow } from './screens/GoldenFlow'
import { QualitySignal } from './screens/QualitySignal'
import { RootCauseTrends } from './screens/RootCauseTrends'
import { AcademyApp } from './screens/academy/AcademyApp'
import { V2Shell } from './components/shell/V2Shell'
import { FleetApp } from './screens/fleet/FleetApp'

// Phone Book (spec 210, C8) — lazy chunk so the tower's initial bundle does
// not pay for the directory. Module contract: default export, `sub` prop.
const PhoneBookApp = lazy(() => import('./screens/phonebook/PhoneBookApp'))
const HeatmapApp = lazy(() => import('./screens/heatmap/HeatmapApp'))
// Visit plan (spec 217, V2-VISIT C8) — lazy chunk; default export, tab read from the hash.
const VisitApp = lazy(() => import('./screens/visit/VisitApp'))
const ScorecardApp = lazy(() => import('./screens/scorecard/ScorecardApp'))
const WavesApp = lazy(() => import('./screens/waves/WavesApp'))

// V2-specialist record (spec 217, C2) — lazy chunk like the Phone Book. Flag-gated:
// VITE_V2_SPECIALIST_RECORD === '1' mounts the new record; anything else keeps E2Profile
// (binary rollback, R69). Both mount inside the V2Shell rail.
//
// 2026-09-10 production rollback: the V2 record omits legacy E2Profile surfaces
// still required on #specialist-profile:{id} — photo, contact/person details, 90d
// NPS/VPP chips, pediatric/geriatric age-mix VPP, and the specialist_id training
// proxy. Keep the import + env read so a future parity re-enable is one flip;
// force the fallback until that lands. Ops rebuild override:
// ops/compose.specialist-record-flag-off.yml
const SpecialistRecordApp = lazy(() => import('./screens/specialistRecord/SpecialistRecordApp'))
const V2_SPECIALIST_RECORD_REQUESTED = import.meta.env.VITE_V2_SPECIALIST_RECORD === '1'
// eslint-disable-next-line no-constant-binary-expression -- forced off on purpose (2026-09-10); specialist-record-route.test.ts pins this form
const V2_SPECIALIST_RECORD_ON = false && V2_SPECIALIST_RECORD_REQUESTED
// V2-EFFECT (spec 217) — is training working. Lazy chunk; mounts inside the V2Shell rail.
// Slug `effectiveness` only (shared lld §5.1 / R-3) — `#effectiveness#induction` is the
// induction artboard; EffectApp reads that suffix from location.hash itself because
// parseSlug drops everything after `#`.
const EffectApp = lazy(() => import('./screens/effectiveness/EffectApp'))
// Exit evidence (spec 217, V2-EXIT) — lazy chunk. Route `#specialist:{id}:exit` only;
// no NAV_ITEMS / rail entry (JOBS D.10): the sole entry is the explicit second
// action on the FieldSpecialist record. Server answers 423 until HR signs off (R49).
const ExitEvidenceApp = lazy(() => import('./screens/exitEvidence/ExitEvidenceApp'))
// V2-GOV governance room (spec 217, C15). Lazy chunk; renders inside V2Shell.
// Rank gate (rbac_admin) lives inside GovApp via useTier.
const GovApp = lazy(() => import('./screens/governance/GovApp'))
// Raw rows (spec 217 V2-RAW, C1) — lazy chunk; `sub` carries '' | '/{filters-token}'.
const RawRowsApp = lazy(() => import('./screens/raw/RawRowsApp'))
// V2-DEFS (spec 217, C1) — lazy chunk; `#definitions` / `#definitions:{metric_id}`.
const DefsApp = lazy(() => import('./screens/defs/DefsApp'))
const ReportApp = lazy(() => import('./screens/report/ReportApp'))

// Training log (spec 217 V2-LOG C6) — phone-first offline write surface. Lazy
// chunk, same contract as PhoneBookApp: default export, `sub` prop. Rendered
// standalone (no V2Shell rail) — the vendored design/V2-LOG.html artboards show
// the screen owning its own sticky sync-strip header at 390 AND 1440.
const LogApp = lazy(() => import('./screens/log/LogApp'))

const LABELS: Record<string, string> = {
  s0: 'S0', s1: 'S1', s2: 'S2', s3: 'S3', s4: 'S4', s5: 'S5', s6: 'S6', s7: 'S7',
  s8: 'S8', s9m: 'S9m', s9: 'S9', s10: 'S10', s11: 'S11',
  e1: 'E1', e2: 'E2', e3: 'E3', e4: 'E4', e5: 'E5',
  hotspots: 'HM',
  users: 'Users',
  h1: 'H1',
  h2: 'H2',
  gf: 'GF',
  'quality-signal': 'Quality',
  'root-cause-trends': 'RC',
  visit: 'Visit',
  effectiveness: 'Effect',
  waves: 'Waves',
  log: 'Log',
  rows: 'Rows',
  definitions: 'Defs',
  report: 'Report',
  fleet: 'Fleet',
  governance: 'Governance',
  TrainingAcademy: 'GUR',
  phonebook: 'PB',
  scorecard: 'SC',
}

// Hash format: `screen` or `screen:id`.
//   #s2:4567  · open VOC case 4567
//   #s5:4567  · resolve/verdict step on case 4567
//   #s6:4567  · customer promise capture on case 4567
//   #s7:4567  · CAPA modal on case 4567
//   #s11:4567 · similar-cases anchored on case 4567
//   #e2:1234  · FieldSpecialist profile 1234
//   #e3:BLR9  · draw detail for request BLR9 (alphanumeric request_id)
//   #e5       · VPP Concentration analysis (no ID)
// Numeric IDs parse as Number; e3 keeps the raw string because request_ids
// carry a city prefix (BLR1007556) per request_journey schema.
const CASE_SCREENS = new Set(['s2', 's5', 's6', 's7', 's11'])

// S10 admin tabs — the bell deep-links to `#s10:notifications`. Any other
// suffix falls back to the default tab inside S10Admin.
const S10_TABS = new Set(['rules', 'unmatched', 'notifications'])

// How long the route-transition PageSkeleton stays up on a hash route change.
// Long enough to cover the unmount/remount flash + first fetch kickoff, short
// enough to never feel like a spinner gate (audit doctrine: < 300ms).
const ROUTE_SKELETON_MS = 200

function parseHash(): { screen: string; id: number | null; rid: string | null; tab: string | null } {
  // Use the shared slug lib so old AND new hash forms both resolve.
  // Empty hash falls back to 'gf' (Golden Flow) — the canonical landing for ALL
  // users of the VoC Control Tower (2026-07-18, Mohan). minRank 0, so org_viewer
  // sees it too. Was briefly 'e1' on 2026-08-31: that request was for the FieldSpecialist 360
  // landing INSIDE the v2 rail (the shell's landing.route, routes_shell.py), not the
  // whole tower's front door — changing it here moved every VoC user's landing page.
  const raw = location.hash.replace('#', '')
  if (!raw) return { screen: VOC_HOME_SCREEN, id: null, rid: null, tab: null }
  // TrainingAcademy hash family uses a `/` separator (#TrainingAcademy/trainings,
  // #TrainingAcademy/learner/{code}) — incompatible with parseSlug's `:` split.
  // Short-circuit BEFORE parseSlug. The return shape intentionally reuses the
  // existing nullable `tab` field as a route-local side-channel:
  //   - screen==='s10'      → tab is an Admin tab name (rules/unmatched/notifications)
  //   - screen==='TrainingAcademy'  → tab is the raw TrainingAcademy sub-path ('' | '/trainings' | ...)
  //   - any other screen    → tab is null
  // TrainingAcademy never uses App.tsx id/rid; those stay null, and AcademyApp parses
  // employee code params from `tab` after AppInner promotes it to academySub.
  if (raw === 'TrainingAcademy' || raw.startsWith('TrainingAcademy/')) {
    const sub = raw.replace(/^TrainingAcademy/, '') // '' | '/trainings' | '/learner/OH1234'
    return { screen: 'TrainingAcademy', id: null, rid: null, tab: sub }
  }
  // Phone Book hash family (#phonebook, #phonebook/{person_id}) — spec 210.
  // Same `/` separator + short-circuit pattern as TrainingAcademy above: `tab` carries
  // the raw sub-path ('' | '/123'); PhoneBookApp parses the person_id from it.
  if (raw === 'phonebook' || raw.startsWith('phonebook/')) {
    const sub = raw.replace(/^phonebook/, '') // '' | '/123'
    return { screen: 'phonebook', id: null, rid: null, tab: sub }
  }
  if (raw === 'hotspots' || raw.startsWith('hotspots/')) {
    const sub = raw.replace(/^hotspots/, '')
    return { screen: 'hotspots', id: null, rid: null, tab: sub }
  }
  // Raw rows hash family (#rows, #rows/{filters-token}) — spec 217 V2-RAW (slice lld §9).
  // Same `/` short-circuit: `tab` carries the raw sub-path; RawRowsApp parses the
  // drill token through lib/drill.ts parseDrillToken (the only consumer).
  if (raw === 'rows' || raw.startsWith('rows/')) {
    const sub = raw.replace(/^rows/, '').split('?')[0] // '' | '/{token}'
    return { screen: 'rows', id: null, rid: null, tab: sub }
  }
  // Training log hash family (#log, #log/place/{hub_id}, #log/new?specialist=&course=)
  // — spec 217 V2-LOG C6 / root lld §5.1 (phonebook-style `/` short-circuit).
  // `tab` carries the raw sub-path; LogApp parses place/prefill params from it.
  if (raw === 'log' || raw.startsWith('log/') || raw.startsWith('log?')) {
    const sub = raw.replace(/^log/, '') // '' | '/place/12' | '/new?specialist=34&course=x'
    return { screen: 'log', id: null, rid: null, tab: sub }
  }
  const { screen, rest } = parseSlug(raw)
  if (!screen) return { screen: VOC_HOME_SCREEN, id: null, rid: null, tab: null }
  const idStr = rest ?? ''
  const idHead = idStr.split(':')[0]
  const id = idHead && /^\d+$/.test(idHead) ? Number(idHead) : null
  // `#specialist:{id}:exit` (SCREEN-LIST:230) → the restricted exit-evidence mode of
  // that record. Deliberately NOT a TO_SLUG entry: `#exit:{id}` must not resolve.
  if (screen === 'e2' && id != null && idStr.split(':')[1] === 'exit') {
    return { screen: 'exit', id, rid: null, tab: null }
  }
  // E3 uses alphanumeric request_id (e.g. BLR1007556) — preserve raw string.
  // V2-DEFS deep link carries a kebab metric_id (#definitions:vpp-per-1000) — same passthrough.
  const rid = idStr && (screen === 'e3' || screen === 'definitions') ? idStr : null
  // S10 carries a tab suffix (#routing:notifications). Bad strings → null,
  // so S10Admin's own default ('rules') wins.
  const tab = idStr && screen === 's10' && S10_TABS.has(idStr) ? idStr : null
  return { screen, id, rid, tab }
}

// Screens a general-access (org_viewer) user must NOT see. Hitting any
// of these via deep-link triggers a toast + auto-redirect to the viewer's
// landing (Golden Flow). Composed by parseHash().screen — only the prefix
// is checked, so `#s10:notifications` is treated as `s10` (still blocked).
//
// 2026-05-19 RBAC v1.1 — keep in sync with AppShell.NAV_ITEMS minRank (rank-based).
// 2026-05-20 — s2 (case detail) UNBLOCKED per Mohan. Viewers reach s2 only
// by clicking a search result; they need to see the case body to triage
// what they found. Mutations on s2 (Unclaim/Transfer/R&R/Reveal-PII/CAPA)
// are enforced server-side by RBAC — backend rejects mutation calls from
// non-voc_agent tiers regardless of frontend button state.
// 2026-07-18 — s8 (VOC case Search) BLOCKED for viewers: VOC Workbench is
// agent-only (Mohan). Viewers still have the generic top-bar search box.
const ORG_VIEWER_BLOCKED_SCREENS = new Set([
  's0', 's1', 's3', 's4', 's5', 's6', 's7', 's8', 's10', 's11', 's9', 's9m', 'users',
])

// Landing = Golden Flow (2026-07-18). Was s8/Search, now blocked for viewers.
const ORG_VIEWER_LANDING = VOC_HOME_SCREEN

export default function App() {
  return (
    <TierProvider>
      <AppInner />
    </TierProvider>
  )
}

function AppInner() {
  const { tier, isLoading } = useTier()
  // RBAC v1.1: canonicalise old slug forms to the new readable ones in
  // the URL bar BEFORE parseHash reads. Replaces #s2 → #case etc. via
  // history.replaceState (no hashchange fire). Idempotent.
  canonicalizeLocationHash()
  const init = parseHash()
  const [screen, setScreen] = useState(init.screen)
  const [openCase, setOpenCase] = useState<Case | null>(
    CASE_SCREENS.has(init.screen) && init.id ? ({ voc_case_id: init.id } as Case) : null,
  )
  const [openSpecialistId, setOpenSpecialistId] = useState<number | null>(
    (init.screen === 'e2' || init.screen === 'exit') && init.id ? init.id : null,
  )
  const [openHubId, setOpenHubId] = useState<number | null>(
    init.screen === 'h2' && init.id ? init.id : null,
  )
  const [openRequestId, setOpenRequestId] = useState<string | null>(init.rid)
  const [adminTab, setAdminTab] = useState<string | null>(init.screen === 's10' ? init.tab : null)
  // TrainingAcademy sub-path (everything after #TrainingAcademy). Mirrors adminTab for S10.
  // parseHash stashes the sub in `tab` when screen==='TrainingAcademy'; we promote it
  // to dedicated state so renderScreen can read it (bare `tab` is NOT in scope
  // inside renderScreen — only state is). This also isolates App.tsx route
  // state from AppShell, which has no `tab` prop.
  const [academySub, setAcademySub] = useState<string | null>(
    init.screen === 'TrainingAcademy' ? init.tab : null,
  )
  // Phone Book sub-path (everything after #phonebook). Same promotion pattern
  // as academySub above (spec 210 C8).
  const [phonebookSub, setPhonebookSub] = useState<string | null>(
    init.screen === 'phonebook' ? init.tab : null,
  )
  const [heatmapSub, setHeatmapSub] = useState<string | null>(
    init.screen === 'hotspots' ? init.tab : null,
  )
  const [openWaveId, setOpenWaveId] = useState<number | null>(
    init.screen === 'waves' && init.id ? init.id : null,
  )
  // Raw rows sub-path (everything after #rows) — spec 217 V2-RAW C1.
  const [rowsSub, setRowsSub] = useState<string | null>(
    init.screen === 'rows' ? init.tab : null,
  )
  // Training log sub-path (everything after #log). Same promotion pattern as
  // phonebookSub above (spec 217 V2-LOG C6).
  const [logSub, setLogSub] = useState<string | null>(
    init.screen === 'log' ? init.tab : null,
  )
  // Deep-link guard toast — visible briefly when an org_viewer hits a
  // restricted hash. The redirect to ORG_VIEWER_LANDING happens 2s
  // after the toast appears so the user reads it before the screen flips.
  const [guardToastVisible, setGuardToastVisible] = useState(false)
  // Track which surface the toast is about (purely for the message body).
  const [guardToastFor, setGuardToastFor] = useState<string | null>(null)

  // Route-transition skeleton. AppShell is owned by each screen (not persistent
  // at App level), so a hash swap unmounts shell + content together. Show the
  // AppShell-shaped PageSkeleton for a short, fixed window on every route
  // change — including cold open / case deep-link (#s2:{id}) — so a route swap
  // never paints blank or jumps between uneven per-panel loading states.
  // Screens still render after ROUTE_SKELETON_MS regardless of data readiness;
  // per-panel skeletons (SkeletonRows inside panels) take it from there. This
  // is deliberately a timer, not a global data-loading bus.
  const [routeTransition, setRouteTransition] = useState(true)
  // Raw/Heatmap filter tokens update mounted screens; exclude them from the unmounting skeleton.
  const routeKey = [
    screen,
    openCase?.voc_case_id ?? '',
    openSpecialistId ?? '',
    openHubId ?? '',
    openRequestId ?? '',
    adminTab ?? '',
    academySub ?? '',
    phonebookSub ?? '',
    openWaveId ?? '',
    logSub ?? '',
  ].join(':')

  useEffect(() => {
    setRouteTransition(true)
    const t = window.setTimeout(() => setRouteTransition(false), ROUTE_SKELETON_MS)
    return () => window.clearTimeout(t)
  }, [routeKey])

  useEffect(() => {
    const handler = () => {
      // Canonicalise URL bar slug on every hashchange (lets internal
      // writes that still emit old #sN forms render as new readable
      // slugs without forcing every call site to migrate immediately).
      canonicalizeLocationHash()
      const { screen: s, id, rid, tab } = parseHash()
      setScreen(s)
      if (CASE_SCREENS.has(s) && id) {
        setOpenCase({ voc_case_id: id } as Case)
      } else if ((s === 'e2' || s === 'exit') && id) {
        setOpenSpecialistId(id)
      } else if (s === 'h2' && id) {
        setOpenHubId(id)
      } else if ((s === 'e3' || s === 'definitions') && rid) {
        setOpenRequestId(rid)
      } else if (s === 'waves') {
        setOpenWaveId(id)
      } else if (!CASE_SCREENS.has(s) && s !== 'e2' && s !== 'exit' && s !== 'e3' && s !== 'h2') {
        setOpenCase(null); setOpenSpecialistId(null); setOpenRequestId(null); setOpenHubId(null); setOpenWaveId(null)
      }
      // Route-local substate is mutually exclusive: entering TrainingAcademy clears
      // Admin tab state; entering Admin clears TrainingAcademy sub-path state.
      setAdminTab(s === 's10' ? tab : null)
      setAcademySub(s === 'TrainingAcademy' ? tab : null)
      setPhonebookSub(s === 'phonebook' ? tab : null)
      setHeatmapSub(s === 'hotspots' ? tab : null)
      setRowsSub(s === 'rows' ? tab : null)
      setLogSub(s === 'log' ? tab : null)
    }
    window.addEventListener('hashchange', handler)
    return () => window.removeEventListener('hashchange', handler)
  }, [])

  // RBAC v1.1 — deep-link guard for org_viewer.
  // When the resolved tier is the floor and the current screen is on the
  // block-list, show a toast + redirect to the viewer's landing after 2s.
  // Wait for tier resolution before deciding (isLoading=true → no-op).
  useEffect(() => {
    if (isLoading) return
    if (tier !== 'org_viewer') return
    if (!ORG_VIEWER_BLOCKED_SCREENS.has(screen)) return

    setGuardToastFor(screen)
    setGuardToastVisible(true)
    const t = window.setTimeout(() => {
      location.hash = slugFor(ORG_VIEWER_LANDING as ScreenId)
      // Toast hides shortly after the redirect lands (the new screen
      // change will re-run this effect; if the new screen is allowed
      // the toast clears below).
    }, 2000)
    return () => window.clearTimeout(t)
  }, [tier, isLoading, screen])

  // Clear the toast once the user lands on an allowed surface.
  useEffect(() => {
    if (tier !== 'org_viewer') {
      setGuardToastVisible(false)
      return
    }
    if (!ORG_VIEWER_BLOCKED_SCREENS.has(screen)) {
      setGuardToastVisible(false)
    }
  }, [tier, screen])

  const handleOpenCase = (c: Case) => {
    setOpenCase(c)
    location.hash = c.voc_case_id ? slugFor('s2', c.voc_case_id) : slugFor('s2')
    setScreen('s2')
  }
  const handleBack = () => { setOpenCase(null); location.hash = slugFor('s8'); setScreen('s8') }

  const handleOpenSpecialist = (id: number) => {
    setOpenSpecialistId(id)
    location.hash = slugFor('e2', id)
    setScreen('e2')
  }
  const handleBackToSearch = () => { setOpenSpecialistId(null); location.hash = slugFor('e1'); setScreen('e1') }

  // Demo-only screens — fixture-driven, not yet case-aware. Reachable only in
  // dev (the screen-jumper). Production users land on S1 instead. Real flow
  // for those actions is the S2 case page §13/§14/etc which IS live.
  const DEMO_SCREENS = new Set(['s3', 's4', 's5', 's6', 's9m', 's11', 'e4'])

  function renderScreen() {
    if (DEMO_SCREENS.has(screen) && !import.meta.env.DEV) {
      // Production hit on a demo screen — redirect to the closest real surface.
      // S5/S6 land on the case page (real verdict/promise/CAPA live there).
      // S3/S4 fall back to kanban.
      if (CASE_SCREENS.has(screen) && openCase?.voc_case_id) {
        location.hash = slugFor('s2', openCase.voc_case_id)
        return <S2CasePage vocCaseId={openCase.voc_case_id} onBack={handleBack} />
      }
      location.hash = slugFor('s8')
      return <S8Search />
    }
    switch (screen) {
      case 's0':  return <S0Login />
      case 's1':  return <S8Search />
      case 's2':  return <S2CasePage vocCaseId={openCase?.voc_case_id} onBack={handleBack} />
      case 's3':  return <S3Paste />
      case 's4':  return <S4Investigation />
      case 's5':  return <S5Resolve vocCaseId={openCase?.voc_case_id} />
      case 's6':  return <S6Promise vocCaseId={openCase?.voc_case_id} />
      // Legacy S7 was an inert launch/email mock. Always show the real S2
      // CAPA bridge (or the live queue when no case is selected).
      case 's7':  return openCase?.voc_case_id
        ? <S2CasePage vocCaseId={openCase.voc_case_id} onBack={handleBack} />
        : <S8Search />
      case 's8':  return <S8Search />
      case 's9m': return <S9Metrics />
      // adminTab is already validated against S10_TABS in parseHash, so the
      // cast here is safe — any unknown string was nulled out upstream.
      case 's10': return <S10Admin initialTab={(adminTab ?? undefined) as 'rules' | 'unmatched' | 'notifications' | undefined} />
      case 's11': return <S11Similar />
      // One FieldSpecialist keeps its ORIGINAL screen content (leaderboards + filters) and
      // sits inside the V2Shell rail (Mohan 2026-08-31). It is the default landing,
      // so without the rail every other v2 screen is unreachable from here.
      case 'e1':  return <V2Shell><E1Search onOpenSpecialist={handleOpenSpecialist} chrome={false} /></V2Shell>
      case 'e2':  return V2_SPECIALIST_RECORD_ON
        ? (
          <V2Shell showScope={false}>
            <Suspense fallback={<PageSkeleton rows={6} label="Loading FieldSpecialist record" />}>
              <SpecialistRecordApp specialistId={openSpecialistId ?? undefined} onBack={handleBackToSearch} />
            </Suspense>
          </V2Shell>
        )
        : <V2Shell showScope={false}><E2Profile specialistId={openSpecialistId ?? undefined} onBack={handleBackToSearch} chrome={false} /></V2Shell>
      // Exit evidence (spec 217 V2-EXIT): no V2Shell rail — the mock carries its own
      // restricted top bar. Reached only from the record's explicit second action.
      case 'exit': return openSpecialistId != null ? (
        <Suspense fallback={<PageSkeleton rows={6} label="Loading exit evidence" />}>
          <ExitEvidenceApp specialistId={openSpecialistId} />
        </Suspense>
      ) : <V2Shell><E2Profile onBack={handleBackToSearch} chrome={false} /></V2Shell>
      case 'e3':  return <E3Draw requestId={openRequestId ?? undefined} />
      case 'e4':  return <E4Fallback kind="no_resolve" />
      // Hotspots (#hotspots[/…]) — spec 217 V2-HEAT. Chrome comes from V2Shell like
      // every other v2 screen; HeatmapApp itself renders no shell (it used to mount the
      // v1 AppShell, which showed v1 chrome and mislabelled an rbac_admin as VIEWER).
      case 'e5':
      case 'hotspots': return (
        <V2Shell>
          <Suspense fallback={<PageSkeleton rows={6} label="Loading Hotspots" />}>
            <HeatmapApp sub={screen === 'hotspots' ? (heatmapSub ?? '') : ''} />
          </Suspense>
        </V2Shell>
      )
      case 'users': return <UsersRoles />
      case 'visit': return (
        <V2Shell>
          <Suspense fallback={<PageSkeleton rows={6} label="Loading Visit plan" />}>
            <VisitApp />
          </Suspense>
        </V2Shell>
      )
      case 'scorecard': return (
        <V2Shell>
          <Suspense fallback={<PageSkeleton rows={6} label="Loading Scorecard" />}>
            <ScorecardApp />
          </Suspense>
        </V2Shell>
      )
      case 'effectiveness': return (
        <V2Shell>
          <Suspense fallback={<PageSkeleton rows={6} label="Loading Training effectiveness" />}>
            <EffectApp />
          </Suspense>
        </V2Shell>
      )
      case 'waves': return (
        <V2Shell>
          <Suspense fallback={<PageSkeleton rows={6} label="Loading Waves" />}>
            <WavesApp waveId={openWaveId} />
          </Suspense>
        </V2Shell>
      )
      // Training log (#log[/place/{id} | /new?…]) — spec 217 V2-LOG. Standalone
      // phone-first surface (R64); the V2 shell's phone bar links here.
      case 'log': return (
        <Suspense fallback={<PageSkeleton rows={6} label="Loading Training log" />}>
          <LogApp sub={logSub ?? ''} />
        </Suspense>
      )
      // Raw rows (#rows[/{filters-token}]) — spec 217 V2-RAW. Lazy chunk inside the
      // V2 shell; minRank 0 (masked rows), so NOT in ORG_VIEWER_BLOCKED_SCREENS.
      case 'rows': return (
        <V2Shell>
          <Suspense fallback={<PageSkeleton rows={6} label="Loading raw rows" />}>
            <RawRowsApp sub={rowsSub ?? ''} />
          </Suspense>
        </V2Shell>
      )
      case 'definitions': return (
        <V2Shell>
          <Suspense fallback={<PageSkeleton />}>
            <DefsApp metricId={openRequestId ? decodeURIComponent(openRequestId) : null} />
          </Suspense>
        </V2Shell>
      )
      case 'report': return <V2Shell><ReportApp /></V2Shell>
      case 'fleet': return <V2Shell><FleetApp /></V2Shell>
      case 'governance': return (
        <V2Shell>
          <Suspense fallback={<PageSkeleton rows={6} label="Loading Governance" />}>
            <GovApp />
          </Suspense>
        </V2Shell>
      )
      case 'h1':  return <HubRanking onOpenHub={(id) => { setOpenHubId(id); location.hash = slugFor('h2', id); setScreen('h2') }} />
      case 'h2':  return <HubDetail hubId={openHubId ?? undefined} onBack={() => { setOpenHubId(null); location.hash = slugFor('h1'); setScreen('h1') }} />
      case 'gf':  return <GoldenFlow />
      case 'quality-signal': return <QualitySignal />
      case 'root-cause-trends': return <RootCauseTrends />
      // TrainingAcademy (#TrainingAcademy[/…]) — parseHash short-circuits this family and stashes
      // the sub-hash in `tab` → promoted to `academySub` state (CODE-7). AcademyApp
      // owns the `/`-segment parser + React.lazy chunks for S1–S7 behind Suspense.
      // minRank 0 → NOT in ORG_VIEWER_BLOCKED_SCREENS (analytics is read-only
      // for all tiers; prd.md F1 / §4).
      case 'TrainingAcademy': return <AcademyApp sub={academySub ?? ''} />
      // Phone Book (#phonebook[/{person_id}]) — spec 210. Lazy chunk behind
      // Suspense; the fallback mirrors the route-transition PageSkeleton.
      // minRank 0 → NOT in ORG_VIEWER_BLOCKED_SCREENS (all-hands directory;
      // writes are owner-or-admin enforced server-side).
      case 'phonebook': return (
        <Suspense fallback={<PageSkeleton rows={6} label="Loading Phone Book" />}>
          <PhoneBookApp sub={phonebookSub ?? ''} />
        </Suspense>
      )
      default:    return <S8Search />
    }
  }

  // Debug screen-jumper visible in dev only. Production builds drop it entirely.
  const showDebugNav = import.meta.env.DEV

  return (
    <>
      {showDebugNav && (
        <nav
          aria-label="Developer screen jumper"
          style={{
            position: 'fixed', bottom: 12, left: '50%', transform: 'translateX(-50%)',
            display: 'flex', gap: 4, padding: '6px 10px',
            background: 'rgba(11,13,16,.88)', borderRadius: 999,
            backdropFilter: 'blur(12px)', zIndex: 9999,
            boxShadow: '0 4px 24px rgba(0,0,0,.35)',
          }}>
          {Object.entries(LABELS).map(([id, label]) => (
            <a key={id} href={`#${id}`} style={{
              padding: '4px 10px', borderRadius: 999,
              background: screen === id ? '#F7941D' : 'transparent',
              color: screen === id ? '#fff' : 'rgba(232,236,241,.7)',
              font: '600 11px/1 system-ui', textDecoration: 'none',
              transition: 'background .15s, color .15s',
            }}>{label}</a>
          ))}
        </nav>
      )}
      {routeTransition
        ? <PageSkeleton rows={6} label={`Loading ${LABELS[screen] ?? 'page'}`} />
        : renderScreen()}
      {/* RBAC v1.1 deep-link guard toast — org_viewer hitting a
          blocked screen. Auto-dismisses on redirect (2s).  */}
      {guardToastVisible && (
        <div
          role="status"
          aria-live="polite"
          style={{
            position: 'fixed', top: 16, right: 16,
            maxWidth: 360, padding: '12px 14px',
            background: 'var(--brand-warning-bg, #FEF3C7)',
            color: 'var(--brand-warning-text, #78350F)',
            border: '1px solid var(--brand-warning-border, #FCD34D)',
            borderRadius: 8,
            boxShadow: '0 8px 24px rgba(0,0,0,.18)',
            font: '500 13px/1.4 var(--font, system-ui)',
            zIndex: 10000,
          }}>
          <div style={{ fontWeight: 600, marginBottom: 2 }}>
            Read-only view
          </div>
          <div>
            This page (<code>#{guardToastFor}</code>) is for VOC associates.
            Taking you to Golden Flow…
          </div>
        </div>
      )}
    </>
  )
}
