export type LogVariant = 'field' | 'training_centre' | 'empty_roster' | 'offline'

export type LogSlots = {
  'place-label'?: string | number | null
  'occurred-label'?: string | number | null
  'course-label'?: string | number | null
  'trainer-name'?: string | number | null
  'trainer-emp-id'?: string | number | null
  'present-n'?: string | number | null
  'tested-n'?: string | number | null
  'passed-n'?: string | number | null
  'failed-n'?: string | number | null
  'queued-n'?: string | number | null
  'synced-n'?: string | number | null
  'last-sync-time'?: string | number | null
  'added-n'?: string | number | null
  'pending-n'?: string | number | null
}

const dash = '—'
const v = (slots: LogSlots, key: keyof LogSlots): string => {
  const value = slots[key]
  return value === undefined || value === null || value === '' ? dash : String(value)
}

export function composeLogSentence(variant: LogVariant, slots: LogSlots = {}): string {
  if (variant === 'empty_roster') return 'No FieldSpecialist are at this hub today. Pick another place or search a name.'
  if (variant === 'offline') return 'No signal. Saves are queued on this device and will sync when signal returns; nothing is lost.'
  if (variant === 'training_centre') {
    return `Training centre · ${v(slots, 'occurred-label')} · ${v(slots, 'course-label')} · trainer ${v(slots, 'trainer-name')} (${v(slots, 'trainer-emp-id')}). ${v(slots, 'added-n')} people added; results pending for ${v(slots, 'pending-n')}.`
  }
  return `${v(slots, 'place-label')} · ${v(slots, 'occurred-label')} · ${v(slots, 'course-label')} · trainer ${v(slots, 'trainer-name')} (${v(slots, 'trainer-emp-id')}). ${v(slots, 'tested-n')} of ${v(slots, 'present-n')} present were tested: ${v(slots, 'passed-n')} passed, ${v(slots, 'failed-n')} failed. ${v(slots, 'queued-n')} saves queued, ${v(slots, 'synced-n')} synced.`
}
