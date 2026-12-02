/**
 * Adoption health bands — single canonical module, all consumers import.
 * Reconciled per C3 (specs/075-TrainingAcademy-lms-v3/components/C3-COMPLETION-BANDS.md):
 * the spec named this file `completion-colors.ts`, but every importer and the
 * data contract already use `completionColors` + snake_case keys, so this file
 * is the ONE source of truth under its existing name (see component NOTES).
 *
 * Bands per Definitions § 1:
 *  - needs_improvement: ≤70%   (#D32F2F red)
 *  - average:          71–90%  (#F57C00 orange)
 *  - good:             91–94%  (#5DBB8A teal)
 *  - excellent:       95–100%  (#17A578 green)
 *
 * Golden rule 9 — "Never a percent without its absolute": every band carries its
 * percent range bounds (min_pct / max_pct) so any rendered percentage can show
 * the band it falls in alongside its underlying count (supplied by callers from
 * the data contract, e.g. adoption_funnel[i].count).
 *
 * Single source of truth for ALL band logic across TrainingAcademy surfaces.
 * Surfaces: Dashboard adoption KPI, Departments, Explorer, LearnerProfile,
 * MeMyTeam, Manager Composer adoption card.
 */

export const COMPLETION_BANDS = [
  {
    key: "needs_improvement",
    label: "Needs improvement (0–70%)",
    color: "#D32F2F",
    min_pct: 0,
    max_pct: 70,
  },
  {
    key: "average",
    label: "Average (71–90%)",
    color: "#F57C00",
    min_pct: 71,
    max_pct: 90,
  },
  {
    key: "good",
    label: "Good (91–94%)",
    color: "#5DBB8A",
    min_pct: 91,
    max_pct: 94,
  },
  {
    key: "excellent",
    label: "Excellent (95–100%)",
    color: "#17A578",
    min_pct: 95,
    max_pct: 100,
  },
] as const;

export type CompletionBandKey = (typeof COMPLETION_BANDS)[number]["key"];
export type CompletionBand = (typeof COMPLETION_BANDS)[number];

/**
 * Classify a percentage into one of the 4 bands.
 * Bands are contiguous and gap-free: ≤70 · 71–90 · 91–94 · 95–100.
 * @param pct — a number in [0, 100] range (or any number; <0 treated as 0, non-finite as 0)
 * @returns Band object with key, label, color, min_pct, max_pct
 */
export function completionBand(pct: number): CompletionBand {
  const normalized = Number.isFinite(pct) ? pct : 0;
  if (normalized <= 70) return COMPLETION_BANDS[0];
  if (normalized <= 90) return COMPLETION_BANDS[1];
  if (normalized < 95) return COMPLETION_BANDS[2];
  return COMPLETION_BANDS[3];
}

/**
 * Get the hex color for a percentage (convenience).
 * @param pct — adoption percentage
 * @returns hex color string (#RRGGBB)
 */
export function completionColor(pct: number): string {
  return completionBand(pct).color;
}

/**
 * Get the label for a percentage (convenience).
 * @param pct — adoption percentage
 * @returns human-readable band label, e.g. "Excellent (95–100%)"
 */
export function completionLabel(pct: number): string {
  return completionBand(pct).label;
}
