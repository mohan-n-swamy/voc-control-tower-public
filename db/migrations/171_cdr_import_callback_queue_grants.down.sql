-- 171_cdr_import_callback_queue_grants.down.sql
-- Rollback: revoke the write grants added by 171 (restores prior state:
-- voc_cdr_import had SELECT on TelephonyProvider.call_recording, nothing on
-- nps.callback_queue).

BEGIN;

REVOKE INSERT, UPDATE ON TelephonyProvider.call_recording FROM voc_cdr_import;
REVOKE USAGE ON SEQUENCE TelephonyProvider.call_recording_recording_id_seq FROM voc_cdr_import;

REVOKE SELECT, INSERT, UPDATE ON nps.callback_queue FROM voc_cdr_import;
REVOKE USAGE ON SEQUENCE nps.callback_queue_queue_id_seq FROM voc_cdr_import;

DELETE FROM migrations.applied
WHERE name = '171_cdr_import_callback_queue_grants';

COMMIT;
