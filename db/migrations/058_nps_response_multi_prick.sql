-- 058_nps_response_multi_prick.sql
-- 2026-05-13  M8 extension — multi-prick derived flags on nps.response
--
-- Purpose
-- -------
-- Surface multi-prick events (prick_count = 'Two' / 'MoreThanTwo') as first-class
-- derived flags for:
--   1. M9 specialist stats — multi_prick_rate_per_1k per specialist
--   2. Workbench trigger — (is_multi_prick AND is_bad_nps) → case creation
--   3. Direct ad-hoc queries — no more ILIKE filtering on prick_count
--
-- 90d baseline (verified 2026-05-13):
--   prick_count distribution: One 21,552 · Two 252 · MoreThanTwo 74
--   multi_prick + bad_nps combo: 86 cases across 74 distinct specialist
--
-- Single-writer: voc_nps already owns nps.response per mig 055.
-- ----------------------------------------------------------------------------

BEGIN;

-- Add the two derived flags as STORED GENERATED columns.
-- is_multi_prick      = prick_count IN ('Two', 'MoreThanTwo')  — the broad "more than one needle" universe
-- is_extreme_multi_prick = prick_count = 'MoreThanTwo'         — the egregious 3+ pricks subset

ALTER TABLE nps.response
    ADD COLUMN IF NOT EXISTS is_multi_prick BOOLEAN
        GENERATED ALWAYS AS (prick_count IN ('Two', 'MoreThanTwo')) STORED;

ALTER TABLE nps.response
    ADD COLUMN IF NOT EXISTS is_extreme_multi_prick BOOLEAN
        GENERATED ALWAYS AS (prick_count = 'MoreThanTwo') STORED;

-- Partial indexes for fast specialist stats + workbench-trigger lookup
CREATE INDEX IF NOT EXISTS idx_response_multi_prick_specialist
    ON nps.response (specialist_id, completed_at DESC)
    WHERE is_multi_prick = TRUE;

CREATE INDEX IF NOT EXISTS idx_response_extreme_multi_prick_specialist
    ON nps.response (specialist_id, completed_at DESC)
    WHERE is_extreme_multi_prick = TRUE;

-- Workbench-trigger fast-path index: (multi-prick AND bad-NPS) recent rows
CREATE INDEX IF NOT EXISTS idx_response_multi_prick_bad_nps
    ON nps.response (completed_at DESC)
    WHERE is_multi_prick = TRUE AND is_bad_nps = TRUE;

COMMENT ON COLUMN nps.response.is_multi_prick IS
    'True if prick_count in (Two, MoreThanTwo). M9 stat surface + workbench trigger.';
COMMENT ON COLUMN nps.response.is_extreme_multi_prick IS
    'True if prick_count = MoreThanTwo (3+ pricks). Egregious subset.';

INSERT INTO migrations.applied(name) VALUES ('058_nps_response_multi_prick') ON CONFLICT DO NOTHING;

COMMIT;
