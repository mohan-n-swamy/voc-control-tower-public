-- 019_extraction_violations_jsonb.sql
-- Phase 5: support multi-failure classification — one NPS comment may evidence
-- multiple (category, subcategory, severity) tuples. Persist as JSONB array.
-- Single voc_category / voc_subcategory columns kept for backward compatibility:
-- populated with violations[0] (highest-severity-first ordering).
--
-- Idempotent: IF NOT EXISTS guards on column add and index creation.

ALTER TABLE nps.extraction
    ADD COLUMN IF NOT EXISTS violations JSONB NOT NULL DEFAULT '[]'::jsonb;

-- GIN index for queries like:
--   SELECT * FROM nps.extraction WHERE violations @> '[{"voc_category":"Logistics"}]'
--   SELECT * FROM nps.extraction WHERE jsonb_path_exists(violations, '$[*] ? (@.severity >= 4)')
CREATE INDEX IF NOT EXISTS idx_extraction_violations_gin
    ON nps.extraction USING GIN (violations jsonb_path_ops);

-- Sanity ledger entry
INSERT INTO migrations.applied (name, applied_at)
VALUES ('019_extraction_violations_jsonb', NOW())
ON CONFLICT (name) DO NOTHING;
