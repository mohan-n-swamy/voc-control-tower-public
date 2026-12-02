/**
 * E2Profile — FieldSpecialist full-profile drill-down.
 *
 * 2026-05-16 Phase-2 fixture-rip:
 *   - removed SPECIALIST_PROFILE fixture + the liveToProfile merger that spread
 *     fixture defaults under live data
 *   - on loading: skeleton tree (no fixture preview)
 *   - on error:   ErrorBanner with retry (no fixture below)
 *   - on success: render exclusively from the live response
 *   - on missing pieces (no violations / no training / no quotes): per-section
 *     empty state
 */
import { useEffect, useState } from 'react'
import { Icon } from '../components/Icon'
import { AppShell } from '../components/AppShell'
import { Skeleton, SkeletonRows, ErrorBanner, EmptyState, ButtonBusy } from '../components/UXStates'
import type { Profile } from '../data/specialistData'
import { useApi, apiFetch, AuthExpiredError } from '../api/client'
import type { SpecialistAgeMixResponse, SpecialistProfileResponse, SpecialistTrainingResponse, SpecialistViolationsResponse, TrainingResolution } from '../api/types'
import { fmtIST } from '../lib/time'
import { useTier } from '../lib/tier'
import { useV2Shell, loadShellContext, type ShellContext } from '../lib/v2shell'
import { exitHashFor } from './exitEvidence/exitHelpers'

/**
 * Build a Profile entirely from the live response — no fixture spread.
 * Fields the API does not (yet) ship default to safe placeholders that the
 * UI renders as explicit "not yet captured" rather than fake values.
 */
/** Format ISO timestamp → "23 Mar 2026"; null → "—". */
function fmtDateOrDash(iso: string | null | undefined): string {
  if (!iso) return '—'
  return fmtIST(iso)
}

/** Round percentage chip values to whole numbers (62.29% → 62). Other units keep precision.
 * QW-5 2026-05-19 — backend ships ontime_pct as float; UI was leaking decimals. */
function fmtChipValue(v: number | string, unit: string): number | string {
  if (v === '—' || typeof v !== 'number') return v
  if (unit === '%') return Math.round(v)
  return v
}

function liveToProfile(
  r: SpecialistProfileResponse,
  training?: SpecialistTrainingResponse | null,
  violations?: SpecialistViolationsResponse | null,
  ageMixLifetime?: SpecialistAgeMixResponse | null,
  ageMix90d?: SpecialistAgeMixResponse | null,
): Profile {
  const fmt = (iso: string) => fmtIST(iso)
  const initials = r.identity.name_canonical.split(' ').map(w => w[0]).join('').slice(0, 2).toUpperCase()
  const isActive = r.identity.status === 'active'
  // 2026-05-17 B38 — shift derived from roster.shift_tags JSON (composer
  // already ships it). e.g. {"S1":true,"S2":false,"S4":true} → "S1, S4".
  // Off → "off"; absent → "—".
  let shiftDisplay = '—'
  const shiftTagsRaw = r.roster?.shift_tags
  if (shiftTagsRaw) {
    try {
      const parsed = typeof shiftTagsRaw === 'string' ? JSON.parse(shiftTagsRaw) : shiftTagsRaw
      const activeShifts = Object.entries(parsed as Record<string, boolean>).filter(([, v]) => v === true).map(([k]) => k)
      shiftDisplay = activeShifts.length ? activeShifts.join(', ') : 'off'
    } catch {
      shiftDisplay = '—'
    }
  }
  // F-005 2026-05-19: phone always masked by default. Full number now via
  // POST /v1/specialist/{id}/reveal-pii (audit-logged). r.identity.mobile_number
  // is no longer in the default response.
  const phoneDisplay = r.identity.mobile_last4 ? `•••••• ${r.identity.mobile_last4}` : '—'
  return {
    emp_id: r.identity.emp_id ?? '—',
    specialist_id: r.identity.specialist_id,
    name: r.identity.name_canonical,
    initials: initials || '—',
    // 2026-05-17 B37 — wire ships identity.photo_url (HTTP token URL from
    // specialist_360.identity, sync'd from Snowflake PROFILE_URL). Pre-fix the
    // sidebar always rendered initials; verified SampleSpecialist (E592) had a
    // live 23 KB JPEG at files.ops.example.org but UI showed "M". IdentitySidebar
    // now prefers <img> with onError → initials fallback when token expires.
    photo_url: r.identity.photo_url ?? null,
    is_hmo: r.hub?.is_hmo === true,
    // L1/L2/L3 stripe ships from M9 v1.1 — until then, omitted.
    stripe: '—',
    status: isActive ? 'active' : 'exited',
    hub: r.hub.hub_name ?? '—',
    city: r.hub.city_code ?? '—',
    // shift parsed from roster.shift_tags JSON above (2026-05-17 B38)
    shift: shiftDisplay,
    doj: r.identity.doj ? fmt(r.identity.doj) : '—',
    tenure: r.identity.tenure_days != null
      ? `${Math.floor(r.identity.tenure_days / 365)}y ${Math.floor((r.identity.tenure_days % 365) / 30)}m`
      : '—',
    dob_year: r.identity.dob_year ?? 0,
    // Phone full when backend ships mobile_number, masked-last4 fallback
    // (un-strip per feedback_hmo_email_not_pii.md — specialist mobile is internal).
    phone_last4: phoneDisplay,
    // HMO name still in default response; HMO email is reveal-gated (F-005).
    // Sidebar renders a "(hidden — click Reveal PII)" placeholder until the
    // operator opts into the audit-logged unmask.
    hmo_name: r.identity.hmo_name ?? '—',
    hmo_email: r.identity.hmo_email ?? '—',  // backend strips this; field stays for back-compat with reveal flow
    // 2026-05-17 B44 — chip + VPP rewired to SF-direct /age-mix endpoint
    // (Mohan's spec: 1 ORDERS row = 1 draw; 1 request can have N orders).
    // Previously the `draws` chip read stats.<w>.journey.draws_completed which
    // is REQUEST-count (PG.journey PK=request_id collapses multi-specialist per
    // request — verified E592: 3730 vs SF orders 4287, ~13% undercount).
    // Same denominator drives VPP/1k — switched to ageMix.vpp_per_1k_orders
    // for consistency. NPS + on-time stay on profile.stats (different sources).
    sparse: (ageMix90d?.total_orders ?? 0) < 10,
    // F-011 2026-05-19: KPI typography unified — labels carry the unit so
    // every value stands alone in big type. Pre-fix had 3 different patterns
    // (4.8 /5 muted suffix · 13.4 bare · 62.29 % suffix · 819 bare). `unit:'%'`
    // stays as metadata so fmtChipValue still rounds; the unit chrome next
    // to the value is no longer rendered.
    chips: [
      { key: 'nps',    label: 'Avg NPS /5',          k90: r.stats['90d'].nps?.nps_avg              ?? '—', lifetime: r.stats.lifetime.nps?.nps_avg              ?? '—', unit: '' },
      { key: 'vpp',    label: 'VPP /1k',             k90: r.stats['90d'].vpp_painful_per_1000      ?? '—', lifetime: r.stats.lifetime.vpp_painful_per_1000      ?? '—', unit: '' },
      { key: 'ontime', label: 'On-time %',           k90: r.stats['90d'].journey?.ontime_pct        ?? '—', lifetime: r.stats.lifetime.journey?.ontime_pct        ?? '—', unit: '%' },
      { key: 'draws',  label: 'Total draws',         k90: ageMix90d?.total_orders                   ?? '—', lifetime: ageMixLifetime?.total_orders                 ?? '—', unit: '' },
    ],
    // 2026-05-17 — wired to live endpoints (were hardcoded empty arrays
    // even though backend has both /v1/specialist/{id}/violations and
    // /v1/specialist/{id}/training surfaces). SampleSpecialist (E592) showed "No
    // training records yet" in UI while backend had 6 events.
    //
    // 2026-05-17 B41 — drop .slice(0,5). Mohan wants the FULL history visible
    // in the panel (scrollable). Backend ships up to page_size=500 for
    // violations and LIMIT 200 for training — both cover the worst-case FieldSpecialist
    // (max violations system-wide = 82; training rarely exceeds dozens).
    violations: (violations?.results ?? []).map(v => ({
      date: fmtDateOrDash(v.penalty_date),
      reason: v.reason,
      category: v.category,
      issue: v.issue_type,
      points: typeof v.points === 'number' ? v.points : 0,
      request_id: v.request_id ?? '—',
    })),
    // 2026-05-17 B41 — legacy `sheet:*` course_ids come from the historical
    // sheet ingest, which only ever recorded completion events (no assigned /
    // overdue lifecycle). Force status='completed' for these so they don't
    // render as the upstream default 'unknown'. Mple-sourced rows (different
    // course_id prefix) carry real lifecycle status from the API.
    training: (training?.results ?? []).map(t => ({
      name: t.course_name,
      kind: t.course_kind,
      status: (t.course_id ?? '').startsWith('sheet:') ? 'completed' : t.status,
      score: t.posteval_score,
      date: fmtDateOrDash(t.completed_at ?? t.assigned_at),
    })),
    // Wire-side keys: `best_3` / `worst_3` (top-3 picks from composition_v2).
    // Backend already caps at 3 — keep defensive `.slice(0,3)` + ?? [] in
    // case a future endpoint variant ships unbounded.
    // 2026-05-17 B41 — feedback quote dates now include year (was just
    // "15 May" — ambiguous across years; lifetime list spans multiple years).
    feedback_best: (r.quotes.best_3 ?? []).slice(0, 3).map(q => ({
      quote: q.feedback_comments ?? '(no comment)',
      request_id: q.request_id ?? '—',
      nps: q.nps,
      date: q.completed_at ? fmtDateOrDash(q.completed_at) : '—',
    })),
    feedback_worst: (r.quotes.worst_3 ?? []).slice(0, 3).map(q => ({
      quote: q.feedback_comments ?? '(no comment)',
      request_id: q.request_id ?? '—',
      nps: q.nps,
      date: q.completed_at ? fmtDateOrDash(q.completed_at) : '—',
    })),
    // Rejoin history (mig 107 person_link). Empty array when singleton. Per
    // Mohan's rule: shown only for grouped persons; singletons collapse to []
    // server-side and the sidebar section is omitted in render.
    prior_employments: (r.prior_employments ?? []).map(pe => ({
      specialist_id: pe.specialist_id,
      emp_id: pe.emp_id,
      doj: pe.doj,
      leaver_date: pe.leaver_date,
      hub_name: pe.hub_name,
      sub_function: pe.sub_function,
      employment_type: pe.employment_type,
      status: pe.status,
    })),
  }
}

