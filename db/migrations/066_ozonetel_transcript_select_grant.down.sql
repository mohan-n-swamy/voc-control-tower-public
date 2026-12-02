-- 066_ozonetel_transcript_select_grant.down.sql
-- Reverse the SELECT grants to voc_telephony on TelephonyProvider.{call_recording, transcript, call_summary}.

BEGIN;

REVOKE SELECT ON TelephonyProvider.call_recording FROM voc_telephony;
REVOKE SELECT ON TelephonyProvider.transcript     FROM voc_telephony;
REVOKE SELECT ON TelephonyProvider.call_summary   FROM voc_telephony;
REVOKE SELECT ON nps.callback_queue      FROM voc_telephony;
REVOKE USAGE  ON SCHEMA nps              FROM voc_telephony;

DELETE FROM migrations.applied WHERE name = '066_ozonetel_transcript_select_grant';

COMMIT;
