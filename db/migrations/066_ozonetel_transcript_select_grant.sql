-- 066_ozonetel_transcript_select_grant.sql
-- Pass-3 P0 fix 2026-05-14: voc_telephony role missing SELECT on TelephonyProvider.transcript
-- Live probe surfaced HTTP 500 "permission denied for table transcript" when
-- telephony-provider-api (running as voc_telephony) tried to fulfill /v1/transcript/{id}.
-- The audit-gate fires correctly (400 on missing email / reason); but actual
-- reveal would fail before audit insert. Defense-in-depth holds, route broken.
--
-- Fix: grant SELECT on TelephonyProvider.{call_recording, transcript, call_summary} to
-- voc_telephony. (call_recording + call_summary added defensively in case the
-- same pattern recurs on sibling tables.)
--
-- Idempotent (GRANT is fine to re-run; no DROP/CREATE).

BEGIN;

GRANT SELECT ON TelephonyProvider.call_recording TO voc_telephony;
GRANT SELECT ON TelephonyProvider.transcript     TO voc_telephony;
GRANT SELECT ON TelephonyProvider.call_summary   TO voc_telephony;

-- Cross-domain read for audit context (LEFT JOIN nps.callback_queue to
-- surface queue_id + request_id + specialist_id when writing audit.log_reveal).
-- ARCHITECTURAL DEBT: this is composite-via-direct-SELECT, flagged by pass-3
-- architecture audit. Future /council on response-model PII allowlist should
-- replace this with an inter-service API call (TelephonyProvider → voc-orchestrator).
GRANT USAGE  ON SCHEMA nps                 TO voc_telephony;
GRANT SELECT ON nps.callback_queue         TO voc_telephony;

INSERT INTO migrations.applied(name)
VALUES ('066_ozonetel_transcript_select_grant')
ON CONFLICT (name) DO NOTHING;

COMMIT;
