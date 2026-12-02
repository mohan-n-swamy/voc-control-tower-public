-- 171_cdr_import_callback_queue_grants.sql
-- Found 2026-07-22 via first live voc-ct-cdr-api-pull run: every CDR row failed
-- with InsufficientPrivilege "permission denied for table callback_queue".
-- cdr_import resolves / advances nps.callback_queue rows (SELECT + UPDATE +
-- INSERT, src/workers/cdr_import.py) and INSERTs TelephonyProvider.call_recording, but
-- the voc_cdr_import role only ever got nps.recording (mig 008) — callback_queue
-- and call_recording write grants were never added.
--
-- Grants (mirrors 008's voc_orchestrator grants for the same tables):
--   nps.callback_queue        SELECT, INSERT, UPDATE + queue_id seq USAGE
--   TelephonyProvider.call_recording   INSERT, UPDATE           + recording_id seq USAGE
-- (SELECT on both already held; schema USAGE on nps + TelephonyProvider already held.)
--
-- Idempotent (GRANT is fine to re-run).

BEGIN;

GRANT SELECT, INSERT, UPDATE ON nps.callback_queue TO voc_cdr_import;
GRANT USAGE ON SEQUENCE nps.callback_queue_queue_id_seq TO voc_cdr_import;

GRANT INSERT, UPDATE ON TelephonyProvider.call_recording TO voc_cdr_import;
GRANT USAGE ON SEQUENCE TelephonyProvider.call_recording_recording_id_seq TO voc_cdr_import;

INSERT INTO migrations.applied(name)
VALUES ('171_cdr_import_callback_queue_grants')
ON CONFLICT (name) DO NOTHING;

COMMIT;