function SidebarField({ k, v }: { k: string; v: string | number }) {
  // 2026-05-17 B40 — fix text overflow on long values (e.g. gmail addresses):
  //   - wider key col (82 -> 100px) fits "Personal email" / "Official email"
  //   - minWidth:0 on value col allows the flex/grid child to shrink below
  //     its intrinsic width (without it `overflowWrap` is a no-op)
  //   - overflowWrap:'anywhere' wraps long strings (emails, URLs) at any char
  return (
    <div style={{ display: 'grid', gridTemplateColumns: '100px 1fr', gap: 10, alignItems: 'flex-start' }}>
      <span className="ty-micro" style={{ color: 'var(--brand-text-soft)', letterSpacing: '.06em' }}>{k}</span>
      <div style={{ minWidth: 0 }}>
        <span style={{ font: '500 13px/1.4 var(--font)', color: 'var(--brand-text)', overflowWrap: 'anywhere', display: 'inline-block', maxWidth: '100%' }}>{v}</span>
      </div>
    </div>
  )
}

function IdentitySidebar({ p }: { p: Profile }) {
  // Photo with graceful fallback to initials on load error (token-based URLs
  // can expire). useState handles the runtime swap when the <img> 404s.
  const [photoFailed, setPhotoFailed] = useState(false)
  const hasPhoto = !!p.photo_url && !photoFailed && (p.photo_url.startsWith('data:') || p.photo_url.startsWith('http') || /^\/specialist-360\/v2\/identity\/photo\/file\/[0-9a-f]{32}\.(jpg|png)$/.test(p.photo_url))

  // F-005 2026-05-19: PII reveal flow for FieldSpecialist phone + personal email.
  // Backend ships only masked surrogates (last-4 / no email) by default;
  // operator clicks Reveal PII → POST /v1/specialist/{id}/reveal-pii per field →
  // audit.pii_access row written before value returned. revealed* are kept
  // in component state (per-tab); refresh re-masks.
  const [revealedPhone, setRevealedPhone] = useState<string | null>(null)
  const [revealedEmail, setRevealedEmail] = useState<string | null>(null)
  const [revealing, setRevealing] = useState(false)
  const [revealError, setRevealError] = useState<string | null>(null)
  const revealed = revealedPhone !== null || revealedEmail !== null
  async function revealOne(field: 'phone' | 'hmo_email'): Promise<string | null> {
    const r = await fetch(`/specialist-360/v1/specialist/${p.specialist_id}/reveal-pii`, {
      method: 'POST',
      credentials: 'same-origin',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ field, reason: 'E2 profile sidebar reveal' }),
    })
    if (r.status === 404) return null  // no value on file → silently mask
    if (!r.ok) throw new Error(`reveal-pii ${field} HTTP ${r.status}`)
    const body = await r.json() as { value: string }
    return body.value
  }
  async function onReveal() {
    if (revealing || revealed) return
    setRevealing(true); setRevealError(null)
    try {
      const [phone, email] = await Promise.all([revealOne('phone'), revealOne('hmo_email')])
      if (phone) setRevealedPhone(phone)
      if (email) setRevealedEmail(email)
    } catch (e) {
      setRevealError((e as Error)?.message ?? 'reveal failed')
    } finally {
      setRevealing(false)
    }
  }
  return (
    <div className="card" style={{ padding: 22, position: 'sticky', top: 128 }}>
      {p.is_hmo && (
        <div
          aria-label={`Hub Medical Officer for ${p.hub}`}
          style={{
            marginBottom: 14,
            padding: '10px 14px',
            background: 'var(--brand-orange)',
            color: '#fff',
            borderRadius: 10,
            textAlign: 'center',
            font: '700 12px/1.2 var(--font)',
            letterSpacing: '.10em',
            textTransform: 'uppercase',
            boxShadow: '0 2px 8px rgba(247,148,29,.25)',
          }}
        >
          HMO · {p.hub}
        </div>
      )}
      {hasPhoto ? (
        <img
          src={p.photo_url!}
          alt={`Photo of ${p.name}`}
          onError={() => setPhotoFailed(true)}
          style={{ width: 140, height: 140, borderRadius: 999, objectFit: 'cover', display: 'block', margin: '0 auto 16px', background: 'var(--brand-bg-soft)', boxShadow: 'inset 0 0 0 1px rgba(0,0,0,.06)' }}
        />
      ) : (
        <div
          style={{ width: 140, height: 140, borderRadius: 999, background: 'var(--brand-orange)', color: '#fff', display: 'grid', placeItems: 'center', font: '700 50px/1 var(--font)', margin: '0 auto 16px', boxShadow: 'inset 0 0 0 1px rgba(255,255,255,.18)' }}
          role="img"
          aria-label={`Avatar for ${p.name}`}
        >
          {p.initials}
        </div>
      )}
      <div style={{ textAlign: 'center', marginBottom: 12 }}>
        <div style={{ font: '700 18px/1.2 var(--font)', color: 'var(--brand-text)' }}>{p.name}</div>
        <div className="ty-mono" style={{ font: '500 12px var(--font-mono)', color: 'var(--brand-text-muted)', marginTop: 4 }}>
          <span style={{ color: 'var(--brand-text-soft)' }}>EMP</span> {p.emp_id}
          <span style={{ color: 'var(--brand-text-disabled)' }}> · </span>
          <span style={{ color: 'var(--brand-text-soft)' }}>specialist</span> {p.specialist_id}
        </div>
        <div className="hstack" style={{ justifyContent: 'center', gap: 6, marginTop: 10 }}>
          {p.stripe !== '—' && <span className="chip chip--outline">{p.stripe}</span>}
          {p.status === 'active'
            ? <span className="chip chip--green chip--dot" aria-label="Status: Active">ACTIVE</span>
            : <span className="chip chip--red chip--dot" aria-label="Status: Exited">EXITED</span>}
        </div>
      </div>
      <div className="divider" style={{ margin: '16px 0' }} />
      <div style={{ display: 'flex', flexDirection: 'column', gap: 10 }}>
        <SidebarField k="Hub"      v={p.hub} />
        <SidebarField k="City"     v={p.city} />
        <SidebarField k="Shift"    v={p.shift} />
        <SidebarField k="DOJ"      v={p.doj === '—' ? '—' : `${p.doj} · ${p.tenure}`} />
        {/* DOB removed 2026-05-17 — Snowflake STAGING redacts at source;
            no HR feed yet, so the field always renders '—'. Re-add when
            Darwinbox HR sync lands (Phase 5) or a sheet adapter is wired. */}
        {/* F-005 2026-05-19: phone + personal email masked by default;
            Reveal PII button below unmasks via audit-logged POST. */}
        <SidebarField k="Phone"    v={revealedPhone ?? p.phone_last4} />
        <SidebarField k="HMO"      v={p.hmo_name} />
        <SidebarField k="Personal email" v={revealedEmail ?? (revealed ? 'not on file' : '(hidden — click Reveal PII)')} />
        {/* Official @ops.example.org email — no source yet. F-020 2026-05-19:
            literal '——' read as broken; show explicit empty-state label.
            Re-wire to live source when HR/Workspace feed fills specialist.master.official_email. */}
        <SidebarField k="Official email" v="not yet sourced" />
      </div>
      {!revealed && (
        <div style={{ marginTop: 14 }}>
          {/* 2026-07-23 wait-UX (handoff §8.4-A): ButtonBusy keeps the idle
              label mounted (invisible) so the button width never jumps, shows
              spinner + "Revealing…" + aria-busy mid-flight, and restores on
              error — revealError below surfaces the failure. */}
          <ButtonBusy
            onClick={onReveal}
            busy={revealing}
            busyLabel="Revealing…"
            className="btn btn--ghost btn--sm"
            title="Reveal FieldSpecialist phone + personal email — recorded in audit log"
            aria-label="Reveal FieldSpecialist PII — audit logged"
            style={{
              width: '100%',
              borderStyle: 'dashed',
              borderColor: 'var(--brand-orange-deep, #B86A00)',
              color: 'var(--brand-orange-deep, #B86A00)',
              justifyContent: 'center',
            }}
          >
            <Icon name="eye" size={13} aria-hidden="true" /> Reveal PII
            <span className="ty-caption" style={{ color: 'var(--brand-text-disabled)', marginLeft: 4 }}>· audit-logged</span>
          </ButtonBusy>
          {revealError && (
            <div className="ty-caption" style={{ marginTop: 6, color: 'var(--sla-red)' }}>{revealError}</div>
          )}
        </div>
      )}
      {p.prior_employments.length > 0 && (
        <>
          <div className="divider" style={{ margin: '18px 0 12px' }} />
          <div style={{ font: '700 11px var(--font)', color: 'var(--brand-text-muted)', letterSpacing: '.08em', textTransform: 'uppercase', marginBottom: 10 }}>
            Earlier employments
            <span className="ty-mono" style={{ marginLeft: 8, color: 'var(--brand-text-soft)', fontWeight: 500 }}>· {p.prior_employments.length}</span>
          </div>
          <div style={{ display: 'flex', flexDirection: 'column', gap: 10 }}>
            {p.prior_employments.map(pe => {
              const fmt = (iso: string | null) => iso ? fmtIST(iso) : null
              const dojF = fmt(pe.doj)
              const leftF = fmt(pe.leaver_date) ?? 'present'
              return (
                <div key={pe.specialist_id} style={{ padding: '8px 10px', background: 'var(--brand-bg-soft)', borderRadius: 8, fontSize: 12, lineHeight: 1.4 }}>
                  <div className="ty-mono" style={{ font: '600 11px var(--font-mono)', color: 'var(--brand-text-muted)', marginBottom: 2 }}>
                    specialist {pe.specialist_id}{pe.emp_id ? <span style={{ color: 'var(--brand-text-soft)' }}> · EMP {pe.emp_id}</span> : null}
                  </div>
                  <div style={{ color: 'var(--brand-text)' }}>{pe.hub_name ?? '—'}</div>
                  <div style={{ color: 'var(--brand-text-muted)' }}>
                    {pe.sub_function ?? '—'}{pe.employment_type ? ` · ${pe.employment_type}` : ''}
                  </div>
                  <div style={{ color: 'var(--brand-text-muted)' }}>
                    {dojF ?? '—'} → {leftF}
                  </div>
                </div>
              )
            })}
          </div>
        </>
      )}
    </div>
  )
}

