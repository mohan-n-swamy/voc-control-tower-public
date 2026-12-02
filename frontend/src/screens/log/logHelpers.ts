import type { CourseKind } from "../../api/log"
import type { SessionCreateRequest } from "../../lib/offlineOutbox"
import type { AttendeeDraft } from "./PeopleStep"
import type { ReviewSaveProps } from "./ReviewSave"

export function isCompleteAttendee(a: AttendeeDraft, kind: CourseKind, maxScore: number | null): boolean {
  if (!a.ticked) return true
  if (!a.attended) return true
  if (a.score !== null && (a.score < 0 || (maxScore !== null && a.score > maxScore))) return false
  if (kind === 'non_certifying') return a.result === 'done' && Boolean(a.remark?.trim())
  return a.result === 'pass' || a.result === 'fail'
}

export function buildSessionBody(props: ReviewSaveProps, clientRef: string): SessionCreateRequest {
  return {
    client_ref: clientRef,
    place_id: props.placeId,
    place_kind: props.placeKind,
    occurred_at: props.occurredAt,
    course_name: props.courseName,
    wave_id: props.waveId ?? null,
    trainer_specialist_id: props.trainerSpecialistId,
    entry_mode: props.entryMode,
    attendees: props.attendees.map(a => ({
      specialist_id: a.specialist_id,
      attended: a.attended,
      result: a.attended ? a.result : null,
      score: a.score,
      remark: a.remark,
    })),
  }
}
