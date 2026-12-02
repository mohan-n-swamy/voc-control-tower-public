-- 167_nps_response_source_created_index.sql
-- 2026-07-21  Index nps.response(source_created_at) for per-metric painful/mpp
--             windows (canonical WBR: bucket painful/mpp by survey CREATED_AT,
--             not completed_at). Only idx_nps_response_completed existed before;
--             autosave-aware painful counts now scan source_created_at.
--
-- Rollback: 167_nps_response_source_created_index.down.sql
-- ----------------------------------------------------------------------------
BEGIN;

CREATE INDEX IF NOT EXISTS idx_nps_response_source_created
    ON nps.response (source_created_at DESC);

INSERT INTO migrations.applied(name)
VALUES ('167_nps_response_source_created_index')
    ON CONFLICT DO NOTHING;
COMMIT;