function AgeBucketRow({ label, b }: { label: string; b: SpecialistAgeMixResponse['buckets'][number] | null }) {
  const draws  = b?.draws ?? 0
  const npsAvg = b?.nps_avg ?? null
  const vpp1k  = b?.vpp_per_1k ?? null
  return (
    <div style={{ display: 'grid', gridTemplateColumns: '110px 1fr 1fr 1fr', gap: 12, padding: '10px 18px', borderTop: '1px solid var(--brand-border-soft)', alignItems: 'baseline' }}>
      <span className="ty-micro" style={{ color: 'var(--brand-text-soft)', letterSpacing: '.06em' }}>{label}</span>
      <span style={{ font: '500 13px var(--font)', color: 'var(--brand-text)' }}>
        <strong style={{ font: '700 16px var(--font)' }}>{draws.toLocaleString('en-IN')}</strong>
        <span className="ty-caption" style={{ color: 'var(--brand-text-muted)', marginLeft: 4 }}>draws</span>
      </span>
      <span style={{ font: '500 13px var(--font)', color: npsAvg == null ? 'var(--brand-text-disabled)' : 'var(--brand-text)' }}>
        <strong style={{ font: '700 16px var(--font)' }}>{npsAvg != null ? npsAvg.toFixed(2) : '—'}</strong>
        <span className="ty-caption" style={{ color: 'var(--brand-text-muted)', marginLeft: 4 }}>avg NPS</span>
      </span>
      <span style={{ font: '500 13px var(--font)', color: vpp1k == null ? 'var(--brand-text-disabled)' : 'var(--brand-text)' }}>
        <strong style={{ font: '700 16px var(--font)' }}>{vpp1k != null ? vpp1k : '—'}</strong>
        <span className="ty-caption" style={{ color: 'var(--brand-text-muted)', marginLeft: 4 }}>VPP /1k</span>
      </span>
    </div>
  )
}

