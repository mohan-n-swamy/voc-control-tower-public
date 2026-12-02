/**
 * drill.ts — the ONE producer of `#rows/{token}` links (spec 217 V2-RAW, C3; INV-1 step 1).
 *
 * Every screen that shows "→ N rows" calls drillToRows()/drillHref(); RawRowsApp is
 * the only consumer (parseDrillToken). The token is a compact, greppable
 * `key=value;key=value` string (slice lld §3 / §9): context keys first, in a fixed
 * order, then the filter keys in DRILL_KEYS order — so drillToken(parseDrillToken(t))
 * === t for any token this module produced (byte-stable round-trip, test-pinned).
 *
 * The filter vocabulary is CLOSED: a caller passing `hub` instead of `hub_id` throws
 * here, at link-build time, never at render time of the list.
 */

export type DrillSide = 'numerator' | 'denominator'

export type DrillContext = {
  metric_id: string
  side: DrillSide
  scope: string // 'national' | city code | 'hmo:{specialist_id}'
  period_type: string // week | month | trainer_incentive | custom | rolling
  period_start: string // ISO date
  period_end?: string
  period_days?: number
  /** The caller's displayed rate — echoed by the sentence, never recomputed. */
  rate?: string
  saved_filter?: string
  filters: Record<string, string>
}

/** Context keys, in token order. Not filters: they name what the list was opened from. */
const CONTEXT_KEYS = [
  'metric_id',
  'side',
  'scope',
  'period_type',
  'period_start',
  'period_end',
  'period_days',
  'rate',
  'saved_filter',
] as const

/** Closed filter vocabulary (slice lld §3). Unknown key → throw. */
export const DRILL_KEYS = [
  'city',
  'channel',
  'collection_type',
  'hub_id',
  'specialist_id',
  'cohort_id',
  'age_segment',
  'collection_mode',
  'min_draws',
] as const

const REQUIRED = ['metric_id', 'side', 'period_type', 'period_start'] as const
const SIDES: readonly string[] = ['numerator', 'denominator']

function assertValue(key: string, value: string): void {
  if (/[;=]/.test(value)) throw new Error(`drill: value for ${key} may not contain ';' or '='`)
  if (value === '') throw new Error(`drill: value for ${key} is empty`)
}

export function drillToken(ctx: DrillContext): string {
  if (!SIDES.includes(ctx.side)) throw new Error(`drill: side must be numerator or denominator`)
  const parts: string[] = []
  for (const key of CONTEXT_KEYS) {
    const raw = ctx[key]
    if (raw === undefined || raw === null || raw === '') continue
    const value = String(raw)
    assertValue(key, value)
    parts.push(`${key}=${value}`)
  }
  for (const key of Object.keys(ctx.filters)) {
    if (!(DRILL_KEYS as readonly string[]).includes(key)) {
      throw new Error(`drill: unknown filter key '${key}' (allowed: ${DRILL_KEYS.join(', ')})`)
    }
  }
  for (const key of DRILL_KEYS) {
    const value = ctx.filters[key]
    if (value === undefined || value === '') continue
    assertValue(key, value)
    parts.push(`${key}=${value}`)
  }
  return parts.join(';')
}

export function parseDrillToken(token: string): DrillContext {
  const out: Partial<DrillContext> & { filters: Record<string, string> } = { filters: {} }
  for (const part of token.split(';')) {
    if (part === '') continue
    const eq = part.indexOf('=')
    if (eq < 0) throw new Error(`drill: bad token part '${part}'`)
    const key = part.slice(0, eq)
    const value = part.slice(eq + 1)
    if ((CONTEXT_KEYS as readonly string[]).includes(key)) {
      if (key === 'period_days') out.period_days = Number(value)
      else if (key === 'side') {
        if (!SIDES.includes(value)) throw new Error(`drill: side must be numerator or denominator`)
        out.side = value as DrillSide
      } else (out as Record<string, unknown>)[key] = value
    } else if ((DRILL_KEYS as readonly string[]).includes(key)) {
      out.filters[key] = value
    } else {
      throw new Error(`drill: unknown key '${key}'`)
    }
  }
  for (const key of REQUIRED) {
    if (out[key] === undefined) throw new Error(`drill: token is missing ${key}`)
  }
  if (out.scope === undefined) out.scope = 'national'
  return out as DrillContext
}

export function drillHref(ctx: DrillContext): string {
  return `#rows/${encodeURIComponent(drillToken(ctx))}`
}

/** The call every "→ N rows" makes (pack lld §5.2). `side` is mandatory — there is no "either" link (R3). */
export function drillToRows(
  metric_id: string,
  side: DrillSide,
  ctx: Omit<DrillContext, 'metric_id' | 'side'>,
): string {
  return drillHref({ ...ctx, metric_id, side })
}

const EM_DASH = '—'

function slot(slots: Record<string, unknown>, id: string): string {
  const v = slots[id]
  if (v === null || v === undefined || v === '') return EM_DASH
  return String(v)
}

/**
 * The locked first sentence (SCREENS-BY-JOB §V2-RAW, prompt lines 48–50, hld §6).
 * Slot ids are the hld §6 ids. Every figure is a slot; a null slot renders an em dash,
 * never 0, never ''. The as-of stamp comes from the payload slot, never new Date().
 */
export function composeRowSentence(slots: Record<string, unknown>): string {
  return (
    `${slot(slots, 'scope-label')}, ${slot(slots, 'period-label')}, ${slot(slots, 'metric-label')} = ${slot(slots, 'rate')}: ` +
    `${slot(slots, 'numerator-n')} ${slot(slots, 'numerator-phrase')} over ${slot(slots, 'denominator-n')} ${slot(slots, 'denominator-phrase')}. ` +
    `Showing the ${slot(slots, 'side-n')} ${slot(slots, 'side')} rows. ` +
    `Data as of ${slot(slots, 'as-of')} IST.`
  )
}

/**
 * A drill affordance's two honest outcomes: a real `#rows/{token}` href, or a
 * stated reason it cannot be built. Screens render the second as a disabled
 * affordance carrying the reason verbatim — never a hand-built href, and never a
 * throw: drillToken rejects a value containing ';' or '=', and an unguarded throw
 * inside a table cell white-screens the whole screen.
 */
export type DrillLink = { href: string } | { blocked: string }

export function drillLink(
  metric_id: string,
  side: DrillSide,
  ctx: Omit<DrillContext, 'metric_id' | 'side'>,
): DrillLink {
  try {
    return { href: drillToRows(metric_id, side, ctx) }
  } catch (e) {
    return { blocked: String((e as Error)?.message ?? e) }
  }
}
