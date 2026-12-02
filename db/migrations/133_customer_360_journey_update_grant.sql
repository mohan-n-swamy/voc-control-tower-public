-- 133_customer_360_journey_update_grant.sql
--
-- Grants voc_customer_360 UPDATE on request_journey.journey.
--
-- Caught 2026-06-21 (spec 057 #9): journey.customer_id had no recurring
-- resolver — no worker populated it, so new rows sat NULL (June was 100% NULL,
-- 98.8% resolvable). The fix adds a resolution step to customer_360_sync (runs
-- as voc_customer_360, already touches order_patient which carries customer_id):
--   UPDATE request_journey.journey SET customer_id = order_patient.customer_id
--   joined on order_patient.request_id = journey.request_id_numeric.
--
-- voc_customer_360 had SELECT on journey but not UPDATE. Grant the one
-- privilege the resolver needs. journey's single-writer is voc_request_journey;
-- this UPDATE-only grant is the documented exception for the customer_id
-- resolver (the column no other writer fills).
--
-- Idempotent: GRANT is a no-op if already granted.

GRANT USAGE ON SCHEMA request_journey TO voc_customer_360;
GRANT UPDATE ON request_journey.journey TO voc_customer_360;

INSERT INTO migrations.applied(name)
VALUES ('133_customer_360_journey_update_grant')
    ON CONFLICT DO NOTHING;