function ChipStrip({ p, ageMix, ageMixLoading = false, ageMixError = null, drawsLoading = false, specialistId }: {
  p: Profile
  ageMix: SpecialistAgeMixResponse | null
  /** 2026-07-23 wait-UX (handoff §8.4-B): age-mix fan-out resolves after the
      primary profile — while loading, bucket rows would show fake 0s and the
      header would say "loading…" forever on error. Skeleton until data/error. */
  ageMixLoading?: boolean
  ageMixError?: string | null
  /** true while the 90d age-mix fetch (draws chip source) is still in flight */
  drawsLoading?: boolean
  specialistId: number | null
}) {
  const buckets = new Map((ageMix?.buckets ?? []).map(b => [b.bucket, b]))
  const child  = buckets.get('child')  ?? null
  const adult  = buckets.get('adult')  ?? null
  const senior = buckets.get('senior') ?? null

  // ── Custom date-range override (Mohan 2026-05-20 v2) ────────────────────
  // Inline filter on this card, NOT a separate sibling card. When applied,
  // the "90d" row of each chip swaps to the custom-window value; the lifetime
  // row stays untouched. Reset returns to default 90d display.
  // Memory: feedback_extend_existing_surface_not_new_card.md
  const fmtIso = (d: Date) => d.toISOString().slice(0, 10) // ist-lint-exempt: non-display
  const todayIso = fmtIso(new Date())
  const ninetyAgoIso = fmtIso(new Date(Date.now() - 90 * 86400_000))
  const [pickerOpen, setPickerOpen] = useState(false)
  const [fromDate, setFromDate] = useState<string>(ninetyAgoIso)
  const [toDate, setToDate] = useState<string>(todayIso)
  const [customData, setCustomData] = useState<ProfileRangeResponse | null>(null)
  const [customLoading, setCustomLoading] = useState(false)
  const [customError, setCustomError] = useState<string | null>(null)

  async function applyCustom() {
    if (!specialistId || !fromDate || !toDate) return
    if (toDate < fromDate) { setCustomError('"To" must be on or after "from".'); return }
    setCustomLoading(true)
    setCustomError(null)
    try {
      const params = new URLSearchParams({ from: fromDate, to: toDate })
      const url = `/specialist-360/v2/specialist/${specialistId}/profile_range?${params.toString()}`
      const resp = await apiFetch<ProfileRangeResponse>(url)
      setCustomData(resp)
    } catch (e) {
      if (e instanceof AuthExpiredError) setCustomError('Session expired — sign in again, then retry.')
      else setCustomError(String((e as Error)?.message ?? e))
      setCustomData(null)
    } finally {
      setCustomLoading(false)
    }
  }

  function resetCustom() {
    setCustomData(null)
    setCustomError(null)
    setPickerOpen(false)
  }

  // Build overridden chips when custom is active. Map by chip.key:
  //   nps    ← customData.metrics.nps_avg
  //   vpp    ← customData.metrics.vpp_per_1000
  //   draws  ← customData.metrics.collections
  //   ontime → '—' (custom range endpoint doesn't compute on-time; honest gap)
  const m = customData?.metrics
  const customLabel = customData
    ? `${customData.from} → ${customData.to} (${customData.days_in_window}d)`
    : '90d'
  const chipsView = p.chips.map(c => {
    if (!m) return c
    let k = c.k90
    if (c.key === 'nps')    k = m.nps_avg ?? '—'
    if (c.key === 'vpp')    k = m.vpp_per_1000 ?? '—'
    if (c.key === 'draws')  k = m.collections
    if (c.key === 'ontime') k = '—'  // not in range endpoint; surface honestly
    return { ...c, k90: k }
  })
  const subhead = customData
    ? `Custom ${customLabel} + lifetime · own distribution`
    : '90d + lifetime · own distribution'

  return (
    <section className="card" style={{ padding: 0, overflow: 'hidden' }}>
      <div style={{ padding: '14px 18px', borderBottom: '1px solid var(--brand-border-soft)', display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap' }}>
        <Icon name="activity" size={15} style={{ color: 'var(--brand-text-muted)' }} />
        <h3 className="ty-h2" style={{ margin: 0 }}>FieldSpecialist stats</h3>
        <span className="ty-caption">{subhead}</span>
        <div className="spacer" />
        {!pickerOpen && !customData && specialistId != null && (
          <button
            type="button"
            className="btn btn--ghost btn--sm"
            onClick={() => setPickerOpen(true)}
            style={{ font: '600 12px var(--font)', padding: '4px 10px' }}
          >
            <Icon name="calendar" size={12} /> Custom range…
          </button>
        )}
        {customData && (
          <button
            type="button"
            className="btn btn--ghost btn--sm"
            onClick={resetCustom}
            style={{ font: '600 12px var(--font)', padding: '4px 10px' }}
          >
            Reset to 90d
          </button>
        )}
      </div>

      {(pickerOpen || customData) && specialistId != null && (
        <div style={{ padding: '10px 18px', borderBottom: '1px solid var(--brand-border-soft)', background: 'var(--brand-bg-softer)', display: 'flex', alignItems: 'center', gap: 10, flexWrap: 'wrap' }}>
          <span className="ty-caption" style={{ color: 'var(--brand-text-soft)' }}>From</span>
          <input
            type="date"
            value={fromDate}
            max={toDate}
            onChange={e => setFromDate(e.target.value)}
            style={{ height: 26, padding: '0 8px', border: '1px solid var(--brand-border)', borderRadius: 6, font: '500 12px var(--font)' }}
          />
          <span className="ty-caption" style={{ color: 'var(--brand-text-soft)' }}>To</span>
          <input
            type="date"
            value={toDate}
            min={fromDate}
            max={todayIso}
            onChange={e => setToDate(e.target.value)}
            style={{ height: 26, padding: '0 8px', border: '1px solid var(--brand-border)', borderRadius: 6, font: '500 12px var(--font)' }}
          />
          <button
            type="button"
            className="btn btn--primary btn--sm"
            disabled={customLoading}
            onClick={applyCustom}
            style={{ font: '600 12px var(--font)', padding: '5px 14px' }}
          >
            {customLoading ? 'Loading…' : 'Apply'}
          </button>
          {!customData && (
            <button
              type="button"
              className="btn btn--ghost btn--sm"
              onClick={() => setPickerOpen(false)}
              style={{ font: '500 12px var(--font)', padding: '4px 10px' }}
            >
              Cancel
            </button>
          )}
          <span className="ty-caption" style={{ color: 'var(--brand-text-soft)', fontSize: 11 }}>
            Max 365 days. On-time % not available for custom windows.
          </span>
          {customError && (
            <span className="ty-caption" style={{ color: 'var(--sla-red)', fontSize: 11 }}>
              {customError}
            </span>
          )}
        </div>
      )}

      <div style={{ display: 'grid', gridTemplateColumns: 'repeat(4, 1fr)', borderTop: '1px solid var(--brand-border-soft)' }}>
        {chipsView.map((c, i) => (
          <div key={c.key} style={{ padding: '16px 18px', borderRight: i < chipsView.length - 1 ? '1px solid var(--brand-border-soft)' : 'none' }}>
            <div className="ty-micro" style={{ color: 'var(--brand-text-soft)' }}>{c.label}</div>
            {/* F-011 2026-05-19: trailing-unit span dropped — labels now carry
                the unit ("Avg NPS /5", "On-time %"). fmtChipValue still rounds
                when unit==='%' so 62.29 → 62. Big number stands alone. */}
            <div style={{ marginTop: 8, whiteSpace: 'nowrap', display: 'flex', alignItems: 'baseline', gap: 6 }}>
              {c.key === 'draws' && drawsLoading && !customData ? (
                /* 90d draws comes from the ageMix90d fan-out — skeleton in the
                   value slot (same 24px height) instead of a fake '—' flash. */
                <Skeleton width={56} height={24} style={{ display: 'inline-block' }} />
              ) : (
                <span style={{ font: '700 24px/1 var(--font)', color: c.k90 === '—' ? 'var(--brand-text-disabled)' : 'var(--brand-text)' }}>
                  {fmtChipValue(c.k90, c.unit)}
                </span>
              )}
              <span className="ty-caption" style={{ color: 'var(--brand-text-disabled)' }}>{customData ? 'custom' : '90d'}</span>
            </div>
            <div style={{ marginTop: 4, whiteSpace: 'nowrap', display: 'flex', alignItems: 'baseline', gap: 6 }}>
              <span style={{ font: '500 14px/1 var(--font)', color: 'var(--brand-text-soft)' }}>
                {fmtChipValue(c.lifetime, c.unit)}
              </span>
              <span className="ty-caption" style={{ color: 'var(--brand-text-disabled)' }}>lifetime</span>
            </div>
          </div>
        ))}
      </div>

      {customData && customData.feedback_comments.length > 0 && (
        <div style={{ padding: '12px 18px', borderTop: '1px solid var(--brand-border-soft)', background: 'var(--brand-bg-softer)' }}>
          <div className="ty-micro" style={{ color: 'var(--brand-text-soft)', letterSpacing: '.08em', marginBottom: 8 }}>
            RECENT COMMENTS IN WINDOW ({customData.feedback_comments.length})
          </div>
          <div style={{ display: 'flex', flexDirection: 'column', gap: 6 }}>
            {customData.feedback_comments.slice(0, 5).map((c, i) => (
              <div key={i} style={{ display: 'flex', gap: 8, alignItems: 'flex-start' }}>
                {c.nps != null && (
                  <span className="chip chip--outline" style={{ font: '600 10px var(--font-mono)', padding: '1px 6px', color: c.nps >= 4 ? 'var(--brand-green)' : 'var(--sla-red)', flexShrink: 0 }}>
                    NPS {c.nps}
                  </span>
                )}
                <span className="ty-caption" style={{ fontSize: 11, color: 'var(--brand-text-soft)', flexShrink: 0, minWidth: 80 }}>
                  {fmtDateOrDash(c.completed_at)}
                </span>
                <span style={{ font: '500 12px/1.4 var(--font)', color: 'var(--brand-text)' }}>
                  {c.comment ?? '—'}
                </span>
              </div>
            ))}
          </div>
        </div>
      )}
      {p.sparse && (
        <div style={{ padding: '12px 18px', background: 'var(--brand-bg-softer)', borderTop: '1px solid var(--brand-border-soft)', display: 'flex', gap: 8, alignItems: 'center' }}>
          <Icon name="info" size={13} style={{ color: 'var(--brand-text-soft)' }} />
          <span className="ty-caption" style={{ fontStyle: 'italic', color: 'var(--brand-text-muted)' }}>
            This FieldSpecialist has fewer than 10 completed orders in the 90-day window — percentiles not computed.
          </span>
        </div>
      )}
      {/* 2026-05-17 B43 — 3-bucket patient-age breakdown sourced directly from
          Snowflake SPECIALIST_SCORECARD (raw, distinct request_id) via the new
          /age-mix endpoint. Bypasses the broken mat-view path that was 99.7%
          incomplete for E592. Buckets: child<12 · adult 12-60 · senior>60.
          NPS + VPP/1k per bucket surfaces age-segment performance differences.
          2026-06-23: relabeled VPP column to clarify it's per-age-segment, not
          the headline VPP metric (which reads vpp_painful_per_1000 above). */}
      <div style={{ padding: '10px 18px 4px', borderTop: '1px solid var(--brand-border-soft)', background: 'var(--brand-bg-softer)' }}>
        <span className="ty-micro" style={{ color: 'var(--brand-text-soft)', letterSpacing: '.08em' }}>
          PATIENT-AGE BREAKDOWN · lifetime (per age segment){ageMixLoading && ' · loading…'}
        </span>
      </div>
      {ageMixLoading ? (
        /* 3 bucket rows at ~37px each — reserve the same height so the card
           doesn't jump when the age-mix fetch lands. */
        <div style={{ padding: '10px 18px 14px' }}>
          <SkeletonRows count={3} height={37} gap={4} />
        </div>
      ) : ageMixError ? (
        <div style={{ padding: '10px 18px 14px' }}>
          <span className="ty-caption" style={{ color: 'var(--brand-text-disabled)', fontStyle: 'italic' }}>
            Age breakdown unavailable — {ageMixError}
          </span>
        </div>
      ) : (
        <>
          <AgeBucketRow label="Pediatric (<12)"  b={child} />
          <AgeBucketRow label="Adult (12–60)"    b={adult} />
          <AgeBucketRow label="Geriatric (>60)"  b={senior} />
        </>
      )}
    </section>
  )
}

function ViolationsSection({ violations, loading = false, error = null, onRetry }: {
  violations: Profile['violations']
  /** 2026-07-23 wait-UX (handoff §8.4-B): parent profile resolves before the
      violations fan-out; while the child fetch is in flight `violations` is []
      and would falsely render "No violations on record" — show skeleton until
      data OR error arrives. */
  loading?: boolean
  error?: string | null
  onRetry?: () => void
}) {
  return (
    <section className="card" style={{ padding: 0, overflow: 'hidden' }}>
      <div style={{ padding: '14px 18px', borderBottom: '1px solid var(--brand-border-soft)', display: 'flex', alignItems: 'center', gap: 8 }}>
        <Icon name="alert-triangle" size={15} style={{ color: 'var(--brand-text-muted)' }} aria-hidden="true" />
        <h3 className="ty-h2" style={{ margin: 0 }}>Violations</h3>
        <span className="ty-caption">{loading ? 'loading…' : `${violations.length} total · scrollable`}</span>
        <div className="spacer" />
        {/* 2026-05-17 — dropped "click row → draw drill-down" tagline; penalties
            are shift-level (no request_id) so the row click never went anywhere.
            If a real penalty ever ships a request_id, re-add row-click handler
            via the existing hasRid branch in the rows below. */}
      </div>
      {loading ? (
        /* Rows are ~41px each (12px pad + 13px line); 3 skeleton bars reserve
           the same block so the section doesn't jump when data lands. */
        <div style={{ padding: 18 }}>
          <SkeletonRows count={3} height={41} />
        </div>
      ) : error ? (
        <div style={{ padding: 18 }}>
          <ErrorBanner message="Couldn't load violations" detail={error} onRetry={onRetry} />
        </div>
      ) : violations.length === 0 ? (
        <div style={{ padding: 18 }}>
          <EmptyState icon="shield-check" title="No violations on record" hint="This FieldSpecialist has a clean record. Nice." size="compact" />
        </div>
      ) : (
        <>
          <div style={{ display: 'grid', gridTemplateColumns: '80px 1fr 140px 110px 60px', gap: 12, padding: '10px 18px', background: 'var(--brand-bg-softer)', font: '600 10px var(--font)', letterSpacing: '.08em', textTransform: 'uppercase', color: 'var(--brand-text-soft)' }}>
            <span>Date</span><span>Reason</span><span>Category</span><span>Issue</span><span style={{ textAlign: 'right' }}>Δ</span>
          </div>
          {/* 2026-05-17 B41 — scrollable region; cap height so the rest of the
              page stays usable on tall violation lists. */}
          <div style={{ maxHeight: 480, overflowY: 'auto' }}>
          {violations.map((v, i) => {
            const hasRid = !!v.request_id && v.request_id !== '—'
            const open = () => { if (hasRid) { window.location.hash = `e3:${v.request_id}` } }
            return (
              <div
                key={i}
                role={hasRid ? 'button' : undefined}
                tabIndex={hasRid ? 0 : undefined}
                onClick={hasRid ? open : undefined}
                onKeyDown={hasRid ? (e) => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); open() } } : undefined}
                aria-label={hasRid
                  ? `${v.reason} on ${v.date} — ${v.category}, ${v.issue}, ${v.points} points — open draw ${v.request_id}`
                  : `${v.reason} on ${v.date} — ${v.category}, ${v.issue}, ${v.points} points`}
                style={{ display: 'grid', gridTemplateColumns: '80px 1fr 140px 110px 60px', gap: 12, alignItems: 'center', padding: '12px 18px', borderTop: '1px solid var(--brand-border-soft)', cursor: hasRid ? 'pointer' : 'default' }}
              >
                <span className="ty-caption tnum" style={{ color: 'var(--brand-text-muted)' }}>{v.date}</span>
                <span className="ty-body" style={{ fontSize: 13, fontWeight: 500 }}>{v.reason}</span>
                <span className="ty-caption" style={{ fontWeight: 600 }}>{v.category}</span>
                <span className={`chip ${v.issue === 'fatal' ? 'chip--red' : v.issue === 'major' ? 'chip--amber' : 'chip--outline'}`}>{v.issue}</span>
                <span className="ty-mono tnum" style={{ font: '700 13px var(--font-mono)', color: 'var(--sla-red)', textAlign: 'right' }}>{v.points}</span>
              </div>
            )
          })}
          </div>
        </>
      )}
    </section>
  )
}

