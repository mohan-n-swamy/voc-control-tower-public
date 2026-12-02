/**
 * S1Kanban — triage queue for the VoC associate.
 *
 * 2026-05-16 Phase-2 fixture-rip:
 *   - removed all CASES fixture; useApi drives the kanban
 *   - loading -> SkeletonRows per lane
 *   - error   -> ErrorBanner at the top with Retry
 *   - empty   -> EmptyState card (when no cases across all lanes)
 *   - per-lane empty stays as a small "Empty" dashed box (lane-scoped UX)
 */
import { useState, useMemo } from 'react'
import { Icon } from '../components/Icon'
import { AppShell } from '../components/AppShell'
import { LANES, AGENTS, CATEGORIES, type Case } from '../data/vocData'
import { useApi, apiPost, ApiPostError } from '../api/client'
import { ErrorBanner, EmptyState, SkeletonRows } from '../components/UXStates'
import type { KanbanResponse, KanbanCase } from '../api/types'
import { clipSummary } from '../lib/summaryClip'
import { useTier } from '../lib/tier'

function ageFromIso(iso: string): string {
  const mins = Math.floor((Date.now() - new Date(iso).getTime()) / 60000)
  if (mins < 60) return `${mins}m`
  const h = Math.floor(mins / 60)
  if (h < 24) { const r = mins % 60; return r > 0 ? `${h}h ${r}m` : `${h}h` }
  return `${Math.floor(h / 24)}d`
}

function slaFromAge(age: string): 'red' | 'amber' | 'green' {
  const m = age.match(/^(\d+)(m|h|d)/)
  if (!m) return 'amber'
  const mins = m[2] === 'm' ? +m[1] : m[2] === 'h' ? +m[1] * 60 : +m[1] * 1440
  return mins > 120 ? 'red' : mins > 30 ? 'amber' : 'green'
}

function apiCaseToCase(c: KanbanCase, lane: string): Case {
  const age = ageFromIso(c.received_at)
  // B4: null when wire has no voc_category → KanbanCard skips chip render
  const catKey = c.voc_category ? c.voc_category.toLowerCase().replace(/\s+/g, '_') : null
  return {
    id: c.source_pk.startsWith('VOC-') ? c.source_pk : `VOC-${c.voc_case_id}`,
    source: c.source,
    category: catKey,
    // B7: hub not on kanban wire — sentinel kept for Case-shape compat; not rendered on card
    hub: '—',
    city: c.city ?? '—',
    // B6: nps_score not on kanban wire — sentinel kept for Case-shape compat; not rendered on card
    nps: 0,
    age,
    sla: slaFromAge(age),
    assignee: c.assigned_to ?? null,
    lane,
    customer: '[CUSTOMER]',
    mobile_last4: '—',
    request_id: c.request_id ?? '',
    summary: c.summary ?? 'No summary available.',
    quote: null,
    voc_case_id: c.voc_case_id,
  }
}

/** Reshape the API kanban response into a flat case list + lane totals.
 *
 * Defense-in-depth: the Pydantic schema declares `mine` + `available_to_claim`
 * as Optional[KanbanColumn] = None. Before backend's response_model_exclude_none
 * was added (2026-05-17 blank-tab fix), the wire emitted those keys as `null`,
 * which made `Object.entries(resp).map(...).count` throw a TypeError → React
 * unmount → blank dashboard. We keep the null-guard here so the page survives
 * any future contract regression on the backend side (Honor-system → Mechanism).
 */
function shapeKanban(resp: KanbanResponse): { cases: Case[]; totalByLane: Record<string, number> } {
  const laneMap: Record<string, string> = { closed_today: 'closed' }
  const cases: Case[] = []
  const totalByLane: Record<string, number> = {}
  for (const [key, col] of Object.entries(resp) as [string, { count: number; cases: KanbanCase[] } | null][]) {
    if (col == null) continue
    const lane = laneMap[key] ?? key
    if (Array.isArray(col.cases)) {
      cases.push(...col.cases.map(c => apiCaseToCase(c, lane)))
    }
    totalByLane[lane] = typeof col.count === 'number' ? col.count : 0
  }
  return { cases, totalByLane }
}

/* ── Local shared primitives ── */

