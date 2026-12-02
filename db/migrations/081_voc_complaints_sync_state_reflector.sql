-- 081_voc_complaints_sync_state_reflector.sql
-- 2026-05-15  M16 Phase 1c — extend sync_state.source CHECK to include
--             'reflector' so the reflect-external worker can record its
--             own watermark. Live-caught: first reflect-external run on
--             VPS hit the CHECK with `(reflector, null, ..., 0, 0, ok, null)`.
--
-- Idempotent.

BEGIN;

ALTER TABLE voc_complaints.sync_state
    DROP CONSTRAINT IF EXISTS sync_state_source_check;

ALTER TABLE voc_complaints.sync_state
    ADD CONSTRAINT sync_state_source_check
    CHECK (source = ANY (ARRAY[
        'nps_flagged'::text,
        'social'::text,
        'adhoc'::text,
        'TelephonyProvider'::text,
        'freshdesk_webhook'::text,
        'legacy_sheet'::text,
        'reflector'::text,
        'sheet_writer'::text,
        'sheet_gap_backfill'::text
    ]));

INSERT INTO migrations.applied(name)
    VALUES ('081_voc_complaints_sync_state_reflector')
    ON CONFLICT DO NOTHING;

COMMIT;
