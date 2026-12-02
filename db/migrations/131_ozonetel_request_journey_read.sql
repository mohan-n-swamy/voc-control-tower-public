-- 131_ozonetel_request_journey_read.sql
--
-- Grants voc_telephony USAGE + SELECT on request_journey.journey.
--
-- Caught 2026-06-19 sync-outage triage: the call-summary backfill worker
-- (runs as voc_telephony) crashed every row with InFailedSqlTransaction. Root
-- cause was NOT the missing rollback (that's now handled by a per-row SAVEPOINT
-- in call_summary_worker.py) but a missing grant: _resolve_customer_id() reads
-- request_journey.journey to map request_id → customer_id, and voc_telephony had
-- neither schema USAGE nor table SELECT → 'permission denied for schema
-- request_journey' on the first row, which aborted the transaction and
-- cascaded to all subsequent rows.
--
-- Least-privilege: SELECT on the one table the worker reads, plus schema USAGE
-- (required to reference any object in the schema). Mirrors the existing
-- voc_freshdesk_voc grant pattern.
--
-- Idempotent: GRANT is a no-op if already granted.

GRANT USAGE ON SCHEMA request_journey TO voc_telephony;
GRANT SELECT ON request_journey.journey TO voc_telephony;

INSERT INTO migrations.applied(name)
VALUES ('131_ozonetel_request_journey_read')
    ON CONFLICT DO NOTHING;
