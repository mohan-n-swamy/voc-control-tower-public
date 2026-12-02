/**
 * Hash-route slug rename (2026-05-19, RBAC v1.1).
 *
 * Old hashes shipped as internal screen codes (#s1, #s2, #e1). They
 * leak implementation detail into URLs that users copy/paste/share —
 * "what is s7?" — and confuse anyone outside the dev team.
 *
 * New slugs are human-readable:
 *   #s1  → #pipeline        Case pipeline (was Kanban)
 *   #s2  → #case            Case page
 *   #s3  → #paste           S3 Paste investigation source
 *   #s4  → #investigate     S4 Investigation
 *   #s5  → #resolve         S5 Resolve / verdict
 *   #s6  → #promise         S6 Customer promise capture
 *   #s7  → #capa            S7 CAPA modal
 *   #s8  → #search          Search
 *   #s9  → #metrics         WBR / Metrics dashboard
 *   #s9m → #metrics-min     S9 minimal variant
 *   #s10 → #routing         Case routing (was Admin)
 *   #s11 → #similar         Similar cases
 *   #e1  → #specialist          FieldSpecialist 360 search
 *   #e2  → #specialist-profile  FieldSpecialist 360 profile (kept `#specialist/<id>` form too)
 *   #e3  → #draw            Draw detail
 *   #e4  → #draw-fallback   E4 fallback
 *   #e5  → #specialist-concentration VPP Concentration
 *   #users → #users         Users & Roles (NEW, rbac_admin only)
 *
 * The parseSlug() function accepts BOTH old and new slugs so existing
 * bookmarks / sent links still resolve. The slugFor() function emits
 * only the canonical new form. canonicalizeLocationHash() flips the
 * URL bar to the canonical form on mount without re-rendering the SPA
 * (uses history.replaceState).
 *
 * Internal screen identifier strings ('s1', 's2', ...) used throughout
 * the codebase stay unchanged — this is purely a URL surface rename.
 * Hash form: `<slug>` or `<slug>:<id>` (e.g. #case:4567, #specialist:592).
 */

// Internal screen code (what `screen` state holds in App.tsx).
export type ScreenId =
  | 's0' | 's1' | 's2' | 's3' | 's4' | 's5' | 's6' | 's7'
  | 's8' | 's9' | 's9m' | 's10' | 's11'
  | 'e1' | 'e2' | 'e3' | 'e4' | 'e5'
  | 'hotspots'
  | 'users'
  | 'h1'
  | 'h2'
  | 'gf'
  | 'quality-signal'
  | 'root-cause-trends'
  | 'visit' | 'scorecard' | 'hotspots' | 'effectiveness' | 'waves' | 'log'
  | 'rows' | 'definitions' | 'report' | 'fleet' | 'governance'

// Internal → canonical slug map (one-way; what we emit).
const TO_SLUG: Record<ScreenId, string> = {
  s0: 'login',
  s1: 'pipeline',
  s2: 'case',
  s3: 'paste',
  s4: 'investigate',
  s5: 'resolve',
  s6: 'promise',
  s7: 'capa',
  s8: 'search',
  s9: 'metrics',
  s9m: 'metrics-min',
  s10: 'routing',
  s11: 'similar',
  e1: 'specialist',
  e2: 'specialist-profile',
  e3: 'draw',
  e4: 'draw-fallback',
  e5: 'hotspots',
  hotspots: 'hotspots',
  users: 'users',
  h1: 'hubs',
  h2: 'hub',
  gf: 'golden-flow',
  'quality-signal': 'quality-signal',
  'root-cause-trends': 'root-cause-trends',
  visit: 'visit',
  scorecard: 'scorecard',
  effectiveness: 'effectiveness',
  waves: 'waves',
  log: 'log',
  rows: 'rows',
  definitions: 'definitions',
  report: 'report',
  fleet: 'fleet',
  governance: 'governance',
}

// Reverse map slug → internal id. Built from TO_SLUG.
// Also accepts the old-form internal codes (s1, s2, ...) for back-compat.
const FROM_SLUG: Record<string, ScreenId> = (() => {
  const m: Record<string, ScreenId> = {}
  // Canonical new slugs:
  ;(Object.keys(TO_SLUG) as ScreenId[]).forEach(id => {
    m[TO_SLUG[id]] = id
  })
  // Back-compat — old internal slugs still resolve:
  ;(Object.keys(TO_SLUG) as ScreenId[]).forEach(id => {
    m[id] = id
  })
  m['specialist-concentration'] = 'hotspots'
  // Spec 217 V2-REPORT (C1): the S9 dashboard is absorbed by #report. Legacy
  // #s9 and #metrics bookmarks resolve to the rebuilt screen; #s9m/S9Metrics
  // is a different component and keeps its own slug.
  m['s9'] = 'report'
  m['metrics'] = 'report'
  return m
})()

/** Returns the canonical slug for an internal screen id. */
export function slugFor(screen: ScreenId, id?: string | number, suffix?: string): string {
  const base = TO_SLUG[screen]
  if (id !== undefined && id !== null && id !== '') {
    return suffix ? `${base}:${id}:${suffix}` : `${base}:${id}`
  }
  return suffix ? `${base}:${suffix}` : base
}

/**
 * Parses an inbound slug (with or without `:<id>` / `:<suffix>` suffix)
 * into the internal screen id. Returns null for unknown slugs so the
 * caller can fall back to a default.
 */
export function parseSlug(raw: string): {
  screen: ScreenId | null
  rest: string | null  // everything after the first `:`, or null
} {
  const stripped = raw.replace(/^#/, '')
  if (!stripped) return { screen: null, rest: null }
  const [colonHead, ...tail] = stripped.split(':')
  const [head] = colonHead.split(/[/?#]/)
  if (head === 'specialist' && tail.length > 0 && /^\d+/.test(tail[0])) {
    return { screen: 'e2', rest: tail.join(':') }
  }
  const screen = FROM_SLUG[head] ?? null
  const rest = tail.length > 0 ? tail.join(':') : null
  return { screen, rest }
}

/**
 * If the current location.hash uses an old/non-canonical slug, rewrite
 * it to the canonical form via history.replaceState() so the URL bar
 * reflects the human-readable slug WITHOUT triggering a hashchange
 * event (no re-render). Idempotent — running it on a canonical hash
 * is a no-op.
 *
 * Returns true iff a rewrite happened.
 */
export function canonicalizeLocationHash(): boolean {
  const cur = location.hash.replace(/^#/, '')
  if (!cur) return false
  const [head, ...tail] = cur.split(':')
  const screen = FROM_SLUG[head] ?? null
  if (!screen) return false  // unknown — leave alone
  const canonicalHead = TO_SLUG[screen]
  if (head === canonicalHead) return false  // already canonical
  const next = tail.length > 0 ? `${canonicalHead}:${tail.join(':')}` : canonicalHead
  history.replaceState(null, '', `${location.pathname}${location.search}#${next}`)
  return true
}
