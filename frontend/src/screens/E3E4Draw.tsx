/**
 * E3Draw — request-level draw detail page.
 *
 * Live-wired to `GET /voc-complaints/v1/voc/request/{request_id}/draw-detail`
 * (composer fan-out over journey + nps + specialist + patient + complaint count).
 *
 * Open by deep-link `#e3:{request_id}` — request_id is alphanumeric (city
 * prefix + numeric body, e.g. BLR1007556) so parseHash in App.tsx
 * preserves it as a string.
 */
import { Icon } from '../components/Icon'
import { AppShell } from '../components/AppShell'
import { useApi } from '../api/client'
import { ErrorBanner, EmptyState, SkeletonRows } from '../components/UXStates'
import { fmtIST } from '../lib/time'

interface DrawJourney {
  request_id: string
  specialist_id: number | null
  arrived_at: string | null
  arrival_delay_minutes: number | null
  draws_count: number | null
  status: string | null
  city_code: string | null
  slot_at: string | null
}
interface DrawNps {
  nps: number | null
  specialist_id: number | null
  specialist_name: string | null
  needle_prick_experience: string | null
  prick_count: string | null
  is_painful: boolean | null
  is_grooming_fail: boolean | null
  feedback_comments: string | null
  completed_at: string | null
}
interface DrawSpecialist {
  specialist_id: number
  emp_id: string | null
  name_canonical: string | null
  status: string | null
  hub_id: number | null
  mobile_number: string | null
  // 2026-05-17 — added by composer round 2.
  photo_url: string | null
  person_id: number | null
  rejoin_count: number | null
}
interface DrawPatient {
  patient_name: string | null
  patient_mobile_last4: string | null
  age_bucket: string | null
  city_code: string | null
  order_amount_inr: number | null
  test_count: number | null
  test_category_summary: string | null
  order_completed_at: string | null
}
interface DrawScorecard {
  vpp_pain_flag: boolean | null
  vpp_scale_value: number | null
  vpp_scale_answered: boolean | null
  vpp_hematoma_flag: boolean | null
  collection_type: number | null
  scheduled_at: string | null
  arrived_time: string | null
  latest_nps_comment_summary: Record<string, unknown> | null
}
interface DrawDetailResponse {
  request_id: string
  minutes_late: number | null
  journey: DrawJourney | null
  nps: DrawNps | null
  specialist: DrawSpecialist | null
  // Now ARRAY — multi-patient family bookings have N rows (mig 108).
  // Composer returns [] when no rows OR null when query failed (see degraded_panels).
  patient: DrawPatient[] | null
  scorecard: DrawScorecard | null
  voc_complaint_count: number
  voc_case_id: number | null
  meta: { degraded_panels: Record<string, string> | null }
}

function fmtTime(iso: string | null): string {
  return fmtIST(iso)
}

