-- 061_ozonetel_init.down.sql
-- Reverse migration. Moves TelephonyProvider.{call_recording,transcript} back to nps.* with
-- original table names. Drops TelephonyProvider.call_summary (paid LLM data — verify
-- backup before running this).

BEGIN;

-- 1. Drop the new call_summary table (LOSES Claude-generated narratives — confirm pg_dump first)
DROP TABLE IF EXISTS TelephonyProvider.call_summary CASCADE;

-- 2. Move tables back to nps schema with original names
ALTER TABLE TelephonyProvider.transcript SET SCHEMA nps;

ALTER TABLE TelephonyProvider.call_recording RENAME TO recording;
ALTER SEQUENCE TelephonyProvider.call_recording_recording_id_seq RENAME TO recording_recording_id_seq;
ALTER TABLE TelephonyProvider.recording SET SCHEMA nps;

-- 3. Restore original ownership (postgres or original owner)
-- (No explicit ALTER OWNER needed — moving back doesn't change owner; voc_telephony still owns.
--  Original mig 004 didn't ALTER OWNER, so leaving as voc_telephony-owned in nps schema is fine
--  for rollback purposes. Re-grant to legacy writers if rollback is the long-term state.)

GRANT SELECT, INSERT, UPDATE ON nps.recording  TO voc_cdr_import;
GRANT SELECT, INSERT, UPDATE ON nps.transcript TO voc_stt_worker;
GRANT USAGE ON SEQUENCE nps.recording_recording_id_seq TO voc_cdr_import;
GRANT USAGE ON SEQUENCE nps.transcript_transcript_id_seq TO voc_stt_worker;

-- 4. Drop schema + role
-- voc_telephony may still OWN the moved tables (now back in nps schema) and any sequences.
-- Reassign ownership before dropping the role; PG refuses DROP ROLE if it owns objects.
REASSIGN OWNED BY voc_telephony TO postgres;
DROP OWNED BY voc_telephony;  -- removes any remaining privileges (GRANTs, default privileges)

DROP SCHEMA IF EXISTS TelephonyProvider CASCADE;

DO $$
BEGIN
  IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'voc_telephony') THEN
    DROP ROLE voc_telephony;
  END IF;
END
$$;

DELETE FROM migrations.applied WHERE name = '061_ozonetel_init';

COMMIT;
