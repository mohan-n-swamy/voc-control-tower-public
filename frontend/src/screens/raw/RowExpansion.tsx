// RowExpansion.tsx — the draw detail below the fold (C4): one expanded row, reading the
// EXISTING GET /v1/draw/{request_id} (routes/draw.py:26). Absorbs E3E4Draw's content;
// E3E4Draw.tsx itself stays reachable at #e3:{request_id} until the M6 retirement sweep.
//
// PII: `patient_number_masked` is the only patient-contact string rendered. The
// reveal affordance is dashed NEEDS_LIVE_WIRE — the reveal path that exists today
// (POST /v1/specialist/{id}/reveal-pii) reveals FieldSpecialist fields, not the patient's number,
// so wiring it here would disclose the wrong person's phone under the wrong label.
//
// design-gate: ignore — pixel translation of the vendored artboard
// specs/217-specialist-360-v2/design/V2-RAW.html ("below the fold: expanded row"); no new design.
import { useApi } from '../../api/client'
import { drawUrl, type DrawDrillDown, type EnrichedRow } from '../../api/rows'
import { EM_DASH, fmtTs, NEEDS_LIVE_WIRE, REVEAL_UNWIRED_REASON, text, yesNo } from './rawHelpers'

interface Props {
  row: EnrichedRow
  index: number
  onCollapse: () => void
}

export function RowExpansion({ row, index, onCollapse }: Props): React.JSX.Element {
  const { data, loading, error } = useApi<DrawDrillDown>(drawUrl(row.request_id))

  const timeline: Array<[string, string]> = [
    ['Order created', fmtTs(row.created_at)],
    ['Slot confirmed', fmtTs(data?.scheduled_at)],
    ['FieldSpecialist assigned', EM_DASH],
    ['Reached patient', fmtTs(data?.arrived_time)],
    ['Draw started', EM_DASH],
    ['Order completed', fmtTs(row.completed_at)],
    ['Survey received', EM_DASH],
  ]
  const survey: Array<[string, string]> = [
    ['NPS', text(row.nps ?? data?.nps_score)],
    ['Needle-prick experience', text(row.needle_prick_experience)],
    ['Prick count', text(row.prick_count)],
    ['Painful prick', yesNo(row.is_painful)],
  ]
  const comment = row.feedback_comment ?? data?.nps_comment ?? null
  const masked = row.patient_number_masked

  return (
    <section className="raw-expansion" aria-label="Draw detail">
      <div className="raw-expansion-head">
        <p className="raw-expansion-title">Row {index + 1} expanded: draw detail</p>
        <span className="raw-mono raw-faint">request id {text(row.request_id)}</span>
        <button type="button" className="raw-btn" onClick={onCollapse}>
          Collapse row
        </button>
      </div>
      {error ? <p className="raw-error">Draw detail unavailable: {error}</p> : null}
      <div className="raw-expansion-grid">
        <div className="raw-card">
          <p className="raw-eyebrow">Request timeline</p>
          <div className="raw-timeline">
            {timeline.map(([label, value]) => (
              <div key={label} className="raw-timeline-step">
                <span className="raw-dot" aria-hidden="true" />
                <span className="raw-timeline-label">{label}</span>
                <span className="raw-mono raw-faint">{loading && value === EM_DASH ? EM_DASH : value}</span>
              </div>
            ))}
          </div>
          <p className="raw-note">Timestamps come from the order fact table and the draw endpoint. A step without a source timestamp reads an em dash rather than a plausible time.</p>
        </div>

        <div className="raw-card raw-card-col">
          <p className="raw-eyebrow">Survey response</p>
          <div className="raw-survey-grid">
            {survey.map(([label, value]) => (
              <div key={label}>
                <p className="raw-survey-label">{label}</p>
                <p className="raw-survey-value">{value}</p>
              </div>
            ))}
          </div>
          <div className="raw-comment">
            <p className="raw-comment-label">Free-text comment</p>
            <p className="raw-comment-text">{text(comment)}</p>
            <p className="raw-faint raw-small">Verbatim text is stored against the survey response. Narrative summaries never restate a figure from this screen.</p>
          </div>
          {data && data.voc_complaint_count > 0 ? (
            <p className="raw-small">
              VoC complaints on this request: {data.voc_complaint_count}
              {row.voc_case_id !== null ? (
                <>
                  {' · '}
                  <a href={`#case:${row.voc_case_id}`}>case {row.voc_case_id}</a>
                </>
              ) : null}
            </p>
          ) : null}
          <p className="raw-small raw-faint">
            Cohort: {text(row.cohort_name)} · wave {text(row.wave)} · trained {text(row.trained_at)} · in cohort at event: {yesNo(row.in_cohort_at_event_time)}
          </p>
        </div>

        <div className="raw-card raw-card-col raw-pii">
          <p className="raw-eyebrow">Patient number (PII)</p>
          <p className="raw-pii-number raw-mono">{text(masked)}</p>
          <button
            type="button"
            className="raw-btn raw-btn-accent raw-btn-dashed"
            aria-disabled="true"
            title={REVEAL_UNWIRED_REASON}
            onClick={e => e.preventDefault()}
          >
            Reveal patient number <span className="raw-wire-tag">{NEEDS_LIVE_WIRE}</span>
          </button>
          <p className="raw-note">Revealing writes your user id, the request id and the timestamp to the PII access log. Reveals are visible to the city head and to compliance.</p>
          <p className="raw-small raw-faint">{REVEAL_UNWIRED_REASON}</p>
          <p className="raw-small raw-faint">Reveals in the last 30 days on this request: {EM_DASH}</p>
        </div>
      </div>
    </section>
  )
}