export function E3Draw({ requestId }: { requestId?: string } = {}) {
  // Hooks MUST fire unconditionally (react-hooks/rules-of-hooks).
  // Pass `null` when there's no request_id — useApi short-circuits to idle
  // state (data=null, loading=false, error=null) — see api/client.ts:181.
  // The no-request empty state then renders AFTER the hook call below.
  // Empty-string requestId is also treated as missing (falsy guard mirrors
  // useApi's `if (!url)` so "" doesn't slip through to an invalid fetch).
  const url = requestId
    ? `/voc-complaints/v1/voc/request/${encodeURIComponent(requestId)}/draw-detail`
    : null
  const { data, loading, error, retry } = useApi<DrawDetailResponse>(url)

  if (!requestId) {
    return (
      <AppShell active="specialist" breadcrumbs={['Draw detail']} dense>
        <div style={{ padding: 24, maxWidth: 720, margin: '0 auto' }}>
          <EmptyState
            icon="link"
            title="No request_id in URL"
            hint="Open a draw via #e3:{request_id} — most commonly from an E2 profile feedback row, a kanban card's request link, or a case page §request panel."
          />
        </div>
      </AppShell>
    )
  }

  if (loading) {
    return (
      <AppShell active="specialist" breadcrumbs={[`Draw ${requestId}`]} dense>
        <div style={{ padding: 24, maxWidth: 1100, margin: '0 auto' }}>
          <SkeletonRows count={4} height={64} />
        </div>
      </AppShell>
    )
  }

  if (error) {
    return (
      <AppShell active="specialist" breadcrumbs={[`Draw ${requestId}`]} dense>
        <div style={{ padding: 24, maxWidth: 720, margin: '0 auto' }}>
          <ErrorBanner
            size="full"
            message={`Could not load draw ${requestId}`}
            detail={error}
            onRetry={retry}
          />
        </div>
      </AppShell>
    )
  }

  if (!data) {
    return (
      <AppShell active="specialist" breadcrumbs={[`Draw ${requestId}`]} dense>
        <div style={{ padding: 24, maxWidth: 720, margin: '0 auto' }}>
          <EmptyState icon="inbox" title={`No data for ${requestId}`} />
        </div>
      </AppShell>
    )
  }

  const j = data.journey
  const n = data.nps
  const e = data.specialist
  // Multi-patient family bookings: composer returns an array (mig 108).
  // Iterated below to render every drawn patient (1 card each).
  const patients = data.patient ?? []
  const sc = data.scorecard
  const minutes_late = data.minutes_late
  const isLate = minutes_late != null && minutes_late > 0
  const isPainful = n?.is_painful === true
  const nps = n?.nps
  const npsMax = 5
  const isDetractor = nps != null && nps <= 3
  const specialistName = e?.name_canonical ?? n?.specialist_name ?? 'Unknown'
  const specialistInitials = specialistName
    .split(' ')
    .map(p => p[0])
    .filter(Boolean)
    .slice(0, 2)
    .join('')
    .toUpperCase() || '?'
  const degraded = data.meta?.degraded_panels

  return (
    <AppShell active="specialist" breadcrumbs={[specialistName, <strong key="draw" style={{ color: 'var(--brand-text)' }}>Draw {data.request_id}</strong>]} dense>
      <div style={{ padding: 24, maxWidth: 1100, margin: '0 auto' }}>
        {degraded && Object.keys(degraded).length > 0 && (
          <div style={{ marginBottom: 12, padding: '10px 14px', background: 'var(--brand-orange-15)', border: '1px solid var(--brand-orange-30)', borderRadius: 8, fontSize: 12 }}>
            <strong>Partial data:</strong> {Object.entries(degraded).map(([k, v]) => `${k} (${v})`).join(' · ')}
          </div>
        )}

        <div className="card" style={{ padding: 28, borderLeft: `4px solid ${isDetractor ? 'var(--sla-red)' : 'var(--brand-orange)'}`, marginBottom: 16 }}>
          {/* Top meta */}
          <div className="hstack" style={{ marginBottom: 18, gap: 12, flexWrap: 'wrap' }}>
            <span className="ty-micro" style={{ color: 'var(--brand-text-soft)' }}>Draw</span>
            <span className="ty-mono" style={{ font: '700 18px/1 var(--font-mono)', color: 'var(--brand-text)' }}>{data.request_id}</span>
            <button
              className="btn btn--ghost btn--sm"
              style={{ padding: '0 8px', height: 22 }}
              aria-label="Copy request_id"
              title="Copy request_id"
              onClick={() => navigator.clipboard?.writeText(data.request_id)}
            >
              <Icon name="copy" size={11} />
            </button>
            <div className="spacer" />
            {j?.slot_at && <span className="ty-caption">Scheduled <strong>{fmtTime(j.slot_at)}</strong></span>}
            {j?.arrived_at && <>
              <span style={{ color: 'var(--brand-text-disabled)' }}>·</span>
              <span className="ty-caption">
                Arrived {fmtTime(j.arrived_at)}
                {minutes_late != null && (
                  <span style={{ color: isLate ? 'var(--sla-red)' : 'var(--brand-green)', fontWeight: 600 }}>
                    {' '}({minutes_late > 0 ? '+' : ''}{minutes_late} min{isLate ? ' late' : ''})
                  </span>
                )}
              </span>
            </>}
          </div>

          {/* Headline grid */}
          <div style={{ display: 'grid', gridTemplateColumns: '180px 220px 1fr', gap: 24, alignItems: 'center', marginBottom: 20 }}>
            {/* NPS hero */}
            <div style={{ padding: '16px 22px', borderRadius: 12, background: isDetractor ? 'linear-gradient(180deg, #FDECEA 0%, #FACBC4 100%)' : 'var(--brand-bg-soft)', border: isDetractor ? '1px solid #F5B4AC' : '1px solid var(--brand-border)', display: 'flex', flexDirection: 'column', alignItems: 'center', gap: 4 }}>
              <div className="ty-micro" style={{ color: isDetractor ? 'var(--sla-red)' : 'var(--brand-text-soft)' }}>NPS</div>
              <div style={{ font: '700 48px/1 var(--font)', color: isDetractor ? 'var(--sla-red)' : 'var(--brand-text)', letterSpacing: '-0.04em' }}>
                {nps ?? '—'}<span style={{ font: '500 18px/1 var(--font)', opacity: 0.6 }}> / {npsMax}</span>
              </div>
              <div className="ty-caption" style={{ color: isDetractor ? 'var(--sla-red)' : 'var(--brand-text-soft)' }}>
                {nps == null ? 'not yet completed' : isDetractor ? 'detractor' : nps >= 4 ? 'promoter' : 'passive'}
              </div>
            </div>

            {/* VPP pill */}
            <div style={{ padding: '12px 16px', borderRadius: 12, background: isPainful ? '#FDECEA' : 'var(--brand-green-15)', border: `1px solid ${isPainful ? '#F5B4AC' : 'var(--brand-green-15)'}`, display: 'flex', flexDirection: 'column', gap: 6 }}>
              <div className="ty-micro" style={{ color: isPainful ? 'var(--sla-red)' : 'var(--brand-green-deep)' }}>VPP painful pricks</div>
              <div className="hstack" style={{ gap: 6, alignItems: 'center' }}>
                <span style={{ display: 'inline-flex', padding: '4px 10px', borderRadius: 999, background: isPainful ? 'var(--sla-red)' : 'var(--brand-green)', color: '#fff', font: '700 11px/1 var(--font)', letterSpacing: '.06em', textTransform: 'uppercase', gap: 4, alignItems: 'center' }}>
                  {isPainful
                    ? <><Icon name="alert-triangle" size={11} stroke={2.5} /> Painful</>
                    : n?.is_painful === false ? <><Icon name="check" size={11} stroke={2.5} /> OK</> : <>—</>}
                </span>
              </div>
              <div className="hstack" style={{ gap: 10, alignItems: 'baseline' }}>
                {n?.needle_prick_experience && <span className="ty-caption">scale <strong style={{ color: isPainful ? 'var(--sla-red)' : 'var(--brand-green-deep)' }}>{n.needle_prick_experience}</strong></span>}
                {n?.prick_count && <span className="ty-caption">pricks <strong style={{ color: 'var(--sla-red)' }}>{n.prick_count}</strong></span>}
                {j?.draws_count != null && <span className="ty-caption">draws <strong>{j.draws_count}</strong></span>}
              </div>
            </div>

            {/* FieldSpecialist */}
            <div>
              <div className="ty-micro" style={{ color: 'var(--brand-text-soft)' }}>FieldSpecialist</div>
              <div className="hstack" style={{ gap: 12, marginTop: 8 }}>
                <div className="avatar lg avatar--orange">{specialistInitials}</div>
                <div>
                  <div className="hstack" style={{ gap: 8, alignItems: 'center' }}>
                    <div style={{ font: '700 16px/1.2 var(--font)' }}>{specialistName}</div>
                    {(e?.rejoin_count ?? 1) > 1 && (
                      <span
                        className="chip"
                        title={`Same human as ${(e!.rejoin_count!) - 1} other specialist_id(s) — person_id ${e!.person_id}`}
                        style={{ background: 'var(--brand-orange)', color: '#fff', font: '600 10px var(--font)', padding: '2px 6px' }}
                      >
                        +{(e!.rejoin_count!) - 1} rejoin
                      </span>
                    )}
                  </div>
                  <div className="ty-mono tnum" style={{ font: '500 12px var(--font-mono)', marginTop: 4, color: 'var(--brand-text-muted)' }}>
                    {e?.emp_id ?? '—'} · E{e?.specialist_id ?? n?.specialist_id ?? '?'}
                  </div>
                  {e?.status && <div className="ty-caption" style={{ marginTop: 4 }}>{e.status}</div>}
                </div>
                <div className="spacer" />
                {(e?.specialist_id ?? n?.specialist_id) && (
                  <a
                    href={`#e2:${e?.specialist_id ?? n?.specialist_id}`}
                    className="btn btn--ghost btn--sm"
                    style={{ display: 'inline-flex', alignItems: 'center', gap: 4 }}
                  >
                    FieldSpecialist 360 <Icon name="arrow-right" size={12} />
                  </a>
                )}
              </div>
            </div>
          </div>

          {/* NPS comment */}
          {n?.feedback_comments && (
            <div style={{ padding: '14px 18px', borderLeft: '3px solid var(--brand-border)', background: 'var(--brand-bg-softer)', borderRadius: '0 8px 8px 0', marginBottom: 18 }}>
              <div className="ty-micro" style={{ color: 'var(--brand-text-soft)', marginBottom: 6 }}>NPS comment</div>
              <div style={{ font: 'italic 400 15px/1.6 var(--font)', color: 'var(--brand-text)' }}>"{n.feedback_comments}"</div>
            </div>
          )}

          {/* Scorecard panel — VPP scale + flags + collection_type */}
          {sc && (
            <div className="hstack" style={{ gap: 16, paddingTop: 14, paddingBottom: 14, borderTop: '1px solid var(--brand-border-soft)', flexWrap: 'wrap' }}>
              <div>
                <div className="ty-micro" style={{ color: 'var(--brand-text-soft)' }}>VPP scale</div>
                <div style={{ font: '600 14px/1 var(--font)', marginTop: 4, color: sc.vpp_pain_flag ? 'var(--sla-red)' : 'var(--brand-text)' }}>
                  {sc.vpp_scale_answered ? (sc.vpp_scale_value ?? '—') : 'not answered'}
                </div>
              </div>
              {sc.vpp_pain_flag != null && (
                <div>
                  <div className="ty-micro" style={{ color: 'var(--brand-text-soft)' }}>Pain</div>
                  <span className="chip" style={{ background: sc.vpp_pain_flag ? 'var(--sla-red)' : 'var(--brand-green)', color: '#fff', font: '600 10px var(--font)', padding: '2px 8px' }}>
                    {sc.vpp_pain_flag ? 'PAINFUL' : 'OK'}
                  </span>
                </div>
              )}
              {sc.vpp_hematoma_flag != null && (
                <div>
                  <div className="ty-micro" style={{ color: 'var(--brand-text-soft)' }}>Hematoma</div>
                  <span className="chip" style={{ background: sc.vpp_hematoma_flag ? 'var(--sla-red)' : 'var(--brand-green)', color: '#fff', font: '600 10px var(--font)', padding: '2px 8px' }}>
                    {sc.vpp_hematoma_flag ? 'YES' : 'NO'}
                  </span>
                </div>
              )}
              {sc.collection_type != null && (
                <div>
                  <div className="ty-micro" style={{ color: 'var(--brand-text-soft)' }}>Collection type</div>
                  <div style={{ font: '600 14px/1 var(--font-mono)', marginTop: 4 }}>{sc.collection_type}</div>
                </div>
              )}
            </div>
          )}

          {/* Patient row — multi-patient bookings render N cards (mig 108) */}
          <div style={{ paddingTop: 14, borderTop: '1px solid var(--brand-border-soft)' }}>
            <div className="hstack" style={{ gap: 8, alignItems: 'center', marginBottom: 10 }}>
              <div className="ty-micro" style={{ color: 'var(--brand-text-soft)' }}>
                Patient{patients.length > 1 ? `s · ${patients.length}` : ''}
              </div>
              {patients.length > 1 && (
                <span className="chip chip--outline" style={{ font: '600 10px var(--font)', padding: '2px 6px' }} title="Multi-patient family booking">FAMILY</span>
              )}
              <div className="spacer" />
              {data.voc_complaint_count > 0 && data.voc_case_id && (
                <div style={{ padding: '8px 12px', background: 'var(--brand-orange-15)', border: '1px solid var(--brand-orange-30)', borderRadius: 8, display: 'flex', gap: 10, alignItems: 'center' }}>
                  <Icon name="link" size={14} style={{ color: 'var(--brand-orange)' }} />
                  <span className="ty-caption" style={{ color: 'var(--brand-text)' }}>
                    Linked VoC · <strong>VOC-{data.voc_case_id}</strong>
                    {data.voc_complaint_count > 1 && <span style={{ color: 'var(--brand-text-muted)' }}> (+{data.voc_complaint_count - 1})</span>}
                  </span>
                  <a href={`#s2:${data.voc_case_id}`} className="btn btn--ghost btn--sm" style={{ height: 24, display: 'inline-flex', alignItems: 'center', gap: 4 }}>
                    Open <Icon name="arrow-right" size={11} />
                  </a>
                </div>
              )}
            </div>
            {patients.length === 0 ? (
              <div className="ty-caption" style={{ color: 'var(--brand-text-soft)' }}>—</div>
            ) : (
              <div style={{ display: 'grid', gridTemplateColumns: patients.length > 1 ? 'repeat(auto-fit, minmax(260px, 1fr))' : '1fr', gap: 10 }}>
                {patients.map((pp, idx) => (
                  <div key={idx} style={{ padding: '12px 14px', background: 'var(--brand-bg-soft)', borderRadius: 8, border: '1px solid var(--brand-border)' }}>
                    <div className="hstack" style={{ gap: 12, alignItems: 'baseline' }}>
                      <div style={{ font: '700 14px/1.2 var(--font)' }}>{pp.patient_name ?? '—'}</div>
                      {pp.age_bucket && (
                        <span className="ty-caption" style={{ color: 'var(--brand-text-soft)', textTransform: 'capitalize' }}>{pp.age_bucket}</span>
                      )}
                      <div className="spacer" />
                      <span className="ty-mono tnum" style={{ font: '500 12px var(--font-mono)', color: 'var(--brand-text-muted)' }}>
                        •••••• {pp.patient_mobile_last4 ?? '—'}
                      </span>
                    </div>
                    {(pp.test_count != null || pp.order_amount_inr != null) && (
                      <div className="hstack" style={{ gap: 12, marginTop: 6 }}>
                        {pp.test_count != null && pp.test_count > 0 && <span className="ty-caption">Tests <strong>{pp.test_count}</strong></span>}
                        {pp.order_amount_inr != null && <span className="ty-caption">₹<strong>{pp.order_amount_inr.toLocaleString('en-IN')}</strong></span>}
                      </div>
                    )}
                  </div>
                ))}
              </div>
            )}
          </div>
        </div>
      </div>
    </AppShell>
  )
}