function SourceChip({ source }: { source: string }) {
  // DB enum + short-code keys map to the same chip. Wire sometimes ships
  // canonical enum (nps_flagged) and sometimes short-code (nps) — accept both.
  const map: Record<string, { cls: string; label: string }> = {
    nps:              { cls: 'chip--orange', label: 'NPS' },
    nps_flagged:      { cls: 'chip--orange', label: 'NPS' },
    social:           { cls: 'chip--red',    label: 'Social' },
    fd:               { cls: 'chip--amber',  label: 'FreshDesk' },
    freshdesk_webhook:{ cls: 'chip--amber',  label: 'FreshDesk' },
    sleuth:           { cls: 'chip--outline',label: 'Sleuth' },
    webhook:          { cls: 'chip--outline',label: 'Webhook' },
    legacy_sheet:     { cls: 'chip--outline',label: 'Legacy' },
  }
  const m = map[source] ?? { cls: 'chip--outline', label: source }
  return <span className={`chip chip--dot ${m.cls}`}>{m.label}</span>
}

// 2026-05-17 — backend stores assignee as full email (e.g. "operator@ops.example.org")
// but AGENTS list uses 2-letter ids (MN, RK, SK …). Showing "?" on every assigned
// card was a real pilot bug. Map email → AGENTS by initials, fall back to first
// 2 chars of the local-part so unknown emails still get a recognisable avatar.
function emailToAgentId(email: string): string {
  const local = (email.split('@')[0] || '').trim()
  if (!local) return '??'
  const parts = local.split(/[._-]+/).filter(Boolean)
  if (parts.length >= 2) return (parts[0][0] + parts[1][0]).toUpperCase()
  return local.slice(0, 2).toUpperCase()
}
function AgentAvatar({ id }: { id: string }) {
  // Direct AGENTS lookup (canonical 2-letter id).
  const direct = AGENTS.find(x => x.id === id)
  if (direct) {
    return <span className="avatar sm" style={{ background: direct.color }} title={direct.name}>{direct.id}</span>
  }
  // Email path — derive initials, map to AGENTS if available, else show as-is.
  if (id.includes('@')) {
    const ini = emailToAgentId(id)
    const mapped = AGENTS.find(x => x.id === ini)
    if (mapped) {
      return <span className="avatar sm" style={{ background: mapped.color }} title={mapped.name}>{mapped.id}</span>
    }
    return <span className="avatar sm avatar--grey" title={id}>{ini}</span>
  }
  // Unknown id (neither AGENTS-id nor email) — preserve original fallback.
  return <span className="avatar sm avatar--grey">?</span>
}

function SlaDot({ sla }: { sla: string }) {
  return <span className={`sla-dot ${sla === 'amber' ? 'amber' : sla === 'red' ? 'red' : ''}`} />
}

function Toast({ show, title, sub }: { show: boolean; title?: string; sub?: string }) {
  return (
    <div style={{
      position: 'fixed', bottom: 56, right: 24, zIndex: 9998,
      background: 'var(--ink-800)', color: '#E8ECF1',
      padding: '12px 18px', borderRadius: 10,
      border: '1px solid var(--ink-line)',
      boxShadow: '0 8px 24px rgba(0,0,0,.28)',
      display: 'flex', gap: 10, alignItems: 'center',
      transform: show ? 'translateY(0)' : 'translateY(12px)',
      opacity: show ? 1 : 0,
      transition: 'transform .2s, opacity .2s',
      pointerEvents: 'none',
    }}>
      <Icon name="check-circle" size={16} style={{ color: 'var(--brand-green)', flexShrink: 0 }} />
      <div>
        <div style={{ font: '700 13px/1 var(--font)' }}>{title}</div>
        {sub && <div style={{ font: '500 11px/1.3 var(--font-mono)', color: 'var(--ink-text-soft)', marginTop: 3 }}>{sub}</div>}
      </div>
    </div>
  )
}

/* ── Kanban card ── */

