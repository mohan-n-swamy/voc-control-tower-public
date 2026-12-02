/**
 * // polish-exempt: status primitive owns stale state and has no fetch lifecycle
 * SyncTimestamp — "as of <sync>" stamp + stale-data banner (PRD F2 / F31 / F18).
 *
 * Embedded on every TrainingAcademy screen (S1–S7). Once a valid sync timestamp exists,
 * renders the green-pulse `.asof` stamp from design/TrainingAcademy.css and — when
 * isStale(last_synced_at) is true (PRD F31) — the amber `.stale` banner above
 * it with a dismiss (`.x`) button (local useState; dismissal is per-mount,
 * never persisted — a refresh re-evaluates freshness).
 *
 * Mobile (F38 ≤640px): banner is full-width block; stamp wraps under the
 * page header (caller places it; this component renders block/inline elements
 * that reflow with the parent flex-wrap).
 *
 * An undefined value means its parent is still loading and renders nothing.
 * Null/invalid values render a neutral unavailable status: no false green pulse,
 * fabricated "as of" stamp, or stale-age claim. No PII. No fetch. No console.*.
 */
import { useState } from 'react'
import {
  formatLastSynced,
  formatRelativeStale,
  isStale,
  parseSyncMs,
} from '../lib/academy-sync'

interface SyncTimestampProps {
  /** Wire `last_synced_at` (ISO string) from any LLD §1 response. May be null. */
  lastSyncedAt: string | null | undefined
}

export function SyncTimestamp({ lastSyncedAt }: SyncTimestampProps) {
  const [dismissed, setDismissed] = useState(false)
  if (lastSyncedAt === undefined) return null

  const parsed = parseSyncMs(lastSyncedAt)
  if (parsed === null) {
    return (
      <div className="sync-unavailable" role="status">
        Sync time unavailable. Freshness could not be verified.
      </div>
    )
  }

  const stale = isStale(lastSyncedAt)
  const stamp = formatLastSynced(lastSyncedAt)

  return (
    <>
      {stale && !dismissed && (
        <div className="stale" role="alert">
          <span>
            Data may be stale: {formatRelativeStale(lastSyncedAt)}. Numbers
            reflect the last successful sync, not live activity.
          </span>
          <button
            type="button"
            className="x"
            aria-label="Dismiss stale-data banner"
            onClick={() => setDismissed(true)}
          >
            ×
          </button>
        </div>
      )}
      <div className="asof" title={lastSyncedAt || 'Not available'}>
        <span className="pulse" aria-hidden="true" />
        as of {stamp}
      </div>
    </>
  )
}
