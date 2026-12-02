import type { CustomerPromiseItem } from '../../api/types'

export function normalisePromiseItems(value: unknown): CustomerPromiseItem[] {
  if (!Array.isArray(value)) return []
  return value.flatMap((raw) => {
    if (!raw || typeof raw !== 'object') return []
    const item = raw as Record<string, unknown>
    const description = String(item.description ?? item.text ?? '').trim()
    const rawAmount = item.amount
    const rawSla = item.sla_hours
    return [{
      ...item,
      type: String(item.type ?? item.category ?? 'follow_up'),
      description,
      text: description,
      amount: typeof rawAmount === 'number' && Number.isFinite(rawAmount) ? rawAmount : null,
      sla_hours: typeof rawSla === 'number' && Number.isFinite(rawSla) ? rawSla : null,
      due_at: typeof item.due_at === 'string' && item.due_at ? item.due_at : null,
      status: String(item.status ?? 'promised'),
      delivered_at: typeof item.delivered_at === 'string' && item.delivered_at ? item.delivered_at : null,
    }]
  })
}

function canonicalJson(value: unknown): unknown {
  if (Array.isArray(value)) return value.map(canonicalJson)
  if (!value || typeof value !== 'object') return value
  return Object.fromEntries(
    Object.entries(value as Record<string, unknown>)
      .sort(([left], [right]) => left.localeCompare(right))
      .map(([key, item]) => [key, canonicalJson(item)]),
  )
}

/** Stable semantic identity for canonical-echo acknowledgement.
 * Object key order may differ between PATCH and the following /full read;
 * array order remains meaningful because it is the investigator's display order.
 */
export function promiseItemsFingerprint(value: unknown): string {
  return JSON.stringify(canonicalJson(normalisePromiseItems(value)))
}