function KanbanCard({ c, dragging, onDragStart, onDragEnd, onClaim, onOpen, canMutate }: {
  c: Case; dragging: boolean; onDragStart: () => void; onDragEnd: () => void;
  onClaim: () => void; onOpen: (c: Case) => void; canMutate: boolean;
}) {
  // B4: only render category chip when we have a real category from the wire.
  // null / '' / 'unknown' all mean "wire didn't classify" → render nothing.
  const showCategory = !!c.category && c.category !== 'unknown'
  const catLabel = showCategory ? (CATEGORIES.find(x => x.id === c.category)?.label ?? c.category) : null
  return (
    <div draggable={canMutate} onDragStart={onDragStart} onDragEnd={onDragEnd}
      onClick={() => onOpen(c)}
      style={{
        background: '#fff', border: '1px solid var(--brand-border)', borderRadius: 10,
        padding: 12, boxShadow: 'var(--sh-1)', cursor: 'pointer',
        opacity: dragging ? 0.4 : 1,
        transform: dragging ? 'scale(.985)' : 'none',
        transition: 'box-shadow .15s, transform .15s',
        display: 'flex', flexDirection: 'column', gap: 8, userSelect: 'none',
      }}>
      {/* id + sla age */}
      <div style={{ display: 'flex', alignItems: 'center', gap: 8 }}>
        <SlaDot sla={c.sla} />
        <span className="ty-mono" style={{ font: '600 11px var(--font-mono)', color: 'var(--brand-text-muted)' }}>{c.id}</span>
        <div className="spacer" />
        <span className="ty-caption tnum" style={{ color: c.sla === 'red' ? 'var(--sla-red)' : c.sla === 'amber' ? 'var(--brand-orange-deep)' : 'var(--brand-text-soft)' }}>
          {c.age}
        </span>
      </div>

      {/* source + category */}
      <div style={{ display: 'flex', gap: 6, flexWrap: 'wrap' }}>
        <SourceChip source={c.source} />
        {showCategory && <span className="chip chip--outline">{catLabel}</span>}
      </div>

      {/* BLUF 2-line clamp — case.summary is the raw Sonnet 5-paragraph
          narrative (## Context / ## What Happened / …). Even with line-clamp
          the LLM markdown leaks through. clipSummary strips the headings
          and caps at 160 chars so the card reads as a one-glance BLUF. */}
      <div style={{
        font: '400 12px/1.45 var(--font)', color: 'var(--brand-text)',
        display: '-webkit-box', WebkitLineClamp: 2, WebkitBoxOrient: 'vertical',
        overflow: 'hidden',
      } as React.CSSProperties}>
        {clipSummary(c.summary)}
      </div>

      {/* meta + assignee — B6/B7: kanban wire carries no nps_score / hub.
          City is shown via S2 navigation; NPS detail lives on the case page. */}
      <div style={{ display: 'flex', alignItems: 'center', gap: 8 }}>
        <span className="ty-caption" style={{ color: 'var(--brand-text-soft)' }}>
          {c.city !== '—' ? c.city : ''}
        </span>
        <div className="spacer" />
        {c.assignee
          ? <AgentAvatar id={c.assignee} />
          : canMutate
            ? <button onClick={e => { e.stopPropagation(); onClaim() }} style={{ height: 22, padding: '0 8px', borderRadius: 999, background: 'var(--brand-orange)', color: '#fff', border: 0, font: '700 9px/1 var(--font)', letterSpacing: '.06em', textTransform: 'uppercase', cursor: 'pointer' }}>Claim</button>
            : <span className="ty-caption" style={{ color: 'var(--brand-text-disabled)' }}>unassigned</span>}
      </div>
    </div>
  )
}

/* ── Main S1 Kanban ── */

