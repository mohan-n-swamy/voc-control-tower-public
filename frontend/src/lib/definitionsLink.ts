/**
 * Sole producer of the V2-DEFS deep-link (spec 217, pack/V2-DEFS C6).
 * Colon form is locked: `#definitions:{metric_id}` (hash.ts `<slug>:<id>`).
 * Do not rebuild this string elsewhere — every metric label imports this.
 */
export function definitionHref(metricId: string | null | undefined): string {
  const id = String(metricId ?? '').trim()
  if (!id) return '#definitions'
  // encodeURIComponent keeps kebab ids stable and escapes any accidental slash/space
  return `#definitions:${encodeURIComponent(id)}`
}
