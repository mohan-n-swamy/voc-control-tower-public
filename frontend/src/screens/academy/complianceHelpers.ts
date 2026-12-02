/**
 * complianceHelpers.ts — pure functions for compliance report screen (C5f).
 *
 * No React, no fetch. Provides:
 * - benchmarkColor(): color coding for percentages against 95% bar
 *
 * Unit tests: complianceHelpers.test.ts (boundaries at 69.9/70/94.9/95/100)
 */

/**
 * Benchmark colour for a percentage against the 95% completion bar.
 * - ≥95: green (#17A578) — meets the bar
 * - 70–94: amber (#F7941D) — below the bar
 * - <70: red (#D32F2F) — immediate action
 *
 * @param pct - percentage (0–100)
 * @returns hex colour code
 */
export function benchmarkColor(pct: number): string {
  if (pct >= 95) return '#17A578'   // meets the bar
  if (pct >= 70) return '#F7941D'   // below the bar
  return '#D32F2F'                  // immediate action
}
