// composeEffectSentence — R43 template filler (pack/V2-EFFECT/lld.md §5; C2b).
// Values only in; prose only out. Never invents a number: an unknowable slot is
// an em dash, and neither half of the sentence is ever dropped.
// Pure: no network, no React, no store. Pinned character-for-character by
// composeEffectSentence.test.ts.
import type { SentenceSlots } from '../../api/effect'

export const EM = '—'

function n(v: number | null | undefined): string {
  return v == null ? EM : String(v)
}

/** Rates carry one decimal, so a whole-number rate never reads as a count. */
function r(v: number | null | undefined): string {
  return v == null ? EM : v.toFixed(1)
}

/**
 * State 1 — ok, both halves (SCREENS-BY-JOB:82 / prompt:49).
 * State 3 — city n-too-low (prompt:62-63) when the floor fired at a non-national scope.
 * awaiting_outcome / no_wave — the same both-half shape with em dashes; the floor bar
 * (C1) owns the REM-5 copy.
 */
export function composeEffectSentence(slots: SentenceSlots): string {
  if (slots.floor_state === 'n_too_low' && slots.city_member_n != null) {
    return (
      `${slots.scope_label}: the ${slots.cohort_type_label} cohort has ` +
      `${slots.city_member_n} members in this city; the verdict is not computed below the floor.`
    )
  }
  return (
    `${slots.scope_label}. ${slots.cohort_type_label} wave ${n(slots.wave_no)}: ` +
    `the trained group improved ${EM} ${n(slots.cohort_n)} FieldSpecialist went from ` +
    `${r(slots.cohort_before_rate)} to ${r(slots.cohort_after_rate)} per 1000 completed orders ` +
    `over ${slots.window_weeks} weeks either side of training, ` +
    `${n(slots.recurrence_k)} of ${n(slots.recurrence_n)} recurred. ` +
    `The overall rate barely moved (${r(slots.overall_before_rate)} → ${r(slots.overall_after_rate)}) ` +
    `because the ${n(slots.never_trained_n)} never trained rose from ` +
    `${r(slots.never_trained_before_rate)} to ${r(slots.never_trained_after_rate)}. ` +
    `How much of the cohort's fall is the training is interpretable only against the ` +
    `qualified-but-unselected comparator and the event-date attribution shown below.`
  )
}
