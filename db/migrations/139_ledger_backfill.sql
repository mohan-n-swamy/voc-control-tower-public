-- 139_ledger_backfill.sql
-- Reconcile migrations.applied with reality: 11 migrations whose schema effects
-- ARE present in the live DB were never recorded in the ledger (their `name` rows
-- are missing). This caused `ops/migrate.sh` to RE-ATTEMPT them — and die on
-- 108_order_patient_surrogate_pk, whose non-transactional `DROP CONSTRAINT … pkey`
-- partially ran (dropped the PK before the run aborted; PK restored 2026-06-29).
--
-- Each name below was verified APPLIED against live schema on 2026-06-29 (table/
-- column/grant/owner present) BEFORE being recorded here — so this only fixes the
-- ledger, it does NOT re-run any DDL. Pure INSERT, idempotent (ON CONFLICT DO NOTHING).
--
-- Verification evidence (2026-06-29):
--   033 orders.ingest_run table exists · 035 feedback_pick top3 cols exist ·
--   037/127/131/132/133 grants present · 107 specialist.person_link exists ·
--   108 surrogate cols + unique + index present (PK restored separately) ·
--   109 sentinel customer row exists · 130 request_journey.event owner = voc_request_journey
--
-- This does NOT make migrate.sh safe to run end-to-end (108 remains non-idempotent
-- on a fresh DB) — but on THIS DB, every pre-139 migration is now ledger-recorded,
-- so migrate.sh will [skip] them all.

BEGIN;

INSERT INTO migrations.applied (name, applied_at)
VALUES
  ('033_orders_ingest_run',                      NOW()),
  ('035_feedback_pick_top3',                     NOW()),
  ('037_specialist_event_update_grant',              NOW()),
  ('107_specialist_person_link',                     NOW()),
  ('108_order_patient_surrogate_pk',             NOW()),
  ('109_uncallable_sentinel_customer',           NOW()),
  ('127_llm_extract_callback_queue_grant',       NOW()),
  ('130_request_journey_event_owner_to_writer',  NOW()),
  ('131_ozonetel_request_journey_read',          NOW()),
  ('132_case_action_delete_grant',               NOW()),
  ('133_customer_360_journey_update_grant',      NOW())
ON CONFLICT (name) DO NOTHING;

-- Normalize the only two ledger rows that carried a '.sql' suffix (096/097) to the
-- suffix-less form every other row + migrate.sh use (migrate.sh strips .sql when
-- computing `name`, so the suffixed rows never matched → it re-ran them each time).
INSERT INTO migrations.applied (name, applied_at)
SELECT regexp_replace(name, '\.sql$', ''), applied_at
  FROM migrations.applied
 WHERE name IN ('096_cdr_import_row_call_fields.sql','097_cdr_transcript.sql')
ON CONFLICT (name) DO NOTHING;
DELETE FROM migrations.applied
 WHERE name IN ('096_cdr_import_row_call_fields.sql','097_cdr_transcript.sql');

INSERT INTO migrations.applied (name, applied_at)
VALUES ('139_ledger_backfill', NOW())
ON CONFLICT (name) DO NOTHING;

COMMIT;