/* ── E4 Fallback states ── */

function SparseColumn({ kind }: { kind: 'best' | 'worst' }) {
  const isBest = kind === 'best'
  const accent = isBest ? 'var(--brand-green)' : 'var(--sla-red)'
  const lighter = isBest ? 'var(--brand-green-15)' : '#FDECEA'
  return (
    <div className="card" style={{ padding: 0, overflow: 'hidden', borderLeft: `4px solid ${accent}` }}>
      <div style={{ padding: '14px 18px', borderBottom: '1px solid var(--brand-border-soft)', display: 'flex', alignItems: 'center', gap: 10, background: lighter }}>
        <Icon name={isBest ? 'check-circle' : 'alert-triangle'} size={16} style={{ color: accent }} />
        <h3 className="ty-h3" style={{ color: isBest ? 'var(--brand-green-deep)' : 'var(--sla-red)' }}>
          {isBest ? 'Best' : 'Worst'} 10 · 90d · VPP /1000
        </h3>
      </div>
      <div style={{ padding: 32, textAlign: 'center' }}>
        <Icon name="inbox" size={28} style={{ color: 'var(--brand-text-disabled)' }} />
        <h3 className="ty-h3" style={{ marginTop: 10, color: 'var(--brand-text-muted)' }}>Not enough draws yet</h3>
        <p className="ty-caption" style={{ margin: '6px 24px 0', color: 'var(--brand-text-soft)' }}>
          Leaderboard needs ≥ 100 completed draws per FieldSpecialist in window. Check back when data accumulates.
        </p>
      </div>
    </div>
  )
}

