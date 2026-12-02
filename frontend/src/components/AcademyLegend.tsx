/**
 * // polish-exempt: static legend; fetching screens own loading and error states
 * AcademyLegend — shared 5-rung ladder legend strip (PRD F18, ui-flow.md §flow).
 *
 * Embedded on every TrainingAcademy screen (S1–S7). Renders the `.legend` pill from
 * design/TrainingAcademy.css with one `.lchip` per level (color swatch `.lchip i` +
 * level name). Colors + descriptions come from C15 LADDER_LEVELS (generated
 * from config constants — PRD §5 no-drift). When a screen has fetched the live
 * GET /v1/TrainingAcademy/legend response (C15 LegendResponse.levels), pass it via
 * `levels` to override the offline fallback. This component never fetches.
 *
 * Mobile (F38 ≤640px): `.legend { flex-wrap:wrap; max-width:100% }` already
 * handles reflow; this component adds no fixed widths.
 *
 * No PII. No fetch. No state. Pure render of props.
 *
 * Prop surface (C16-owned): { levels?, className? } — both optional.
 * C19 sketch { className? } is a subset; live screens may pass levels.
 */
import { LADDER_LEVELS, type LadderLevelDefinition } from '../lib/ladder-levels'

/** design/TrainingAcademy.css `.legend` — single token; PC3 greps this constant. */
const LEGEND_ROOT_CLASS = 'legend'

interface AcademyLegendProps {
  /**
   * Levels to render, sorted best-first (sort_order asc). Defaults to the
   * C15 offline constant LADDER_LEVELS (5 rungs). Screens that fetched
   * GET /v1/TrainingAcademy/legend pass `legend.levels` here.
   */
  levels?: LadderLevelDefinition[]
  /** Optional extra className for layout wrappers (subset used by C19). */
  className?: string
}

export function AcademyLegend({
  levels = LADDER_LEVELS,
  className,
}: AcademyLegendProps) {
  const items = [...levels].sort((a, b) => a.sort_order - b.sort_order)
  const rootClass = className
    ? `${LEGEND_ROOT_CLASS} ${className}`
    : LEGEND_ROOT_CLASS
  return (
    <div className={rootClass} role="list" aria-label="Achievement ladder: people distribution by course outcome">
      <span className="lt">ACHIEVEMENT LADDER</span>
      {items.map((l) => (
        <span
          key={l.level}
          className="lchip"
          role="listitem"
          title={l.description}
        >
          <i style={{ background: l.color }} aria-hidden="true" />
          {l.level}
        </span>
      ))}
    </div>
  )
}
