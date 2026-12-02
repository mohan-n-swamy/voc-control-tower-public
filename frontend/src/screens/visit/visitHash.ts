// visitHash.ts — tab <-> hash contract for V2-VISIT (`#visit`, `#visit#bottom`,
// `#visit#requests`; `?scope=` is V2Shell's and is preserved untouched).
import type { VisitTab } from './floor'

/** `#visit#bottom?scope=hubs` → 'bottom'; `#visit` / `#visit#due` → 'due'. */
export function readVisitTab(hash: string = location.hash): VisitTab {
  const head = hash.replace(/^#/, '').split('?')[0]
  const sub = head.startsWith('visit#') ? head.slice('visit#'.length) : ''
  return sub === 'bottom' || sub === 'requests' ? sub : 'due'
}

export function writeVisitTab(tab: VisitTab): void {
  const query = location.hash.includes('?') ? `?${location.hash.split('?').slice(1).join('?')}` : ''
  location.hash = `#visit${tab === 'due' ? '' : `#${tab}`}${query}`
}