export function E4Fallback({ kind = 'no_resolve' }: { kind?: 'no_resolve' | 'not_found' | 'sparse_leaderboard' }) {
  if (kind === 'sparse_leaderboard') {
    return (
      <AppShell active="specialist" dense>
        <div style={{ padding: 24, maxWidth: 1240, margin: '0 auto' }}>
          <h1 className="ty-display" style={{ fontSize: 28, margin: 0 }}>FieldSpecialist 360</h1>
          <p className="ty-caption" style={{ margin: '4px 0 0', color: 'var(--brand-text-soft)' }}>Showing leaderboard for a low-activity window (e.g. holiday or new hub).</p>
          <div className="card" style={{ padding: 16, marginBottom: 16, marginTop: 18 }}>
            <div style={{ height: 40, background: 'var(--brand-bg-soft)', borderRadius: 10 }} />
          </div>
          <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: 16 }}>
            <SparseColumn kind="best" />
            <SparseColumn kind="worst" />
          </div>
        </div>
      </AppShell>
    )
  }

  if (kind === 'no_resolve') {
    return (
      <AppShell active="specialist" dense>
        <div style={{ padding: 24, maxWidth: 1240, margin: '0 auto' }}>
          <h1 className="ty-display" style={{ fontSize: 28, margin: 0 }}>FieldSpecialist 360</h1>
          <p className="ty-caption" style={{ margin: '4px 0 18px', color: 'var(--brand-text-soft)' }}>No FieldSpecialist resolved for the supplied token. Try the main search.</p>
          <div className="card" style={{ padding: 36, textAlign: 'center' }}>
            <Icon name="inbox" size={32} style={{ color: 'var(--brand-text-disabled)' }} />
            <h2 className="ty-h2" style={{ marginTop: 12, color: 'var(--brand-text-muted)' }}>0 results</h2>
            <div className="ty-caption" style={{ marginTop: 6 }}>No FieldSpecialist matched. Try a different query, or open from a case-page deep-link.</div>
            <a href="#e1" className="btn btn--ghost btn--sm" style={{ marginTop: 16, display: 'inline-flex', alignItems: 'center', gap: 4 }}>
              <Icon name="rotate-ccw" size={13} /> Back to search
            </a>
          </div>
        </div>
      </AppShell>
    )
  }

  // not_found 404
  return (
    <AppShell active="specialist" dense>
      <div style={{ padding: '80px 24px', maxWidth: 600, margin: '0 auto', textAlign: 'center' }}>
        <div style={{ width: 64, height: 64, borderRadius: 999, background: '#FDECEA', color: 'var(--sla-red)', display: 'grid', placeItems: 'center', margin: '0 auto 18px' }}>
          <Icon name="x-circle" size={28} />
        </div>
        <h1 className="ty-display" style={{ fontSize: 24, margin: 0 }}>FieldSpecialist not found</h1>
        <p className="ty-caption" style={{ margin: '8px 0 24px', color: 'var(--brand-text-soft)' }}>
          The FieldSpecialist ID you followed has no matching record. They may have been deleted or never existed.
        </p>
        <div className="hstack" style={{ justifyContent: 'center', gap: 10 }}>
          <a href="#s1" className="btn btn--ghost" style={{ display: 'inline-flex', alignItems: 'center', gap: 4 }}><Icon name="arrow-left" size={13} /> Back to queue</a>
          <a href="#e1" className="btn btn--primary" style={{ display: 'inline-flex', alignItems: 'center', gap: 4 }}><Icon name="search" size={13} /> Search FieldSpecialist</a>
        </div>
      </div>
    </AppShell>
  )
}
