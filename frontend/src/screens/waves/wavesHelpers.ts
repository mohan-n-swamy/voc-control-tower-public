// V2-WAVES pure helpers (C3). No React, no fetch. The sentence template is
// LOCKED (R43, design/prompts/V2-WAVES.txt:48-49): every figure is a slot,
// a null slot renders an em dash, nothing is invented client-side.
import type { CloseBody, WaveMember, WaveRow } from '../../api/waves'

export interface WaveSentenceSlots {
  wave_name: string;
  candidates_n: number | null;
  confirmed_n: number | null;
  not_selected_n: number | null;
  not_selected_below_floor_n: number | null;
  not_selected_exited_n: number | null;
  training_date: string | null;
  planned_training_date?: string | null;
  delivery_mode?: 'online' | 'in_person';
  offline_recorded_n?: number | null;
  offline_unrecorded_n?: number | null;
  offline_attended_n?: number | null;
  offline_absent_n?: number | null;
  offline_passed_n?: number | null;
  offline_failed_n?: number | null;
  offline_done_n?: number | null;
  mple_completed_n: number | null;
  mple_total_n: number | null;
  outstanding_n: number | null;
  deadline_days: number | null;
  wave_state: string | null;
}

export const DASH = "—";
const n = (v: number | null | undefined) => (v === null || v === undefined ? DASH : String(v));

function trainingDateLine(s: WaveSentenceSlots, format: (d: string | null) => string): string {
  if (s.training_date) return `Training date ${format(s.training_date)}.`;
  if (s.planned_training_date) return `Planned training date ${format(s.planned_training_date)}; actual date not recorded.`;
  return 'Training date not recorded.';
}

function trainingProgress(s: WaveSentenceSlots): string {
  if (s.delivery_mode === 'in_person') {
    return `${n(s.offline_recorded_n)} of ${n(s.confirmed_n)} have saved attendance; ${n(s.offline_unrecorded_n)} unrecorded. ` +
      `${n(s.offline_attended_n)} attended, ${n(s.offline_absent_n)} absent; ${n(s.offline_passed_n)} passed, ${n(s.offline_failed_n)} failed, ${n(s.offline_done_n)} completed without assessment.`;
  }
  return `${n(s.mple_completed_n)} of ${n(s.mple_total_n)} completed the MPLE module (latest wave per course); ` +
    `${n(s.outstanding_n)} outstanding, deadline in ${n(s.deadline_days)} days.`;
}

/** R43 — the locked one-sentence form; every figure a slot, null → em dash. */
export function composeWaveSentence(s: WaveSentenceSlots): string {
  return (
    `${s.wave_name}: ${n(s.candidates_n)} candidates, ${n(s.confirmed_n)} confirmed, ` +
    `${n(s.not_selected_n)} not selected (${n(s.not_selected_below_floor_n)} below the n floor, ` +
    `${n(s.not_selected_exited_n)} exited). ${trainingDateLine(s, d => d ?? DASH)} ` +
    `${trainingProgress(s)} ` +
    `The ${n(s.not_selected_n)} not selected form the natural comparator for this wave. ` +
    `Wave is ${s.wave_state ?? DASH}.`
  );
}

/** The verdict block renders the same slots as a headline + four bullets
 *  (design/V2-WAVES.html state 1). Same template discipline as the sentence. */
export function composeVerdictLines(s: WaveSentenceSlots): { headline: string; lines: string[] } {
  return {
    headline: `${s.wave_name} is ${(s.wave_state ?? DASH).toLowerCase()}.`,
    lines: [
      `${n(s.candidates_n)} candidates, ${n(s.confirmed_n)} confirmed, ${n(s.not_selected_n)} not selected (${n(s.not_selected_below_floor_n)} below the n floor, ${n(s.not_selected_exited_n)} exited).`,
      trainingDateLine(s, fmtDay),
      trainingProgress(s),
      `The ${n(s.not_selected_n)} not selected form the natural comparator for this wave.`,
    ],
  };
}

export const WAVE_STATE_LABEL: Record<number, string> = {
  2110: "Draft",
  2120: "Open",
  2180: "Trained",
  2150: "Closed",
};

export function pct(v: number | null | undefined): string {
  return v === null || v === undefined ? `${DASH}%` : `${v.toFixed(1)}%`;
}

export function value(v: string | number | null | undefined): string {
  return v === null || v === undefined || v === "" ? DASH : String(v);
}

const MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];

/** "15 Sep" — the design's short day form (deterministic, no ICU drift); null → em dash. */
export function fmtDay(iso: string | null | undefined): string {
  if (!iso) return DASH;
  const m = /^(\d{4})-(\d{2})-(\d{2})/.exec(iso);
  if (!m) return DASH;
  return `${Number(m[3])} ${MONTHS[Number(m[2]) - 1] ?? DASH}`;
}

/** "% (num of den)" cell — both figures shown, never a bare percentage. */
export function pctCell(p: number | null, num: number | null, den: number | null): string {
  return `${pct(p)} (${value(num)} of ${value(den)})`;
}

/** Badge palette per entity-38 badge_color code (design state 1 chips). */
export const BADGE_CLASS: Record<string, string> = {
  red: "wv-badge-danger",
  orange: "wv-badge-accent",
  magenta: "wv-badge-magenta",
  blue: "wv-badge-info",
  neutral: "wv-badge-neutral",
};

/** Close only verifies saved training; V2-LOG owns every attendance write. */
export function buildCloseBody(
  deliveryMode: "online" | "in_person",
  trainedOn: string,
  members: Pick<WaveMember, 'offline_attendance'>[],
): CloseBody | null {
  if (deliveryMode === "online") return trainedOn ? { trained_on: trainedOn } : null;
  if (!members.length || members.some(m => !hasSavedTraining(m))) return null;
  return {};
}

export function hasSavedTraining(member: Pick<WaveMember, 'offline_attendance'>): boolean {
  const a = member.offline_attendance;
  return !!a?.attended_on && (a.attended === false || (a.attended === true && ['pass', 'fail', 'done'].includes(a.result ?? '')));
}

export function waveLogHref(wave: Pick<WaveRow, 'wave_id' | 'course_name'>): string {
  return `#log/new?wave=${wave.wave_id}&course=${encodeURIComponent(wave.course_name ?? '')}`;
}

/** C6 sheet validation — mirrors the server contract exactly. */
export function notSelectedProblem(reason: string | null, text: string): string | null {
  if (!reason) return "Pick a reason.";
  if (reason === "other" && !text.trim()) return "Required when Other is chosen";
  return null;
}