function TrainingSection({ training, resolution = 'resolved', loading = false, error = null, onRetry }: {
  training: Profile['training']
  /** spec 215 Phase 1 (2026-08-14) — why the list is empty.
      An empty list previously meant "no training", "we could not resolve this
      person", and "the lookup failed" all at once, and this section rendered
      "No training records yet" for all three. Measured: ~1 in 4 learners with
      real training do not resolve, so that message was wrong on roughly a
      quarter of pages — read by an associate deciding whether a complaint is a
      training gap. Undefined from an older backend means 'resolved'. */
  resolution?: TrainingResolution
  /** 2026-07-23 wait-UX (handoff §8.4-B): while the training fan-out is still
      in flight `training` is [] and would falsely render "No training records
      yet" — show skeleton until data OR error arrives. */
  loading?: boolean
  error?: string | null
  onRetry?: () => void
}) {
  // 2026-05-17 B41 — any certification or recertification course is a
  // mandatory milestone (vs routine refreshers). Tag with a purple pill so
  // these stand out in the scrollable list. Regex matches "Certification",
  // "Recertification", "Annual Recertification", "Re-Certification", etc.
  const isCertification = (name: string) => /\bre?-?\s*certif/i.test(name)
  return (
    <section className="card" style={{ padding: 0, overflow: 'hidden' }}>
      <div style={{ padding: '14px 18px', borderBottom: '1px solid var(--brand-border-soft)', display: 'flex', alignItems: 'center', gap: 8 }}>
        <Icon name="list-checks" size={15} style={{ color: 'var(--brand-text-muted)' }} aria-hidden="true" />
        <h3 className="ty-h2" style={{ margin: 0 }}>Training</h3>
        <span className="ty-caption">{loading ? 'loading…' : `${training.length} total · scrollable`}</span>
      </div>
      {loading ? (
        /* Rows are ~41px each; 3 skeleton bars reserve the same block so the
           section doesn't jump when data lands. */
        <div style={{ padding: 18 }}>
          <SkeletonRows count={3} height={41} />
        </div>
      ) : error ? (
        <div style={{ padding: 18 }}>
          <ErrorBanner message="Couldn't load training records" detail={error} onRetry={onRetry} />
        </div>
      ) : training.length === 0 && resolution === 'not_resolved' ? (
        /* spec 215: says which kind of missing this is. NOT "no training" —
           we could not link this person to a learner record, so their training
           (if any) cannot be attributed. Saying nothing would be read as "did
           no training", which is the failure this state exists to prevent. */
        <div style={{ padding: 18 }}>
          <EmptyState
            /* alert-octagon, not link-2-off — the latter is not in Icon.tsx and
               rendered as an empty circle in prod (caught on 2256, 2026-08-14).
               Distinct from the alert-triangle used by the service-error state
               below, matching the vendored auteur pack's warn mark. */
            icon="alert-octagon"
            title="Not matched to a TrainingAcademy learner"
            hint="No learner record resolves to this FieldSpecialist id, so their training cannot be shown. This is not the same as having no training — they may have completed courses we cannot attribute until the records are linked."
            size="compact"
          />
        </div>
      ) : training.length === 0 && resolution === 'lookup_failed' ? (
        /* spec 215: the training service did not answer. Standing is unknown —
           distinct from both "no training" and "not matched". */
        <div style={{ padding: 18 }}>
          <EmptyState
            icon="alert-triangle"
            title="Training service did not answer"
            hint="Their standing is unknown right now. This says nothing about their training — the request failed, not the record."
            size="compact"
          />
          {onRetry && (
            <div style={{ marginTop: 10 }}>
              <button className="btn btn-sm" onClick={onRetry}>Retry</button>
            </div>
          )}
        </div>
      ) : training.length === 0 ? (
        <div style={{ padding: 18 }}>
          <EmptyState icon="list-checks" title="No training records yet" hint="When Mple syncs course completions, they will appear here." size="compact" />
        </div>
      ) : (
        <>
          <div style={{ display: 'grid', gridTemplateColumns: '1fr 90px 120px 80px 90px', gap: 12, padding: '10px 18px', background: 'var(--brand-bg-softer)', font: '600 10px var(--font)', letterSpacing: '.08em', textTransform: 'uppercase', color: 'var(--brand-text-soft)' }}>
            <span>Course</span><span>Kind</span><span>Status</span><span style={{ textAlign: 'right' }}>Score</span><span style={{ textAlign: 'right' }}>When</span>
          </div>
          {/* Scrollable region — caps height so the page stays usable. */}
          <div style={{ maxHeight: 480, overflowY: 'auto' }}>
          {training.map((t, i) => (
            <div key={i} style={{ display: 'grid', gridTemplateColumns: '1fr 90px 120px 80px 90px', gap: 12, alignItems: 'center', padding: '12px 18px', borderTop: '1px solid var(--brand-border-soft)' }}>
              <span className="ty-body" style={{ fontSize: 13, fontWeight: 500, display: 'inline-flex', alignItems: 'center', gap: 8, flexWrap: 'wrap' }}>
                {t.name}
                {isCertification(t.name) && (
                  <span
                    aria-label="Mandatory certification milestone"
                    style={{
                      padding: '2px 8px',
                      borderRadius: 999,
                      background: 'var(--brand-purple, #7C3AED)',
                      color: '#fff',
                      font: '700 9px var(--font)',
                      letterSpacing: '.10em',
                      textTransform: 'uppercase',
                      whiteSpace: 'nowrap',
                    }}
                  >
                    Certification
                  </span>
                )}
              </span>
              {/* 2026-05-17 B41 — kind value rendered as "certification" for
                  certification/recertification courses (raw value on
                  training.event.course_kind is still "refresher" from Mple
                  sync; backfill would consolidate). */}
              <span className="ty-caption">{isCertification(t.name) ? 'certification' : t.kind}</span>
              <span className={`chip ${t.status === 'completed' ? 'chip--green chip--dot' : t.status === 'overdue' ? 'chip--red chip--dot' : 'chip--amber chip--dot'}`}>{t.status}</span>
              <span className="ty-mono tnum" style={{ font: '600 13px var(--font-mono)', textAlign: 'right', color: t.score == null ? 'var(--brand-text-disabled)' : 'var(--brand-text)' }}>{t.score ?? '—'}</span>
              <span className="ty-caption tnum" style={{ textAlign: 'right', color: 'var(--brand-text-muted)' }}>{t.date}</span>
            </div>
          ))}
          </div>
        </>
      )}
    </section>
  )
}

