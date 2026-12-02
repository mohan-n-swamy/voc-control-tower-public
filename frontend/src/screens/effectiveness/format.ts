// Tiny formatting helpers shared by the V2-EFFECT components. An unknowable value is
// an em dash — never 0 (R43 / prompt anti-slop).
export const EM = '—'

export function num(v: number | null | undefined): string {
  return v == null ? EM : String(v)
}

/** Rates keep one decimal so 2.0 never reads as the count 2. */
export function rate(v: number | null | undefined): string {
  return v == null ? EM : v.toFixed(1)
}

/** Design "Data as of — IST" stamp; null → em dash. */
export function fmtAsOfIst(asOf: string | null | undefined): string {
  if (!asOf) return EM
  const d = new Date(asOf)
  if (Number.isNaN(d.getTime())) return EM
  return new Intl.DateTimeFormat('en-IN', { dateStyle: 'medium', timeStyle: 'short', timeZone: 'Asia/Kolkata' }).format(d)
}

/** "▼ 4.2" / "▲ 0.2" — absolute movement after minus before; null when either side is absent. */
export function fmtChange(before: number | null, after: number | null): string {
  if (before == null || after == null) return EM
  const delta = Math.round((after - before) * 10) / 10
  if (delta === 0) return `${EM} 0.0`
  return `${delta < 0 ? '▼' : '▲'} ${Math.abs(delta)}`
}

/** "January", "February" … from an ISO date (first of month). */
export function fmtMonth(iso: string): string {
  const d = new Date(`${iso}T00:00:00Z`)
  if (Number.isNaN(d.getTime())) return iso
  return new Intl.DateTimeFormat('en-IN', { month: 'long', timeZone: 'UTC' }).format(d)
}

/** Filename-safe as-of tag shared by CSV (server) and PNG (client). */
export function asOfTag(asOf: string | null | undefined): string {
  if (!asOf) return 'na'
  return asOf.replace(/[-:.]/g, '').replace(/\+.*$/, 'Z')
}
