import {
  hrefAddToCandidates,
  hrefLogIntervention,
  hrefOpenRecord,
  hrefSendToVisit,
  type HeatmapSelection,
} from './heatmapLinks'

export function HeatmapHandoffs({ sel }: { sel: HeatmapSelection }) {
  return (
    <div className="hm-handoffs" role="group" aria-label="Hand-offs">
      <a className="hm-handoff" href={hrefOpenRecord(sel)}>Open record</a>
      <a className="hm-handoff" href={hrefSendToVisit(sel)}>Send to visit plan</a>
      <a className="hm-handoff" href={hrefAddToCandidates(sel)}>Add to candidates</a>
      <a className="hm-handoff" href={hrefLogIntervention(sel.specialist_id)}>Log intervention</a>
    </div>
  )
}