function FeedbackColumn({ kind, quotes }: { kind: 'best' | 'worst'; quotes: { quote: string; request_id: string; nps: number; date: string }[] }) {
  const isBest = kind === 'best'
  const accent = isBest ? 'var(--brand-green)' : 'var(--sla-red)'
  return (
    <div>
      <div className="hstack" style={{ gap: 8, marginBottom: 8 }}>
        <span style={{ width: 8, height: 8, borderRadius: 999, background: accent }} aria-hidden="true" />
        <span className="ty-micro" style={{ color: isBest ? 'var(--brand-green-deep)' : 'var(--sla-red)' }}>{isBest ? 'BEST 3' : 'WORST 3'}</span>
      </div>
      {quotes.length === 0 ? (
        <EmptyState
          icon="message-square"
          title={isBest ? 'No top reviews yet' : 'No detractor reviews'}
          hint={isBest ? 'Reviews of NPS 4 / 5 will appear here as customers submit them.' : 'No NPS-2 detractors in this window.'}
          size="compact"
        />
      ) : (
        <div style={{ display: 'flex', flexDirection: 'column', gap: 8 }}>
          {quotes.map((q, i) => (
            // Click → open the request's draw-detail page (E3). request_id
            // is alphanumeric (e.g. BLR1007556) so it passes through the
            // hash routing unchanged.
            <a
              key={i}
              href={`#e3:${q.request_id}`}
              aria-label={`${isBest ? 'Best' : 'Worst'} review, NPS ${q.nps} of 5, dated ${q.date} — open draw ${q.request_id}`}
              style={{ padding: '10px 12px 10px 14px', borderLeft: `3px solid ${accent}`, background: 'var(--brand-bg-softer)', borderRadius: '0 8px 8px 0', textDecoration: 'none', color: 'inherit', display: 'block' }}
            >
              <div style={{ font: 'italic 400 13px/1.5 var(--font)', color: 'var(--brand-text)' }}>"{q.quote}"</div>
              <div className="hstack" style={{ marginTop: 6, gap: 10 }}>
                <span className="ty-mono tnum" style={{ font: '600 11px var(--font-mono)', color: 'var(--brand-text-muted)' }}>{q.request_id}</span>
                <span className="ty-caption" style={{ color: 'var(--brand-text-soft)' }}>{q.date}</span>
                <div className="spacer" />
                <span style={{ font: '700 12px var(--font)', color: q.nps <= 2 ? 'var(--sla-red)' : 'var(--brand-green-deep)' }}>NPS {q.nps}/5</span>
              </div>
            </a>
          ))}
        </div>
      )}
    </div>
  )
}

/* ── §10 · Peer percentile + prior CAPAs (2026-05-19) ─────────────── */
// Two-card section matching the user's E2 §10 mockup. Sources existing
// specialist-360 case_page_consumers endpoints (peer-percentile, prior-capas).

interface PeerPercentileResp {
  specialist_id: number
  city_code: string | null
  cohort_size: number
  window_days: number
  metrics: {
    rolling_nps: number | null
    late_arrivals_30d: number | null
    penalty_events_30d: number | null
  }
  percentiles: {
    nps_pctile: number | null
    late_pctile: number | null
    pen_pctile: number | null
  }
  refreshed_at: string | null
}

interface PriorCapaRow {
  capa_id: string
  status: string
  issued_at: string | null
  summary: string
  capa_subcategory: string | null
  is_fatal: boolean | null
  capa_severity: string | null
}
interface PriorCapasResp { specialist_id: number; count: number; results: PriorCapaRow[] }

// Render one labeled horizontal bar. `pctile` is 0..1 from the MV; higher
// is "more like the worst" for late/penalty (lower = better, like the
// user's mockup with red bars showing the metric badness). nps is the
// opposite — higher pctile = better; we invert visually so all three
// bars share the same "long bar = worse" mental model.
function PercentileBar({ label, sublabel, pctile, kind }: {
  label: string
  sublabel?: string
  pctile: number | null
  // 'lower-better' (late, penalty, NPS-2 rate) → bar grows with pctile
  // 'higher-better' (NPS, on-time) → bar grows with 1-pctile (so red still = worse)
  kind: 'lower-better' | 'higher-better'
}) {
  if (pctile == null) {
    return (
      <div style={{ marginTop: 10 }}>
        <div className="hstack" style={{ justifyContent: 'space-between' }}>
          <span className="ty-caption">{label}{sublabel ? ` · ${sublabel}` : ''}</span>
          <span className="ty-caption" style={{ color: 'var(--brand-text-disabled)' }}>—</span>
        </div>
        <div style={{ height: 6, marginTop: 4, borderRadius: 3, background: 'var(--brand-bg-soft, rgba(0,0,0,.05))' }} />
      </div>
    )
  }
  const badness = kind === 'lower-better' ? pctile : 1 - pctile
  const width = `${Math.round(Math.max(0, Math.min(1, badness)) * 100)}%`
  const color = badness >= 0.66 ? 'var(--sla-red, #DC2626)'
              : badness >= 0.33 ? 'var(--brand-amber, #B45309)'
                                 : 'var(--brand-green-deep, #047857)'
  return (
    <div style={{ marginTop: 10 }}>
      <div className="hstack" style={{ justifyContent: 'space-between' }}>
        <span className="ty-caption">{label}{sublabel ? ` · ${sublabel}` : ''}</span>
        <span className="ty-caption tnum" style={{ color }}>{Math.round(pctile * 100)}%</span>
      </div>
      <div style={{ height: 6, marginTop: 4, borderRadius: 3, background: 'var(--brand-bg-soft, rgba(0,0,0,.05))', overflow: 'hidden' }}>
        <div style={{ width, height: '100%', background: color, borderRadius: 3 }} />
      </div>
    </div>
  )
}

