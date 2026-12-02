// C6 — trainer-incentive period view. Translation of design/V2-REPORT.html state 2
// (vendored auteur pack, sibling tree — design-gate: ignore). The VPP column is
// "VPP (verified complaints)" (metric id trainer-incentive-vpp-per-1000) with its
// divergence note; it never shares a header with survey VPP. Dimension is city-scoped
// on this view (METRIC-REGISTRY §Family E). No trend chart here (C5b early-returns).
import type { ReportSeriesResponse, ReportValue } from '../../api/report'
import { NEEDS_LIVE_WIRE } from '../raw/rawHelpers'
import { PeriodSeriesTable } from './PeriodSeriesTable'
import type { ReportDrill } from './reportDrill'

export const INCENTIVE_VPP_LABEL = 'VPP (verified complaints)'
export const INCENTIVE_CITY_ONLY_NOTE = 'incentive view is city-scoped'
export const INCENTIVE_NOT_WIRED = `${NEEDS_LIVE_WIRE}: verified-painful on fact table`

export function IncentiveNote() {
  return (
    <div className="rpt-note-incentive">
      <p className="rpt-note-h">Incentive period, 21st to 20th: the metric is {INCENTIVE_VPP_LABEL}.</p>
      <p className="rpt-note-p">
        Its numerator is VOC-verified complaints, not survey responses, so it is a different metric from survey VPP and never
        shares a header with it. The verified set is a strict subset of the survey set: the incentive figure reads lower than the
        operational figure for the same scope and period. Both are correct for their own purpose.
      </p>
      <p className="rpt-note-p">
        Rule (registry Family E): a row counts when Issue Identified is Painful prick or Hematoma and VOC Category is not Not A
        Complaint; survey-painful over-counts this by roughly 3×; periods run 21st → 20th. The fact table carries no
        verified-painful flag yet, so the column reads "{INCENTIVE_NOT_WIRED}". Missing values are unknown, not zero; survey VPP is never substituted.
      </p>
    </div>
  )
}

interface Props {
  data: ReportSeriesResponse
  channelValues: ReportValue[] | null
  selectedMetric: string
  onSelectMetric: (metricId: string) => void
  drill: ReportDrill
}

export function IncentiveView({ data, channelValues, selectedMetric, onSelectMetric, drill }: Props) {
  return (
    <PeriodSeriesTable
      data={data}
      periodType="incentive"
      dimension="city"
      channelValues={channelValues}
      selectedMetric={selectedMetric}
      onSelectMetric={onSelectMetric}
      drill={drill}
    />
  )
}
