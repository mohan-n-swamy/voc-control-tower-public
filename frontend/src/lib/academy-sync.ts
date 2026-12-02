/**
 * TrainingAcademy sync-freshness helpers (pure — no React, no DOM).
 *
 * Single source of the "stale data" rule shared by SyncTimestamp and any
 * screen that needs to gate live-looking numbers. PRD F31 + ui-flow.md:
 *   "banner when last sync >36h"  →  STALE_THRESHOLD_HOURS = 36
 *
 * All time math is UTC-millisecond based; rendering to IST happens only in
 * formatLastSynced (display). isStale is timezone-agnostic (a duration
 * comparison), so tests are deterministic with injected `now`.
 *
 * No PII. No console.*. No fetch. Consumed by:
 *   frontend/src/components/SyncTimestamp.tsx
 */

/** PRD F31 — data older than this many hours is "stale". Locked: 36. */
export const STALE_THRESHOLD_HOURS = 36

/** PRD F31 in milliseconds (36 * 60 * 60 * 1000 = 129_600_000). */
export const STALE_THRESHOLD_MS = STALE_THRESHOLD_HOURS * 60 * 60 * 1000

/** Next scheduled run, matching voc-ct-mple-module-sync.timer's 05/3 UTC.
 * This is a schedule estimate, not a promise that the next run will succeed. */
export function formatNextSyncEta(now: number = Date.now()): string {
  const next = new Date(now)
  next.setUTCMinutes(0, 0, 0)
  for (const hour of [5, 8, 11, 14, 17, 20, 23]) {
    next.setUTCHours(hour)
    if (next.getTime() > now) return `~${formatLastSynced(next.toISOString())}`
  }
  next.setUTCDate(next.getUTCDate() + 1)
  next.setUTCHours(5)
  return `~${formatLastSynced(next.toISOString())}`
}

/**
 * Parse a wire timestamp into epoch-ms. Accepts ISO 8601 (with or without
 * timezone offset) as emitted by FastAPI for `last_synced_at` (LLD §1.1).
 * Returns null on empty/invalid — callers render an "unknown" stamp rather
 * than a wrong one (define-errors-out-of-existence; prd.md F15 null-safety
 * spirit: never fabricate).
 */
export function parseSyncMs(value: string | null | undefined): number | null {
  if (value === null || value === undefined || value === '') return null
  const ms = Date.parse(value)
  return Number.isNaN(ms) ? null : ms
}

/**
 * Is the given sync timestamp stale (strictly older than the threshold)?
 *
 * @param lastSyncedAt  wire `last_synced_at` (ISO string) — may be null
 * @param now           epoch-ms; defaults to Date.now() at call time.
 *                      Tests pass a fixed value for determinism.
 * @returns true when lastSyncedAt is missing OR older than the threshold.
 *          Missing sync is treated as stale (PRD F31 spirit: no fresh signal
 *          → surface the guard, do not silently show a green pulse).
 */
export function isStale(
  lastSyncedAt: string | null | undefined,
  now: number = Date.now(),
): boolean {
  const ms = parseSyncMs(lastSyncedAt)
  if (ms === null) return true
  return now - ms > STALE_THRESHOLD_MS
}

/**
 * Render `last_synced_at` as an IST "as of" stamp: "DD Mon YYYY, HH:MM IST".
 * Null/invalid → '—' (never fabricated). Pure: output depends only on input.
 */
export function formatLastSynced(
  value: string | null | undefined,
): string {
  const ms = parseSyncMs(value)
  if (ms === null) return 'Not available'
  const d = new Date(ms)
  if (Number.isNaN(d.getTime())) return 'Not available'
  const parts = new Intl.DateTimeFormat('en-IN', {
    timeZone: 'Asia/Kolkata',
    day: '2-digit',
    month: 'short',
    year: 'numeric',
    hour: '2-digit',
    minute: '2-digit',
    hour12: false,
  }).formatToParts(d)
  const map = Object.fromEntries(parts.map((p) => [p.type, p.value]))
  return `${map.day} ${map.month} ${map.year}, ${map.hour}:${map.minute} IST`
}

/**
 * Human label for how stale the data is, for the banner body.
 * "last synced 2 h ago" / "last synced 3 d ago". Missing → "last sync unknown".
 * Capped granularity: hours (<48h) then days. Pure; `now` injectable for tests.
 */
export function formatRelativeStale(
  lastSyncedAt: string | null | undefined,
  now: number = Date.now(),
): string {
  const ms = parseSyncMs(lastSyncedAt)
  if (ms === null) return 'last sync unknown'
  const deltaMs = Math.max(0, now - ms)
  const hours = Math.floor(deltaMs / (60 * 60 * 1000))
  if (hours < 48) return `last synced ${hours} h ago`
  const days = Math.floor(hours / 24)
  return `last synced ${days} d ago`
}