function PeerPercentileAndCapasCard({ specialistId, profileName }: { specialistId: number; profileName?: string }) {
  const peerUrl  = `/specialist-360/v1/specialist/${specialistId}/peer-percentile`
  const capasUrl = `/specialist-360/v1/specialist/${specialistId}/prior-capas?page_size=8`
  const { data: peer, loading: peerLoading, error: peerError } = useApi<PeerPercentileResp>(peerUrl)
  const { data: capas, loading: capasLoading } = useApi<PriorCapasResp>(capasUrl)

  const cityCode = peer?.city_code ?? '—'
  const cohort   = peer?.cohort_size ?? 0
  const windowD  = peer?.window_days ?? 30

  return (
    <section className="card" style={{ padding: 0, overflow: 'hidden' }}>
      <div style={{ padding: '14px 18px', borderBottom: '1px solid var(--brand-border-soft)', display: 'flex', alignItems: 'center', gap: 8 }}>
        <Icon name="bar-chart-2" size={15} style={{ color: 'var(--brand-text-muted)' }} aria-hidden="true" />
        <h3 className="ty-h2" style={{ margin: 0 }}>Peer percentile</h3>
        <span className="ty-caption" style={{ color: 'var(--brand-text-soft)' }}>
          {profileName ?? `E-${specialistId}`}
        </span>
        <div className="spacer" style={{ flex: 1 }} />
        <span className="ty-caption tnum" style={{ color: 'var(--brand-text-disabled)' }}>
          {cityCode} cohort · {cohort} peers · {windowD}d
        </span>
      </div>
      <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: 16, padding: 18 }}>
        {/* Left: percentile bars */}
        <div>
          <div className="field-label">Peer percentile · {cityCode} hub ({windowD}d)</div>
          {peerLoading && !peer && <SkeletonRows count={3} height={32} />}
          {peerError && !peer && (
            <div className="ty-caption" style={{ color: 'var(--brand-text-disabled)', fontStyle: 'italic', marginTop: 8 }}>
              FieldSpecialist absent from the {windowD}d cohort (inactive or no activity).
            </div>
          )}
          {peer && (
            <>
              <PercentileBar
                label="NPS rolling avg"
                sublabel={`${peer.metrics.rolling_nps?.toFixed(1) ?? '—'}/5`}
                pctile={peer.percentiles.nps_pctile}
                kind="higher-better"
              />
              <PercentileBar
                label="Late arrivals"
                sublabel={peer.metrics.late_arrivals_30d != null ? `${peer.metrics.late_arrivals_30d} in ${windowD}d` : undefined}
                pctile={peer.percentiles.late_pctile}
                kind="lower-better"
              />
              <PercentileBar
                label="Penalty events"
                sublabel={peer.metrics.penalty_events_30d != null ? `${peer.metrics.penalty_events_30d} in ${windowD}d` : undefined}
                pctile={peer.percentiles.pen_pctile}
                kind="lower-better"
              />
            </>
          )}
        </div>
        {/* Right: prior CAPAs */}
        <div>
          <div className="field-label">Prior CAPAs{capas ? ` · ${capas.count} total` : ''}</div>
          {capasLoading && !capas && <SkeletonRows count={2} height={32} />}
          {!capasLoading && capas && capas.results.length === 0 && (
            <div className="ty-caption" style={{ color: 'var(--brand-text-disabled)', fontStyle: 'italic', marginTop: 8 }}>
              No prior CAPAs on file.
            </div>
          )}
          {capas && capas.results.length > 0 && (
            <div style={{ display: 'flex', flexDirection: 'column', gap: 6, marginTop: 6, maxHeight: 220, overflowY: 'auto' }}>
              {capas.results.map(c => {
                const date = fmtIST(c.issued_at)
                const sev = c.capa_severity ?? (c.is_fatal ? 'FATAL' : null)
                const sevCls = c.is_fatal ? 'chip--red' :
                               sev === 'high' ? 'chip--red' :
                               sev === 'mid' ? 'chip--amber' :
                                                'chip--outline'
                return (
                  <div key={c.capa_id} className="hstack" style={{ gap: 8, padding: '6px 0', borderBottom: '1px dashed var(--brand-border)', alignItems: 'flex-start' }}>
                    <span style={{ font: '600 11px var(--font-mono)', color: 'var(--brand-text-muted)', minWidth: 84 }}>
                      {c.capa_id}
                    </span>
                    <div style={{ flex: 1, minWidth: 0 }}>
                      <div className="hstack" style={{ gap: 6, alignItems: 'center', flexWrap: 'wrap' }}>
                        <span className={`chip ${c.status === 'closed' ? 'chip--outline' : 'chip--amber'}`} style={{ height: 18, fontSize: 10 }}>
                          {c.status}
                        </span>
                        {sev && (
                          <span className={`chip ${sevCls}`} style={{ height: 18, fontSize: 10 }}>{sev}</span>
                        )}
                        <span className="ty-caption tnum" style={{ color: 'var(--brand-text-disabled)' }}>{date}</span>
                      </div>
                      <div style={{ font: '500 12px/1.4 var(--font)', color: 'var(--brand-text)', marginTop: 2 }}>
                        {c.summary || <em style={{ color: 'var(--brand-text-disabled)' }}>—</em>}
                        {c.capa_subcategory && (
                          <span style={{ color: 'var(--brand-text-muted)' }}> · {c.capa_subcategory}</span>
                        )}
                      </div>
                    </div>
                  </div>
                )
              })}
            </div>
          )}
        </div>
      </div>
    </section>
  )
}

/**
 * Custom date-range card (Mohan 2026-05-20).
 *
 * Lets the operator pick any window up to 365 days and see this FieldSpecialist's
 * collections / VPP / MP / NPS / voc-complaint count for that exact period,
 * plus the most-recent NPS comments. Live aggregate on
 * /v2/specialist/{id}/profile_range — no mat-view shortcut.
 *
 * Default to last 90d so first paint matches the page's existing 90d framing,
 * but the operator can pick a tighter or longer window and re-fetch.
 */
interface ProfileRangeResponse {
  specialist_id: number
  from: string
  to: string
  days_in_window: number
  identity: {
    emp_id: string | null
    name: string | null
    hub_name: string | null
    city_code: string | null
    status: string | null
    doj: string | null
  }
  metrics: {
    collections: number
    vpp_painful_count: number
    vpp_per_1000: number | null
    mp_count: number
    mp_per_1000: number | null
    nps_surveys: number
    nps_avg: number | null
    voc_complaints_count: number
  }
  feedback_comments: Array<{
    completed_at: string | null
    nps: number | null
    comment: string | null
  }>
}

// CustomDateRangeCard + RangeMetric removed 2026-05-20 (v2).
// Functionality lifted INTO ChipStrip header as inline filter — see
// feedback_extend_existing_surface_not_new_card.md.
// ProfileRangeResponse interface retained above for ChipStrip fetch typing.

