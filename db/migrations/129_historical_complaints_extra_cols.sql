-- 129_historical_complaints_extra_cols.sql
-- Add extra_cols JSONB to capture all unnamed/overflow columns from VOC sheets.
-- Unnamed cols 28-53 = subcategory dropdown lists (taxonomy reference per row).
-- Cols 55+ = additional RCA tags and secondary per-row values.

BEGIN;

ALTER TABLE analysis.historical_complaints
  ADD COLUMN IF NOT EXISTS extra_cols JSONB;

INSERT INTO migrations.applied(name)
VALUES ('129_historical_complaints_extra_cols')
    ON CONFLICT DO NOTHING;

COMMIT;
