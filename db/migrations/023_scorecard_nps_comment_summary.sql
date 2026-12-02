-- 023_scorecard_nps_comment_summary.sql
--
-- Stage 0 — every-NPS LLM summarization persistence.
-- Adds latest_nps_comment_summary JSONB to specialist.scorecard.
-- Written by the nps_comment_extract worker (runs as voc_orchestrator role —
-- same container/DSN as voc-orchestrator per architecture note in 022 header
-- and LLD §11).
--
-- Column contract:
--   latest_nps_comment_summary JSONB — nullable; populated by nps_comment_extract
--   after each Stage-0 LLM batch call. Shape mirrors the layered ExtractionResult
--   extension (HLD §3.0a): voc_category, voc_subcategory, mentioned_violations,
--   sentiment, theme, contains_suggestion, suggestion_text, summary_text,
--   matched_coc_ids, overall_confidence. Keyed on request_id (scorecard PK).
--
-- GIN index: supports queries of the form:
--   ... WHERE latest_nps_comment_summary @> '{"sentiment":"negative"}'
--   ... WHERE latest_nps_comment_summary->>'voc_category' = 'Sample Collection'
--   jsonb_path_exists(latest_nps_comment_summary, '$.matched_coc_ids[*]')
--
-- Grants:
--   voc_orchestrator — UPDATE (SELECT already granted in 008; new column writable
--   by the nps_comment_extract worker that runs under this role).
--
-- Must NOT drop / rename any existing scorecard column.
-- Idempotent: ADD COLUMN IF NOT EXISTS; CREATE INDEX IF NOT EXISTS.

ALTER TABLE specialist.scorecard
    ADD COLUMN IF NOT EXISTS latest_nps_comment_summary JSONB;

-- GIN index for structured queries on the JSONB payload
CREATE INDEX IF NOT EXISTS idx_scorecard_nps_summary_gin
    ON specialist.scorecard USING GIN (latest_nps_comment_summary jsonb_path_ops);

-- Grant UPDATE to voc_orchestrator for the nps_comment_extract worker path.
-- SELECT was already granted to voc_orchestrator in 008_roles_and_grants.sql
-- (GRANT SELECT ON ALL TABLES IN SCHEMA specialist TO voc_orchestrator).
-- We need UPDATE on the table (column-level update grants aren't available in
-- standard psql GRANT syntax; table-level UPDATE is the minimal addition here).
GRANT UPDATE ON specialist.scorecard TO voc_orchestrator;

-- Sanity check
DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1
        FROM information_schema.columns
        WHERE table_schema = 'specialist'
          AND table_name = 'scorecard'
          AND column_name = 'latest_nps_comment_summary'
    ) THEN
        RAISE EXCEPTION '023: latest_nps_comment_summary column NOT found on specialist.scorecard after migration — investigate.';
    ELSE
        RAISE NOTICE '023: specialist.scorecard.latest_nps_comment_summary JSONB added and GIN-indexed.';
    END IF;
END $$;

-- Record in migrations.applied (idempotency ledger)
INSERT INTO migrations.applied (name, applied_at)
VALUES ('023_scorecard_nps_comment_summary', NOW())
ON CONFLICT (name) DO NOTHING;
