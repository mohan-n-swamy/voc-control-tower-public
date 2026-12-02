// Pure helpers for the achievements add-on (spec 214).

export const RACK_VISIBLE_CAP = 10

export const ORG_EMAIL_RE = /^[a-z0-9._%+-]+@ops\.example\.org$/i

export const BADGE_FAMILIES = ['award', 'launch', 'certification', 'accomplishment'] as const

export function parseRecipientEmails(raw: string): { good: string[]; bad: string[] } {
  const tokens = raw.split(/[,;\n]+/).map((s) => s.trim().toLowerCase()).filter(Boolean)
  const good: string[] = []
  const bad: string[] = []
  const seen = new Set<string>()
  for (const token of tokens) {
    if (ORG_EMAIL_RE.test(token)) {
      if (!seen.has(token)) {
        good.push(token)
        seen.add(token)
      }
    } else {
      bad.push(token)
    }
  }
  return { good, bad }
}

/** Resolve a catalog graphic_url to an <img src>. */
export function badgeGraphicSrc(url: string): string {
  if (!url) return ''
  if (url.startsWith('http') || url.startsWith('/v1/')) return url
  const base = import.meta.env.BASE_URL || '/'
  return `${base}${url.replace(/^\//, '')}`
}

export function fileToBase64(file: File): Promise<string> {
  return new Promise((resolve, reject) => {
    const reader = new FileReader()
    reader.onload = () => {
      const result = String(reader.result || '')
      const comma = result.indexOf(',')
      resolve(comma >= 0 ? result.slice(comma + 1) : result)
    }
    reader.onerror = () => reject(new Error('Could not read that file'))
    reader.readAsDataURL(file)
  })
}
