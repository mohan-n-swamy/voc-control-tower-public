// polish-exempt: presentational inline label — renders already-resolved props
// (lastSyncedAt/nextSyncEta/partial) with no async surface of its own, so there
// is no loading, error, or empty state for UXStates to own. The owning screen
// handles those around the useSyncFreshness call that feeds this.
/**
 * FreshnessLabel — "Data as of {IST} · next sync ~10:30 IST" + partial badge.
 *
 * Props from useSyncFreshness hook (lastSyncedAt, nextSyncEta, partial).
 * Renders as a small inline label in screen headers.
 *
 * Design: TASTE-BRIEF freshness-label spec + design/Dashboard-v3-FINAL.html header section.
 * Partial sync state: amber badge "⚠ Partial" when succeeded < expected.
 *
 * LLD §2 + C3.
 */
import { formatLastSynced } from '../lib/academy-sync'
import './freshness-label.css'

export interface FreshnessLabelProps {
  lastSyncedAt: string | null
  nextSyncEta: string
  partial: boolean
}

export default function FreshnessLabel({
  lastSyncedAt,
  nextSyncEta,
  partial,
}: FreshnessLabelProps): JSX.Element {
  const asOfText = formatLastSynced(lastSyncedAt)

  return (
    <div className="freshness-label">
      <span className="freshness-label__text">
        Data as of {asOfText} · next sync {nextSyncEta}
      </span>
      {partial && <span className="freshness-label__partial-badge">⚠ Partial</span>}
    </div>
  )
}