export function S1Kanban({ onOpenCase }: { onOpenCase?: (c: Case) => void }) {
  const { email, canMutate } = useTier()
  const kanbanReq = useApi<KanbanResponse>('/voc-complaints/v1/voc/kanban')
  const shaped = useMemo(
    () => kanbanReq.data ? shapeKanban(kanbanReq.data) : { cases: [], totalByLane: {} },
    [kanbanReq.data],
  )

  // Local case state allows drag-drop without round-tripping to the server;
  // syncs whenever the API delivers a new snapshot.
  const [localCases, setLocalCases] = useState<Case[] | null>(null)
  const cases = localCases ?? shaped.cases

  // When fresh API data arrives, replace local mutation state.
  useMemo(() => {
    if (kanbanReq.data) setLocalCases(null)
  }, [kanbanReq.data])

  const [dragId, setDragId] = useState<string | null>(null)
  const [hoverLane, setHoverLane] = useState<string | null>(null)
  const [filter, setFilter] = useState<'all' | 'mine' | 'unassigned'>('all')
  const [toast, setToast] = useState<{ title: string; sub: string } | null>(null)

  // Wire stores current assignee as email. Legacy rows may still carry the
  // signed-in user's derived two-letter code; never bind "Mine" to one person.
  const filtered = useMemo(() => {
    if (filter === 'mine') {
      if (!email) return []
      const legacyId = emailToAgentId(email)
      return cases.filter(c => c.assignee?.toLowerCase() === email.toLowerCase() || c.assignee === legacyId)
    }
    if (filter === 'unassigned') return cases.filter(c => !c.assignee)
    return cases
  }, [cases, email, filter])

  const byLane = useMemo(() => {
    const m: Record<string, Case[]> = {}
    LANES.forEach(l => (m[l.id] = []))
    filtered.forEach(c => m[c.lane]?.push(c))
    Object.values(m).forEach(arr =>
      arr.sort((a, b) => {
        const order: Record<string, number> = { red: 0, amber: 1, green: 2 }
        return (order[a.sla] ?? 3) - (order[b.sla] ?? 3)
      })
    )
    return m
  }, [filtered])

  const popToast = (msg: { title: string; sub: string }) => {
    setToast(msg)
    setTimeout(() => setToast(null), 2200)
  }

  // Map kanban lane id → pipeline_status. The backend state machine
  // (state_machine.py _TRANSITIONS) decides what's legal from the current
  // status; we just hand it the target and let it 409 on illegal moves.
  // The `mine` / `available_to_claim` rails are filter-driven, not status-
  // driven — don't fire a transition for those.
  const LANE_TO_STATUS: Record<string, string | null> = {
    new: 'new',
    triaged: 'triaged',
    investigating: 'investigating',
    // Terminal lanes are display-only. CR19 owns the guarded /resolve → /close flow.
    ready: null,
    closed: null,
    mine: null,
    available_to_claim: null,
  }

  const onDrop = async (laneId: string) => {
    if (laneId === 'ready' || laneId === 'closed') {
      setDragId(null)
      setHoverLane(null)
      popToast({ title: 'Resolve and close from the case page — corrective action and RCA required.', sub: '' })
      return
    }
    if (!dragId || !canMutate || !email) return
    const c = cases.find(x => x.id === dragId)
    const lane = LANES.find(l => l.id === laneId)
    setDragId(null)
    setHoverLane(null)
    if (!c || !lane) return

    const targetStatus = LANE_TO_STATUS[laneId]
    if (targetStatus == null) {
      popToast({ title: 'Filter lane', sub: `${lane.title} is a filter view, not a status` })
      return
    }
    if (!c.voc_case_id) {
      popToast({ title: 'Move failed', sub: 'Missing voc_case_id' })
      return
    }

    // Optimistic move — backend confirms; rollback on 409 illegal transition.
    setLocalCases(prev => (prev ?? cases).map(x => x.id === c.id ? { ...x, lane: laneId } : x))
    try {
      await apiPost(
        `/voc-complaints/v1/voc/case/${c.voc_case_id}/transition`,
        { target_status: targetStatus, actor_email: email },
        { actorEmail: email },
      )
      popToast({ title: 'Moved', sub: `${c.id} → ${lane.title}` })
      kanbanReq.retry()
    } catch (e) {
      setLocalCases(null)
      const msg = e instanceof ApiPostError ? `${e.status}: ${e.message}` : String((e as Error)?.message ?? e)
      popToast({ title: 'Move rejected', sub: msg })
    }
  }

  // Note: only Open cases reflects true lane totals; SLA/Unassigned are sampled from the visible head of each lane (cap KANBAN_PER_LANE_CAP).
  const openCasesTotal = Object.entries(shaped.totalByLane)
    .filter(([lane]) => lane !== 'closed')
    .reduce((s, [, n]) => s + (n || 0), 0)
  const slaVisible = cases.filter(c => c.sla === 'red').length
  const unassignedVisible = cases.filter(c => !c.assignee).length
  const stats: { label: string; value: string | number; tone: string }[] = [
    { label: 'Open cases',      value: openCasesTotal, tone: '' },
    { label: 'SLA breach risk', value: `~${slaVisible} (top of queue)`, tone: 'red' },
    { label: 'Unassigned',      value: `~${unassignedVisible} (top of queue)`, tone: '' },
  ]

  // Loading: no data yet & request in flight
  const showLoading = kanbanReq.loading && !kanbanReq.data
  // Error: API failed and we have nothing real to show
  const showError = !!kanbanReq.error && !kanbanReq.data
  // Empty: API succeeded but every lane is empty
  const showEmpty = !!kanbanReq.data && cases.length === 0

  return (
    <AppShell active="kanban" dense>
      {/* Filter strip */}
      <div style={{ height: 56, padding: '0 24px', display: 'flex', alignItems: 'center', gap: 14, background: 'var(--brand-bg)', borderBottom: '1px solid var(--brand-border)' }}>
        {/* h2 (not h1) — AppShell renders the page-level sr-only h1; this is a section heading. */}
        <h2 className="ty-h1" style={{ fontSize: 18 }}>Triage queue</h2>
        {/* B8: count = sum of authoritative lane totals from API, not visible-card count.
            Visible cards are capped per lane (KANBAN_PER_LANE_CAP), so cases.length
            understates the real queue size. */}
        <span className="chip chip--outline" style={{ height: 24 }}>
          {Object.values(shaped.totalByLane).reduce((s, n) => s + (n || 0), 0).toLocaleString()} total
        </span>
        <div className="spacer" />

        <div style={{ display: 'flex', gap: 4, padding: 3, background: 'var(--brand-bg-soft)', borderRadius: 8 }}>
          {(['all', 'mine', 'unassigned'] as const).map(f => (
            <button key={f} onClick={() => setFilter(f)} style={{ padding: '5px 12px', borderRadius: 6, border: 0, background: filter === f ? '#fff' : 'transparent', color: filter === f ? 'var(--brand-text)' : 'var(--brand-text-soft)', font: '600 12px/1 var(--font)', boxShadow: filter === f ? 'var(--sh-1)' : 'none' }}>
              {f.charAt(0).toUpperCase() + f.slice(1)}
            </button>
          ))}
        </div>

        {/* Dead Source/Hub filter buttons removed (Run-2 audit §S1). The
            mine/unassigned/all filter is the only working filter. Re-add
            Source/Hub when /v1/triage/kanban accepts ?source= and ?hub=
            query params end-to-end. */}
        <button className="btn btn--ghost btn--sm" onClick={kanbanReq.retry} aria-label="Refresh triage queue">
          <Icon name="refresh-cw" size={13} /> Refresh
        </button>
      </div>

      {/* Stats rail */}
      <div style={{ padding: '16px 24px 0', display: 'grid', gridTemplateColumns: '1fr 1fr 1fr', gap: 12 }}>
        {stats.map(s => (
          <div key={s.label} className="card" style={{ padding: '12px 16px', display: 'flex', alignItems: 'center', gap: 12 }}>
            <div>
              <div className="ty-micro" style={{ color: 'var(--brand-text-soft)' }}>{s.label}</div>
              <div className="hstack" style={{ alignItems: 'baseline', gap: 6, marginTop: 2 }}>
                <div className="ty-display tnum" style={{ fontSize: 22, color: s.tone === 'red' ? 'var(--sla-red)' : 'var(--brand-text)' }}>{s.value}</div>
              </div>
            </div>
          </div>
        ))}
      </div>

      {/* Page-level error banner */}
      {showError && (
        <div style={{ padding: '12px 24px 0' }}>
          <ErrorBanner
            size="full"
            message="Live triage queue unavailable"
            detail={kanbanReq.error ?? undefined}
            onRetry={kanbanReq.retry}
          />
        </div>
      )}

      {/* Whole-page empty state when API succeeded with zero cases */}
      {showEmpty && (
        <div style={{ padding: '24px' }}>
          <EmptyState
            icon="inbox"
            title="No cases in the queue right now"
            hint="The triage queue refreshes automatically. New NPS / social / FreshDesk signals land here as soon as they arrive."
          />
        </div>
      )}

      {/* Kanban lanes */}
      {!showError && !showEmpty && (
        <div style={{
          padding: '16px 24px 32px',
          display: 'grid',
          gridTemplateColumns: `repeat(${LANES.length}, minmax(0, 1fr))`,
          gap: 12, alignItems: 'start', minHeight: 600,
        }}>
          {LANES.map(lane => {
            const items = byLane[lane.id] ?? []
            const isTerminalLane = lane.id === 'ready' || lane.id === 'closed'
            const isHover = !isTerminalLane && hoverLane === lane.id
            const dotColor = lane.tone === 'orange' ? 'var(--brand-orange)'
              : lane.tone === 'green' ? 'var(--brand-green)'
              : lane.tone === 'red' ? 'var(--sla-red)'
              : 'var(--brand-grey)'

            return (
              <div key={lane.id}
                onDragOver={isTerminalLane ? undefined : e => { e.preventDefault(); setHoverLane(lane.id) }}
                onDragLeave={isTerminalLane ? undefined : () => setHoverLane(null)}
                onDrop={isTerminalLane ? undefined : () => onDrop(lane.id)}
                style={{ display: 'flex', flexDirection: 'column', gap: 8, minWidth: 0 }}
              >
                {/* Lane header — show API total when live, else card count */}
                <div style={{ display: 'flex', alignItems: 'center', gap: 8, padding: '4px 4px 10px', borderBottom: '1px solid var(--brand-border)', marginBottom: 4 }}>
                  <span style={{ width: 8, height: 8, borderRadius: 999, background: dotColor, boxShadow: lane.id === 'new' ? '0 0 0 3px rgba(247,148,29,.18)' : 'none' }} />
                  <h3 className="ty-h3">{lane.title}</h3>
                  <span className="ty-micro tnum" style={{ color: 'var(--brand-text-soft)' }}>
                    {shaped.totalByLane[lane.id] ?? items.length}
                  </span>
                  {kanbanReq.data && shaped.totalByLane[lane.id] != null && shaped.totalByLane[lane.id] > items.length && (
                    <span className="ty-caption" style={{ color: 'var(--brand-text-disabled)' }}>+{shaped.totalByLane[lane.id] - items.length} hidden</span>
                  )}
                  {/* F-006 2026-05-19: right-edge `{laneIdx+1}` ordinal removed — lane sequence is implicit. */}
                </div>

                {/* Cards / skeleton / empty */}
                <div style={{
                  display: 'flex', flexDirection: 'column', gap: 8,
                  background: isHover ? 'var(--brand-orange-15)' : 'transparent',
                  borderRadius: 8, padding: isHover ? 6 : 0,
                  transition: 'background .15s, padding .15s',
                  minHeight: 80,
                }}>
                  {showLoading ? (
                    <SkeletonRows count={3} height={108} />
                  ) : items.length === 0 ? (
                    // F-012 2026-05-19: explainer copy replaces bare "Empty"
                    // placeholder. Teaches what would land in the lane.
                    <div style={{ padding: '20px 14px', textAlign: 'center', border: '1px dashed var(--brand-border)', borderRadius: 8, color: 'var(--brand-text-soft)', font: '400 11px/1.5 var(--font)' }}>
                      {lane.emptyHint ?? 'Empty'}
                    </div>
                  ) : items.map(c => (
                    <KanbanCard key={c.id} c={c} dragging={dragId === c.id}
                      onDragStart={() => setDragId(c.id)}
                      onDragEnd={() => { setDragId(null); setHoverLane(null) }}
                      onClaim={async () => {
                        if (!c.voc_case_id || !canMutate || !email) {
                          popToast({ title: 'Claim failed', sub: 'Missing voc_case_id' })
                          return
                        }
                        // Optimistic local update so the card moves instantly.
                        setLocalCases(prev => (prev ?? cases).map(x => x.id === c.id ? { ...x, assignee: email, lane: 'triaged' } : x))
                        try {
                          await apiPost(
                            `/voc-complaints/v1/voc/case/${c.voc_case_id}/assign`,
                            { actor_email: email },
                            { actorEmail: email },
                          )
                          popToast({ title: 'Claimed', sub: `${c.id} assigned to you` })
                          kanbanReq.retry()  // refetch authoritative server state
                        } catch (e) {
                          // Rollback local mutation on failure.
                          setLocalCases(null)
                          const msg = e instanceof ApiPostError ? `${e.status}: ${e.message}` : String((e as Error)?.message ?? e)
                          popToast({ title: 'Claim failed', sub: msg })
                        }
                      }}
                      onOpen={c => onOpenCase?.(c)}
                      canMutate={canMutate}
                    />
                  ))}
                </div>
              </div>
            )
          })}
        </div>
      )}

      <Toast show={!!toast} title={toast?.title} sub={toast?.sub} />
    </AppShell>
  )
}