// `chrome` mirrors E1Search: when this screen renders INSIDE V2Shell the v2 rail
// and topbar are already on the page, so mounting AppShell too produced a page
// with two navigations stacked — the v2 topbar (scope + data-as-of) above the
// entire v1 VoC nav (Quality, Capability, People, VOC Workbench, Audit).
// Shipped that way 2026-08-31: e1 and e2 were both moved inside V2Shell, but
// only E1Search got the prop that suppresses its own shell.
export function E2Profile({ specialistId, onBack, chrome = true }: { specialistId?: number; onBack?: () => void; chrome?: boolean }) {
  const url = specialistId ? `/specialist-360/v2/specialist/${specialistId}/profile` : null
  const trainingUrl   = specialistId ? `/specialist-360/v1/specialist/${specialistId}/training`              : null
  // 2026-05-17 B41 — page_size=500 ships the full violation history (worst-case
  // FieldSpecialist in prod has 82 violations; default 20 was clipping). Sidebar panel
  // scrolls.
  const violationsUrl = specialistId ? `/specialist-360/v1/specialist/${specialistId}/violations?page_size=500` : null
  // 2026-05-17 B43 — 3-bucket age mix (child<12 · adult 12-60 · senior>60),
  // SF-direct + 1h cache. Replaces the broken pediatric/geriatric mat-view
  // path that was 99.7% incomplete for E592.
  const ageMixUrl    = specialistId ? `/specialist-360/v1/specialist/${specialistId}/age-mix?window=lifetime` : null
  const ageMix90dUrl = specialistId ? `/specialist-360/v1/specialist/${specialistId}/age-mix?window=90d`      : null
  const { data: live, loading, error, retry } = useApi<SpecialistProfileResponse>(url)
  // 2026-07-23 wait-UX (handoff §8.4-B): secondary fan-out resolves after the
  // primary profile — pass loading/error/retry down so each section shows a
  // skeleton (or an honest error) instead of a false empty state / fake 0s.
  const { data: training, loading: trainingLoading, error: trainingError, retry: retryTraining }     = useApi<SpecialistTrainingResponse>(trainingUrl)
  const { data: violations, loading: violationsLoading, error: violationsError, retry: retryViolations } = useApi<SpecialistViolationsResponse>(violationsUrl)
  const { data: ageMix, loading: ageMixLoading, error: ageMixError }                                     = useApi<SpecialistAgeMixResponse>(ageMixUrl)
  const { data: ageMix90d, loading: ageMix90dLoading }                                                   = useApi<SpecialistAgeMixResponse>(ageMix90dUrl)

  // Pilot rule (Phase-2 fixture-rip): NEVER render fixture-shaped data. Only
  // render from `live`. If no specialistId provided, show empty. If loading, show
  // skeleton. If error, show banner + retry. If live, render real profile.
  const showNoSpecialist    = !specialistId
  // Spec 217 V2-EXIT entry CTA (C2b): the ONLY way into exit evidence is this
  // explicit second action on the record, shown to city heads and above. The
  // shell's role_label comes from the hierarchy position resolver; rbac_admin
  // (rank 20) sits above city_head (16) on the G-9 ladder. The server re-checks.
  const { tier } = useTier()
  const { shell: providedShell } = useV2Shell()
  // E2Profile renders WITHOUT the V2Shell provider since the 2026-08-31 unwrap
  // (original design). The exit-evidence gate needs identity.role_label from the
  // shell context, so fetch it directly when no provider is mounted — otherwise
  // city heads silently lose the ONLY entry into exit evidence (GLM review, MEDIUM).
  const [fetchedShell, setFetchedShell] = useState<ShellContext | null>(null)
  useEffect(() => {
    if (!providedShell && !fetchedShell) {
      loadShellContext().then(setFetchedShell).catch(() => { /* gate stays tier-only */ })
    }
  }, [providedShell, fetchedShell])
  const shell = providedShell ?? fetchedShell
  const canOpenExitEvidence = !!specialistId && (shell?.identity?.role_label === 'City head' || tier === 'rbac_admin')
  const showInitialLoad = !!specialistId && loading && !live
  const showError       = !!specialistId && !!error && !live
  const profile         = live ? liveToProfile(live, training, violations, ageMix, ageMix90d) : null

  // F-018 + F-009 2026-05-19: breadcrumbs dropped — the body card name is the
  // canonical identity anchor; repeating it in the topbar was the duplication
  // the audit flagged. Active nav chip + body hero are sufficient.
  const body = (
    <>
      <div style={{ padding: '14px 24px', background: '#fff', borderBottom: '1px solid var(--brand-border)', display: 'flex', alignItems: 'center', gap: 12, position: 'sticky', top: 56, zIndex: 5 }}>
        {onBack && (
          <button
            type="button"
            className="btn btn--ghost btn--sm"
            onClick={onBack}
            aria-label="Back to search"
          >
            <Icon name="arrow-left" size={13} aria-hidden="true" /> Back to search
          </button>
        )}
        <span style={{ color: 'var(--brand-text-disabled)' }} aria-hidden="true">·</span>
        {profile ? (
          <span className="ty-mono" style={{ font: '600 13px var(--font-mono)', color: 'var(--brand-text-muted)' }}>
            <span style={{ color: 'var(--brand-text-soft)', fontWeight: 500 }}>EMP</span> {profile.emp_id}
            <span style={{ color: 'var(--brand-text-disabled)' }}> · </span>
            <span style={{ color: 'var(--brand-text-soft)', fontWeight: 500 }}>specialist</span> {profile.specialist_id}
          </span>
        ) : (
          <span className="ty-mono" style={{ font: '600 13px var(--font-mono)', color: 'var(--brand-text-disabled)' }}>{specialistId ? `specialist ${specialistId}` : '—'}</span>
        )}
        <div className="spacer" />
        {canOpenExitEvidence && (
          <button
            type="button"
            className="btn btn--ghost btn--sm"
            onClick={() => { location.hash = exitHashFor(specialistId as number) }}
            title="Restricted view — access-logged with a purpose. City heads and above."
            aria-label="Open exit evidence — restricted, access-logged"
          >
            <Icon name="eye" size={13} aria-hidden="true" /> Open exit evidence…
          </button>
        )}
        {loading && <span className="chip chip--amber" style={{ height: 20 }} aria-live="polite">loading…</span>}
        {!loading && live && <span className="chip chip--green" style={{ height: 20 }} aria-label="Live data loaded">live</span>}
        {!loading && error && !live && <span className="chip chip--red" style={{ height: 20 }} aria-label="Live data failed">offline</span>}
      </div>

      <div style={{ padding: 24, maxWidth: 1240, margin: '0 auto' }}>
        {showNoSpecialist && (
          <EmptyState
            icon="user"
            title="No FieldSpecialist selected"
            hint="Open an FieldSpecialist from the leaderboard or search to view their profile here."
          />
        )}

        {showError && (
          <ErrorBanner
            size="full"
            message="Live FieldSpecialist profile unavailable"
            detail={error ?? undefined}
            onRetry={retry}
          />
        )}

        {showInitialLoad && (
          <div style={{ display: 'grid', gridTemplateColumns: '320px 1fr', gap: 24, alignItems: 'start' }}>
            <Skeleton height={420} />
            <div style={{ display: 'flex', flexDirection: 'column', gap: 18 }}>
              <Skeleton height={120} />
              <SkeletonRows count={3} height={56} />
              <SkeletonRows count={3} height={56} />
            </div>
          </div>
        )}

        {profile && (
          <div style={{ display: 'grid', gridTemplateColumns: '320px 1fr', gap: 24, alignItems: 'start' }}>
            <IdentitySidebar key={`${profile.specialist_id}:${profile.photo_url ?? ''}`} p={profile} />
            <div style={{ display: 'flex', flexDirection: 'column', gap: 18 }}>
              <ChipStrip
                p={profile}
                ageMix={ageMix ?? null}
                ageMixLoading={ageMixLoading && !ageMix}
                ageMixError={ageMixError}
                drawsLoading={ageMix90dLoading && !ageMix90d}
                specialistId={specialistId ?? null}
              />
              {/* 2026-05-19 — peer percentile lifted above feedback picks per
                  Mohan. Quantitative ranking is the framing anchor; qualitative
                  quotes that follow are easier to weight once you see whether
                  this FieldSpecialist sits at P57 or P95 within the hub cohort. */}
              {specialistId != null && (
                <PeerPercentileAndCapasCard specialistId={specialistId} profileName={profile.name} />
              )}
              <section className="card" style={{ padding: 0, overflow: 'hidden' }}>
                <div style={{ padding: '14px 18px', borderBottom: '1px solid var(--brand-border-soft)', display: 'flex', alignItems: 'center', gap: 8 }}>
                  <Icon name="message-square" size={15} style={{ color: 'var(--brand-text-muted)' }} aria-hidden="true" />
                  <h3 className="ty-h2" style={{ margin: 0 }}>Feedback picks</h3>
                  <span className="ty-caption">3 best · 3 worst · click quote → draw drill-down</span>
                </div>
                <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', padding: 18, gap: 14 }}>
                  <FeedbackColumn kind="best"  quotes={profile.feedback_best} />
                  <FeedbackColumn kind="worst" quotes={profile.feedback_worst} />
                </div>
              </section>
              <ViolationsSection
                violations={profile.violations}
                loading={violationsLoading && !violations}
                error={violationsError}
                onRetry={retryViolations}
              />
              <TrainingSection
                training={profile.training}
                /* spec 215: an older backend omits `resolution`; default to
                   'resolved' so behaviour is unchanged until it ships. */
                resolution={training?.resolution ?? 'resolved'}
                loading={trainingLoading && !training}
                error={trainingError}
                onRetry={retryTraining}
              />
            </div>
          </div>
        )}
      </div>
    </>
  )
  return chrome ? <AppShell active="specialist" dense>{body}</AppShell> : body
}
