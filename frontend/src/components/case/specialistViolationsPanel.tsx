// CR14 — FieldSpecialist track-record panel (R1 frontend).
//
// Reads CR8's GET /case/{id}/specialist-violations (five buckets of violations,
// last 90 days IST) and renders five colour-coded stat chips plus the newest
// 10 items across all buckets. Mirrors the Skeleton / ErrorBanner / EmptyState shape
// used by TestsPanel (S2S7CaseFlow.tsx:1201+).
//
import { useApi } from '../../api/client'
import type { SpecialistViolationItem, SpecialistViolationsResp } from '../../api/types'
import { Skeleton, ErrorBanner, EmptyState } from '../UXStates'
import { fmtIST } from '../../lib/time'

/** Bucket display spec: bucket key → chip label. Order = spec row order. */
const BUCKETS = [
  { key: 'sop', label: 'SOP' },
  { key: 'vpp_painful_proxy', label: 'Painful (VPP proxy)' },
  { key: 'mpp_grooming', label: 'Grooming (MPP)' },
  { key: 'bad_behaviour', label: 'Bad behaviour' },
  { key: 'penalties', label: 'Penalties' },
] as const

type BucketKey = (typeof BUCKETS)[number]['key']

/** red ≥3, amber 1-2, green 0; null/unavailable → neutral grey 'n/a'. */
function chipClassFor(count: number | null | undefined): string {
  if (count == null) return 'chip--outline'
  if (count >= 3) return 'chip--red'
  if (count >= 1) return 'chip--amber'
  return 'chip--green'
}

export function SpecialistViolationsPanel({ vocCaseId }: { vocCaseId: number }) {
  const req = useApi<SpecialistViolationsResp>(
    `/voc-complaints/v1/voc/case/${vocCaseId}/specialist-violations`,
  )
  const { data, loading, error, retry } = req

  // Loading — mirror TestsPanel's skeleton grid.
  if (loading && !data) {
    return (
      <div style={{ display: 'grid', gridTemplateColumns: 'repeat(5, 1fr)', gap: 8 }} aria-busy="true" aria-label="Loading FieldSpecialist violations">
        {Array.from({ length: 5 }).map((_, i) => <Skeleton key={i} height={44} />)}
      </div>
    )
  }

  // Error — surface with retry (only when we have nothing to fall back on).
  if (error && !data) {
    return <ErrorBanner message="Could not load FieldSpecialist track record" detail={error} onRetry={retry} />
  }

  // No FieldSpecialist linked → empty state. CR8 returns 200 {specialist_id:null, buckets:null}.
  if (!data || data.specialist_id == null) {
    return (
      <EmptyState
        icon="user"
        title="No FieldSpecialist linked"
        hint="No FieldSpecialist linked — link FieldSpecialist to see track record."
        size="compact"
      />
    )
  }

  const buckets = data.buckets ?? {}

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 14 }}>
      {/* Five stat chips — one per bucket. */}
      <div style={{ display: 'flex', flexWrap: 'wrap', gap: 8 }}>
        {BUCKETS.map((b) => {
          const bucket = buckets[b.key as BucketKey]
          const count = bucket?.count ?? null
          const unavailable = bucket?.error != null || count == null
          return (
            <div key={b.key} style={{ display: 'flex', flexDirection: 'column', gap: 4 }}>
              <span className={`chip chip--dot ${chipClassFor(count)}`} style={{ height: 26 }}>
                <span style={{ fontWeight: 500, opacity: unavailable ? 0.6 : 1 }}>{b.label}</span>
                <span style={{ marginLeft: 4, fontVariantNumeric: 'tabular-nums', opacity: unavailable ? 0.6 : 1 }}>
                  {unavailable ? 'n/a' : count}
                </span>
              </span>
              {/* Proxy caveat verbatim under the VPP chip (from the API label). */}
              {b.key === 'vpp_painful_proxy' && bucket && (
                <span style={{ font: '400 10px/1.3 var(--font)', color: 'var(--brand-text-muted)', maxWidth: 220 }}>
                  {bucket.items?.[0]?.label ?? 'Painful collections (VPP proxy — no hematoma column exists)'}
                </span>
              )}
            </div>
          )
        })}
      </div>

      {/* Newest 10 items — date via fmtIST, label. */}
      <BucketItems buckets={buckets} windowDays={data.window_days ?? 90} />
    </div>
  )
}

/** Items from all buckets, flattened newest-first; caller renders only 10. */
function BucketItems({
  buckets,
  windowDays,
}: {
  buckets: NonNullable<SpecialistViolationsResp['buckets']>
  windowDays: number
}) {
  const rows: { key: BucketKey; item: SpecialistViolationItem }[] = []
  for (const b of BUCKETS) {
    const items = buckets[b.key]?.items ?? []
    for (const item of items) rows.push({ key: b.key, item })
  }
  rows.sort((a, b) => timestampForSort(b.item.date) - timestampForSort(a.item.date))
  if (rows.length === 0) {
    return (
      <div style={{ font: '400 12px/1.4 var(--font)', color: 'var(--brand-text-muted)' }}>
        No violations recorded in the last {windowDays} days.
      </div>
    )
  }

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 6 }}>
      {rows.slice(0, 10).map((r, i) => {
        const meta = BUCKETS.find((b) => b.key === r.key)!
        return (
          <div key={i} style={{
            display: 'flex', gap: 10, alignItems: 'baseline',
            padding: '6px 10px', borderRadius: 8,
            background: 'var(--brand-bg-softer)', border: '1px solid var(--brand-border-soft)',
          }}>
            <span className="ty-caption" style={{ flexShrink: 0, color: 'var(--brand-text-disabled)', fontVariantNumeric: 'tabular-nums' }}>
              {fmtIST(r.item.date)}
            </span>
            <span style={{ font: '600 10px/1 var(--font)', color: 'var(--brand-text-soft)', flexShrink: 0 }}>{meta.label}</span>
            <span style={{ font: '400 12px/1.4 var(--font)', color: 'var(--brand-text)' }}>
              {r.item.label ?? '—'}
            </span>
            {r.item.ref != null && r.item.ref !== '' && (
              <span style={{ marginLeft: 'auto', font: '400 10px/1 var(--font)', color: 'var(--brand-text-disabled)' }}>
                #{r.item.ref}
              </span>
            )}
          </div>
        )
      })}
    </div>
  )
}

function timestampForSort(value: SpecialistViolationItem['date']): number {
  if (value == null || value === '') return Number.NEGATIVE_INFINITY
  if (typeof value === 'number') return value > 1e12 ? value : value * 1000
  if (/^\d+(\.\d+)?$/.test(value)) {
    const numeric = Number(value)
    return numeric > 1e12 ? numeric : numeric * 1000
  }
  const timestamp = new Date(value).getTime()
  return Number.isNaN(timestamp) ? Number.NEGATIVE_INFINITY : timestamp
}
