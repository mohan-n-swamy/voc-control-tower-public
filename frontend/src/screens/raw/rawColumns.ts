// rawColumns.ts — the ten column groups, field names and order verbatim from the slice
// lld §2 (C1). Pure data: label · kind · cell reader. Rendered by RawRowsTable.tsx.
import type { EnrichedRow } from '../../api/rows'
import { ageCell, fmtTs, NO_HMO_TEXT, segmentCell, text, yesNo } from './rawHelpers'

export type Kind = 'mono' | 'strong' | 'end' | ''

export interface Col {
  label: string
  kind: Kind
  cell: (r: EnrichedRow) => string
}

export interface Group {
  label: string
  cols: Col[]
}

const c = (label: string, cell: (r: EnrichedRow) => string, kind: Kind = ''): Col => ({ label, kind, cell })

/** Ten groups (design/V2-RAW.html GROUPS + COLS). Leadership: the fact table carries one
 *  "Area / Logistic Manager" position (R38), so the mock's two manager columns render
 *  as the position's name and emp id. */
export const GROUPS: Group[] = [
  {
    label: 'Event',
    cols: [
      c('Request id', r => text(r.request_id), 'mono'),
      c('Alnum id', r => text(r.alnum_request_id), 'mono'),
      c('Created', r => fmtTs(r.created_at)),
      c('Completed', r => fmtTs(r.completed_at)),
      c('e-date', r => text(r.e_date), 'end'),
    ],
  },
  {
    label: 'FieldSpecialist',
    cols: [
      c('FieldSpecialist id', r => text(r.specialist_id), 'mono'),
      c('Emp id', r => text(r.emp_id), 'mono'),
      c('Name', r => text(r.name)),
      c('Tenure (mo)', r => text(r.tenure_months)),
      c('DOJ', r => text(r.doj), 'end'),
    ],
  },
  {
    label: 'Placement',
    cols: [
      c('Hub', r => text(r.hub_name), 'strong'),
      c('City', r => text(r.city)),
      c('Channel', r => text(r.channel)),
      c('Collection type', r => text(r.collection_type), 'end'),
    ],
  },
  {
    label: 'Leadership',
    cols: [
      c('HMO', r => (r.hmo_name === null ? NO_HMO_TEXT : text(r.hmo_name))),
      c('HMO emp id', r => text(r.hmo_emp_id), 'mono'),
      c('Area / Logistic Manager', r => text(r.area_manager_name)),
      c('Manager emp id', r => text(r.area_manager_emp_id), 'end'),
    ],
  },
  {
    label: 'Signal',
    cols: [
      c('NPS', r => text(r.nps)),
      c('Needle-prick experience', r => text(r.needle_prick_experience)),
      c('Prick count', r => text(r.prick_count)),
      c('Painful', r => yesNo(r.is_painful), 'strong'),
      c('MPP', r => yesNo(r.is_mpp)),
      c('NPS ≤ 3', r => yesNo(r.nps_lte3)),
      c('Hematoma', r => yesNo(r.is_hematoma)),
      c('Comment', r => text(r.feedback_comment), 'end'),
    ],
  },
  {
    label: 'Patient',
    cols: [c('Age', r => ageCell(r)), c('Segment', r => segmentCell(r), 'end')],
  },
  {
    label: 'Governance',
    cols: [c('Grooming count', r => text(r.grooming_violation_count)), c('Issue type', r => text(r.penalty_issue_type), 'end')],
  },
  {
    label: 'Complaint',
    cols: [c('Case id', r => text(r.voc_case_id), 'mono'), c('Status', r => text(r.case_status), 'end')],
  },
  {
    label: 'Cohort',
    cols: [
      c('Cohort', r => text(r.cohort_name)),
      c('Wave', r => text(r.wave)),
      c('Trained at', r => text(r.trained_at)),
      c('In cohort at event', r => yesNo(r.in_cohort_at_event_time), 'end'),
    ],
  },
  {
    label: 'PII',
    cols: [c('Patient number', r => text(r.patient_number_masked), 'mono'), c('Reveal', () => 'reveal')],
  },
]

export const COLUMN_COUNT = GROUPS.reduce((n, g) => n + g.cols.length, 0)
