// Canonical user-visible timestamp format: "13 Jul 2026 Sun 14:05 (IST)".
const formatter = new Intl.DateTimeFormat('en-IN', {
  timeZone: 'Asia/Kolkata', weekday: 'short', day: '2-digit', month: 'short',
  year: 'numeric', hour: '2-digit', minute: '2-digit', hour12: false,
})

export function fmtIST(value: string | number | null | undefined): string {
  if (value === null || value === undefined || value === '') return '—'
  let date: Date
  if (typeof value === 'number') date = new Date(value > 1e12 ? value : value * 1000)
  else if (/^\d+(\.\d+)?$/.test(value)) {
    const numeric = Number(value)
    date = new Date(numeric > 1e12 ? numeric : numeric * 1000)
  } else date = new Date(value)
  if (Number.isNaN(date.getTime())) return '—'
  const parts = Object.fromEntries(formatter.formatToParts(date).map(part => [part.type, part.value]))
  return `${parts.day} ${parts.month} ${parts.year} ${parts.weekday} ${parts.hour}:${parts.minute} (IST)`
}

// Date-only IST label: "19 Jul 2026". Same Asia/Kolkata basis as fmtIST, without
// the weekday and clock time — for card labels where a release/due DATE is the
// point and a timestamp would be noise. Rendering these with a bare
// toLocaleDateString() formats in the VIEWER's zone, so a UTC-stored date can
// show the previous day for anyone west of IST — on a leadership card that
// silently misstates a deadline.
const dateOnlyFormatter = new Intl.DateTimeFormat('en-GB', {
  timeZone: 'Asia/Kolkata', day: 'numeric', month: 'short', year: 'numeric',
})

export function fmtISTDate(value: string | number | null | undefined): string {
  if (value === null || value === undefined || value === '') return '—'
  const date = typeof value === 'number' ? new Date(value) : new Date(value)
  if (Number.isNaN(date.getTime())) return typeof value === 'string' ? value : '—'
  return dateOnlyFormatter.format(date)
}

const dateKeyFormatter = new Intl.DateTimeFormat('en-CA', {
  timeZone: 'Asia/Kolkata', year: 'numeric', month: '2-digit', day: '2-digit',
})

// API date filters use the event's India day, regardless of the viewer's zone.
export function istDateKey(iso: string): string {
  const parts = Object.fromEntries(dateKeyFormatter.formatToParts(new Date(iso)).map(part => [part.type, part.value]))
  return `${parts.year}-${parts.month}-${parts.day}`
}
