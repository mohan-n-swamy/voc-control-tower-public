-- 090_voc_complaints_sync_state_partial.sql
-- 2026-05-15  M16 Phase 1c — extend sync_state.last_run_status CHECK to
--             include 'partial' so the reflector can record runs where
--             SOME event types emitted and others skipped (deferred or
--             permission-denied). Live-caught: every reflect-external run on
--             VPS hit CHECK with `last_run_status='partial'` and rolled back
--             the watermark UPSERT, leaving the reflector watermark stuck at
--             the pre-1c bootstrap value.
--
-- Pattern: mirrors 081_voc_complaints_sync_state_reflector.sql (the earlier
-- CHECK extension on the same column family).
--
-- Idempotent — re-runnable.

BEGIN;

ALTER TABLE voc_complaints.sync_state
    DROP CONSTRAINT IF EXISTS sync_state_last_run_status_check;

ALTER TABLE voc_complaints.sync_state
    ADD CONSTRAINT sync_state_last_run_status_check
    CHECK (last_run_status = ANY (ARRAY[
        'ok'::text,
        'error'::text,
        'running'::text,
        'partial'::text
    ]));

INSERT INTO migrations.applied(name)
    VALUES ('090_voc_complaints_sync_state_partial')
    ON CONFLICT DO NOTHING;

COMMIT;
