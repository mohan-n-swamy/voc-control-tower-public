import type { CellValue } from '../../lib/export-utils'
import type { OrgKPI, LadderLevel } from '../../lib/academy-api'
import { LADDER_ORDER_ASC } from '../../lib/ladder-levels'

export const DASHBOARD_LADDER_LEVELS = LADDER_ORDER_ASC

export interface TrainingLadderSummary {
  training_id: string
  training_name: string
  by_ladder: Record<string, number>
  total: number
}

export interface TrainingLadderRow {
  trainingId: string
  trainingName: string
  counts: Record<LadderLevel, number>
  total: number
}

function safeCount(value: number | undefined): number {
  return Number.isFinite(value) && value != null ? Math.max(0, value) : 0
}

export function trainingLadderRows(items: TrainingLadderSummary[]): TrainingLadderRow[] {
  return items.map((item) => {
    const counts: Record<LadderLevel, number> = {}
    DASHBOARD_LADDER_LEVELS.forEach((level) => {
      counts[level as LadderLevel] = safeCount(item.by_ladder[level])
    })
    return {
      trainingId: item.training_id,
      trainingName: item.training_name,
      counts,
      total: safeCount(item.total),
    }
  })
}

export function trainingDetailHref(trainingId: string): string {
  return `#TrainingAcademy/course/${encodeURIComponent(trainingId)}`
}

export function departmentDetailHref(deptCode: string): string {
  return `#TrainingAcademy/departments/${encodeURIComponent(deptCode)}`
}

export interface DashboardExportDataset {
  headers: string[]
  rows: CellValue[][]
}

export interface DashboardExportDatasets {
  kpis: DashboardExportDataset
  adoption: DashboardExportDataset
  departments: DashboardExportDataset
  trainings: DashboardExportDataset
  moduleTypes: DashboardExportDataset
  ladderByTraining: DashboardExportDataset
  coursesCovered: DashboardExportDataset
}

export function dashboardExportDatasets(data: OrgKPI | null): DashboardExportDatasets {
  const assignedTotal = data ? data.enrolled_users : 0
  const withoutAssignment = data
    ? Math.max(0, data.headcount_assigned - assignedTotal)
    : 0
  const ladderRows = trainingLadderRows(data?.ladder_by_training ?? [])

  return {
    kpis: {
      headers: ['Metric', 'Count', 'Percentage', 'Detail'],
      rows: data ? [
        ['Enrolled learners', data.enrolled_users, null, `${withoutAssignment} active registered learners without LMS assignment`],
        ['Adopted', data.learners_adopted, data.pct_adopted, 'Started at least one module'],
        ['Fully complete', data.learners_completed, data.pct_completed, 'Every assigned module complete'],
        ['Not started', data.learners_not_started, null, 'Assigned with zero progress'],
        ['Average completion', null, data.avg_completion_pct, 'Mean per-person completion'],
        ['Course takeups', data.course_takeups ?? null, null, 'Distinct learner × course pairs with activity'],
      ] : [],
    },
    adoption: {
      headers: ['Status', 'Learners', 'Percentage', 'Active registered total'],
      rows: data ? [
        ['Completed all assigned', data.learners_completed_all],
        ['Doing courses', data.learners_doing],
        ['Assigned, nothing started', data.learners_not_started],
        ['Registered, no assignment', withoutAssignment],
      ].map(([status, count]) => [status, count, data.headcount_assigned > 0 ? Number(count) / data.headcount_assigned * 100 : 0, data.headcount_assigned]) : [],
    },
    coursesCovered: {
      headers: ['Courses with activity', 'Learners', 'Active registered total'],
      rows: (data?.courses_covered ?? []).map(row => [row.course_count, row.learners, data?.headcount_assigned ?? null]),
    },
    departments: {
      headers: [
        'Department code', 'Department', 'Enrolled users', 'Assigned headcount',
        'Adoption %', 'Completion %', 'Compliance %', 'Department mapped',
        'Department total', 'Mapping coverage %',
      ],
      rows: (data?.by_dept ?? []).map((department) => [
        department.dept_code,
        department.dept_name,
        department.enrolled_users,
        department.headcount_assigned,
        department.pct_adopted,
        department.pct_completed,
        department.pct_compliant,
        data?.department_coverage.known ?? null,
        data?.department_coverage.total ?? null,
        data?.department_coverage.pct_known ?? null,
      ]),
    },
    trainings: {
      headers: ['Training ID', 'Training', 'Assigned learners', 'Completion %', 'Average score'],
      rows: (data?.by_training ?? []).map((training) => [
        training.training_id,
        training.training_name,
        training.headcount_assigned,
        training.pct_completed,
        training.avg_score,
      ]),
    },
    moduleTypes: {
      headers: ['Module type', 'Module definitions', 'Assignments', 'Completed', 'Completion %', 'Average score'],
      rows: (data?.by_module_type ?? []).map((module) => [
        module.module_type,
        module.count,
        module.assignment_count,
        module.completed_count,
        module.pct_completed,
        module.avg_score,
      ]),
    },
    ladderByTraining: {
      headers: [
        'Training ID',
        'Training',
        ...DASHBOARD_LADDER_LEVELS,
        'Total',
      ],
      rows: ladderRows.map((row) => [
        row.trainingId,
        row.trainingName,
        ...DASHBOARD_LADDER_LEVELS.map((level) => row.counts[level as LadderLevel] ?? 0),
        row.total,
      ]),
    },
  }
}
