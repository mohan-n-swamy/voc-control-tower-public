-- 081_voc_complaints_sync_state_reflector.down.sql
-- Restore original 6-value CHECK; reflector + sheet_writer + sheet_gap_backfill
-- watermark rows will violate after revert.

BEGIN;

DELETE FROM voc_complaints.sync_state
    WHERE source IN ('reflector', 'sheet_writer', 'sheet_gap_backfill');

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
        'legacy_sheet'::text
    ]));

DELETE FROM migrations.applied WHERE name = '081_voc_complaints_sync_state_reflector';

COMMIT;
