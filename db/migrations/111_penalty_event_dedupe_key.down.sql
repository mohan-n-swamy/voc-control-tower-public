-- Down for 111_penalty_event_dedupe_key.sql

BEGIN;
ALTER TABLE penalty.event
  DROP CONSTRAINT IF EXISTS event_specialist_date_category_reason_key;
DROP INDEX IF EXISTS penalty.event_source_natural_id_idx;
-- NOTE: not restoring the old (source, source_natural_id) UNIQUE — would
-- fail if any duplicates landed under the new regime. Operator can recreate
-- manually if reverting.
DELETE FROM migrations.applied WHERE name = '111_penalty_event_dedupe_key';
COMMIT;
