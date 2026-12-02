/**
 * Ladder levels — single source of truth for all four rungs.
 *
 * NEVER hardcode ladder definitions in screen components.
 * ALWAYS import from here.
 * NEVER index by position; use the rung_id (string) as the key.
 */

export enum RungeID {
  EXPERT_CERTIFIED = "expert_certified",
  COMPLETED = "completed",
  INCOMPLETE = "incomplete",
  NOT_STARTED = "not_started",
}

export interface LadderRung {
  rung_id: RungeID | string;
  label: string;
  colour: string;
  explainer: string;
  rank: number; // internal only, never shown
}

export const LADDER_RUNGES: Record<string, LadderRung> = {
  [RungeID.EXPERT_CERTIFIED]: {
    rung_id: RungeID.EXPERT_CERTIFIED,
    label: "Expert Certified",
    colour: "#17A578",
    explainer: "All content and assessments done, every assessment scored ≥95%",
    rank: 3,
  },
  [RungeID.COMPLETED]: {
    rung_id: RungeID.COMPLETED,
    label: "Completed",
    colour: "#F7941D",
    explainer: "All content and assessments done, anything below 95%",
    rank: 2,
  },
  [RungeID.INCOMPLETE]: {
    rung_id: RungeID.INCOMPLETE,
    label: "Incomplete",
    colour: "#F57C00",
    explainer: "Any activity, content or assessments still open",
    rank: 1,
  },
  [RungeID.NOT_STARTED]: {
    rung_id: RungeID.NOT_STARTED,
    label: "Not Started",
    colour: "#98A0A6",
    explainer: "Assigned, zero activity",
    rank: 0,
  },
};

// Keyed by rung_id string, never by position
export const getLadderRung = (rungId: string): LadderRung => {
  const rung = LADDER_RUNGES[rungId];
  if (!rung) throw new Error(`Unknown rung_id: ${rungId}`);
  return rung;
};

export const getAllRunges = (): LadderRung[] =>
  Object.values(LADDER_RUNGES).sort((a, b) => b.rank - a.rank);

// FORBIDDEN: never use positional indexing
// BAD: const rung = ALL_RUNGES[0]; // position 0 is NOT guaranteed to be Expert Certified
// GOOD: const rung = getLadderRung('expert_certified');

// ---- Backwards compatibility exports (derived from LADDER_RUNGES) ----
// These are exported for use by existing code (academy-api.ts re-exports for screens).
// NEW code should use getLadderRung() and LADDER_RUNGES directly.

/** PRD §5 / LLD §2 — exclusive lower bound for Certified (score > value). */
export const CERTIFIED_MIN_SCORE = 90

/** PRD §5 / LLD §2 — inclusive lower bound for Completed with Distinction. */
export const DISTINCTION_MIN_SCORE = 80

/** LLD §3 — days-to-expiry window that surfaces "Expiring Soon". */
export const EXPIRING_WINDOW_DAYS = 30

/** Backwards-compatible type for legacy imports. */
export type LadderLevel = RungeID | string

/** Backwards-compatible interface for legacy imports. */
export interface LadderLevelDefinition {
  level: LadderLevel
  label: string
  color: string
  tint: string
  description: string
  sort_order: number
}

/** Backwards-compatible validity state type. */
export type ValidityState = 'Valid' | 'Expiring Soon' | 'Expired'

/** Legacy LADDER_LEVELS export (array form, derived from LADDER_RUNGES). */
export const LADDER_LEVELS: LadderLevelDefinition[] = [
  {
    level: 'expert_certified',
    label: 'Expert Certified',
    color: '#17A578',
    tint: '#E5F7F1',
    description: 'All modules done, all assessments above the certified threshold',
    sort_order: 0,
  },
  {
    level: 'completed',
    label: 'Completed',
    color: '#F7941D',
    tint: '#FEF1E1',
    description: 'All modules done, assessments below the certified threshold',
    sort_order: 1,
  },
  {
    level: 'incomplete',
    label: 'Incomplete',
    color: '#F57C00',
    tint: '#FDEBD7',
    description: 'Course started or content done, ≥1 assessment pending',
    sort_order: 2,
  },
  {
    level: 'not_started',
    label: 'Not Started',
    color: '#98A0A6',
    tint: '#F1F2F3',
    description: 'Assigned with zero learning activity',
    sort_order: 3,
  },
]

/** O(1) color lookup for badge chips. Unknown level → not_started grey. */
export const LADDER_COLOR: Record<string, string> = Object.fromEntries(
  LADDER_LEVELS.map((l) => [l.level, l.color]),
)

/** O(1) tint lookup for badge backgrounds. */
export const LADDER_TINT: Record<string, string> = Object.fromEntries(
  LADDER_LEVELS.map((l) => [l.level, l.tint]),
)

/** Best → worst ordering (Departments.tsx count strip). */
export const LADDER_ORDER: LadderLevel[] = LADDER_LEVELS.map((l) => l.level)

/** Worst → best ordering (dashboard stack bars / CSV columns). */
export const LADDER_ORDER_ASC: LadderLevel[] = [...LADDER_ORDER].reverse()

/** Display label lookup. Unknown level → raw key. */
export const LADDER_LABEL: Record<string, string> = Object.fromEntries(
  LADDER_LEVELS.map((l) => [l.level, l.label]),
)

/** Description lookup, keyed by rung_id. Unknown level → empty string.
 *  Screens MUST use this rather than hardcoding `level === 'Certified' ? …`
 *  literals — those retired with mig-177 and silently match nothing. */
export const LADDER_DESCRIPTION: Record<string, string> = Object.fromEntries(
  LADDER_LEVELS.map((l) => [l.level, l.description]),
)

/** Validity chip colors (not in ladder legend; used by profile / shortlist). */
export const VALIDITY_COLOR: Record<string, string> = {
  Valid: 'var(--grn)',
  'Expiring Soon': 'var(--status-warning)',
  Expired: 'var(--status-error)',
}

/**
 * Thresholds map shape matching LLD §1.13 LegendResponse.thresholds keys
 * (constant NAMES, not snake_case fields — C5 `thresholds_map()`).
 */
export function thresholdsMap(): {
  CERTIFIED_MIN_SCORE: number
  DISTINCTION_MIN_SCORE: number
} {
  return {
    CERTIFIED_MIN_SCORE: CERTIFIED_MIN_SCORE,
    DISTINCTION_MIN_SCORE: DISTINCTION_MIN_SCORE,
  }
}
