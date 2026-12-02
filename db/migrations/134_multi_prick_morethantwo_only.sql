-- 134_multi_prick_morethantwo_only.sql
-- 2026-06-23  Redefine is_multi_prick = prick_count = 'MoreThanTwo' (3+ pricks ONLY).
--
-- Why
-- ---
-- Mig 058 defined is_multi_prick = prick_count IN ('Two','MoreThanTwo'). Business
-- definition of MPP (Multiple Prick) is MoreThanTwo ONLY — 'Two' is NOT a multiple
-- prick. The broad column over-counted MPP everywhere it feeds a metric:
--   hub_org_api mpp_per_1k · specialist_360 MP count/per-1000 (composition_v2, export,
--   full_detail, specialist) · workbench Multi-prick flag label.
-- Confirmed with Mohan 2026-06-23: MPP = MoreThanTwo only, per 1000 orders.
--
-- is_extreme_multi_prick (= 'MoreThanTwo', mig 058) already held the correct value;
-- after this migration is_multi_prick == is_extreme_multi_prick. The extreme column
-- is kept (callers in voc_complaints_aggregator + composition_v2 still read it);
-- it is now redundant-but-harmless.
--
-- GENERATED columns can't be ALTERed in place — drop + re-add, recreating the
-- dependent partial indexes. Surgical; idempotent (IF EXISTS / IF NOT EXISTS).
--
-- Scope: nps.response + nps.callback_queue (mig 059 carries the same broad def).
-- ----------------------------------------------------------------------------

BEGIN;

-- ── nps.response ────────────────────────────────────────────────────────────
-- Drop dependent indexes first (they reference the generated column).
DROP INDEX IF EXISTS nps.idx_response_multi_prick_specialist;
DROP INDEX IF EXISTS nps.idx_response_multi_prick_bad_nps;

ALTER TABLE nps.response DROP COLUMN IF EXISTS is_multi_prick;
ALTER TABLE nps.response
    ADD COLUMN is_multi_prick BOOLEAN
        GENERATED ALWAYS AS (prick_count = 'MoreThanTwo') STORED;

CREATE INDEX IF NOT EXISTS idx_response_multi_prick_specialist
    ON nps.response (specialist_id, completed_at DESC)
    WHERE is_multi_prick = TRUE;
CREATE INDEX IF NOT EXISTS idx_response_multi_prick_bad_nps
    ON nps.response (completed_at DESC)
    WHERE is_multi_prick = TRUE AND is_bad_nps = TRUE;

COMMENT ON COLUMN nps.response.is_multi_prick IS
    'True if prick_count = MoreThanTwo (3+ pricks). Redefined 2026-06-23 (mig 134) '
    'from the broad Two-OR-MoreThanTwo def — MPP business metric is MoreThanTwo only.';

-- ── nps.callback_queue (mig 059) ────────────────────────────────────────────
DROP INDEX IF EXISTS nps.idx_callback_queue_multi_prick;

ALTER TABLE nps.callback_queue DROP COLUMN IF EXISTS is_multi_prick;
ALTER TABLE nps.callback_queue
    ADD COLUMN is_multi_prick BOOLEAN
        GENERATED ALWAYS AS (prick_count = 'MoreThanTwo') STORED;

CREATE INDEX IF NOT EXISTS idx_callback_queue_multi_prick
    ON nps.callback_queue (scheduled_at DESC)
    WHERE is_multi_prick = TRUE;

COMMENT ON COLUMN nps.callback_queue.is_multi_prick IS
    'True if prick_count = MoreThanTwo (3+ pricks). Redefined 2026-06-23 (mig 134).';

INSERT INTO migrations.applied(name) VALUES ('134_multi_prick_morethantwo_only') ON CONFLICT DO NOTHING;

COMMIT;
