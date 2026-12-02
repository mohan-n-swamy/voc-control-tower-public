-- 080_voc_complaints_reflector_grants.down.sql
-- Reverse mig 080 — REVOKE the grants added.
-- WARNING: reflector worker will fail silently on all event types after revoke.
--          /full.TelephonyProvider will return NULL again.
--          backfill-sheet-gap will refuse to write voc.complaint.

BEGIN;

REVOKE INSERT, UPDATE ON voc.complaint FROM voc_aggregator;

REVOKE SELECT ON TelephonyProvider.call_recording FROM voc_aggregator;

REVOKE SELECT ON email.log, email.allowlist FROM voc_aggregator;
REVOKE USAGE ON SCHEMA email FROM voc_aggregator;

REVOKE SELECT ON freshdesk_recent.interaction, freshdesk_recent.fetch_log FROM voc_aggregator;
REVOKE USAGE ON SCHEMA freshdesk_recent FROM voc_aggregator;

REVOKE SELECT ON training.event, training.complaint_link, training.snapshot, training.vpp_mp_event FROM voc_aggregator;
REVOKE USAGE ON SCHEMA training FROM voc_aggregator;

REVOKE SELECT ON penalty.event, penalty.enrich_unmatched, penalty.ingest_run FROM voc_aggregator;
REVOKE USAGE ON SCHEMA penalty FROM voc_aggregator;

REVOKE SELECT ON TelephonyProvider.call_recording, TelephonyProvider.transcript, TelephonyProvider.call_summary FROM voc_orchestrator;
REVOKE USAGE ON SCHEMA TelephonyProvider FROM voc_orchestrator;

DELETE FROM migrations.applied WHERE name = '080_voc_complaints_reflector_grants';

COMMIT;
