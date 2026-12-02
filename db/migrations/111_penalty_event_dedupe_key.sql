-- 111_penalty_event_dedupe_key.sql
-- 2026-05-17 (evening) — Single-source-of-truth dedupe on penalty.event.
--
-- Background: both penalty_sync_scheduler (SF) and penalty_sheet_sync (gsheet)
-- write to penalty.event. Same (specialist_id, penalty_date, category, reason)
-- often appears in BOTH sources for the same real-world violation. Mohan rule
-- (2026-05-17): same specialist + same date + same penalty = one row.
--
-- This migration:
--   1. Replaces the old (source, source_natural_id) UNIQUE with a new
--      UNIQUE on (specialist_id, penalty_date, category, reason).
--   2. Adds source_natural_id index (was implicit in old constraint, lost on drop).
--   3. NOTE: workers must already have been updated to use the new ON CONFLICT
--      target; this migration is gated by the historical dedupe tool having
--      run first (tools/penalty_event_dedupe.py).
--
-- Worker contract post-mig:
--   scheduler  : INSERT ... ON CONFLICT (specialist_id, penalty_date, category, reason) DO UPDATE
--                (scheduler always wins — overrides existing sheet row)
--   sheet      : INSERT ... ON CONFLICT (specialist_id, penalty_date, category, reason) DO NOTHING
--                (sheet never overrides — losing the race is fine)
--
-- Idempotent: ledger entry on conflict do nothing.

BEGIN;

-- Pre-flight: confirm dedupe tool ran (else this migration will fail).
DO $$
DECLARE
  dup_count INTEGER;
BEGIN
  SELECT COUNT(*) - COUNT(DISTINCT (specialist_id, penalty_date, category, reason))
    INTO dup_count
    FROM penalty.event;
  IF dup_count > 0 THEN
    RAISE EXCEPTION 'penalty.event still has % duplicate rows on (specialist_id, penalty_date, category, reason); run tools/penalty_event_dedupe.py first', dup_count;
  END IF;
END $$;

-- 1) Drop the old (source, source_natural_id) UNIQUE.
ALTER TABLE penalty.event
  DROP CONSTRAINT IF EXISTS event_source_source_natural_id_key;

-- 2) Replace with the new UNIQUE on the dedupe key.
ALTER TABLE penalty.event
  ADD CONSTRAINT event_specialist_date_category_reason_key
  UNIQUE (specialist_id, penalty_date, category, reason);

-- 3) Index source_natural_id for re-sync lookups (was free under old constraint).
CREATE INDEX IF NOT EXISTS event_source_natural_id_idx
  ON penalty.event (source, source_natural_id);

INSERT INTO migrations.applied(name)
  VALUES ('111_penalty_event_dedupe_key')
  ON CONFLICT DO NOTHING;

COMMIT;
