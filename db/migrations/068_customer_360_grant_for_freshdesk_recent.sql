-- 068_customer_360_grant_for_freshdesk_recent.sql
-- 2026-05-14  M12 W3 follow-up — phone-based customer lookup grants
--
-- Why
-- ---
-- Mohan 2026-05-14 pivot: "Use phone number of customer." The W3 worker and
-- freshdesk-recent-api both lookup customer_id via callback_queue.customer_phone
-- → customer_360.customer.customer_mobile_e164 (95.7% match rate with E.164
-- normalisation).
--
-- The original join via customer_360.order_patient_safe.request_id resolved 0%
-- of recent callback_queue rows (request_id format mismatch: callback_queue
-- stores text like 'BLR1001106' while order_patient.request_id is BIGINT-only).
-- Phone-based lookup bypasses that entirely.
--
-- Grants
-- ------
--   voc_freshdesk_recent: SELECT on customer_360.customer (worker queue→customer)
--   voc_orchestrator:     SELECT on customer_360.customer (API queue→customer)
--
-- Why SELECT on the raw `customer` table and not a safe view:
-- - The lookup needs customer_mobile_e164 to compute the join expression
--   `'+91' || regexp_replace(callback_queue.customer_phone, '\D', '', 'g')`.
-- - customer_360 doesn't ship a "customer_safe" view at this time; the
--   safe view pattern is only on `order_patient_safe`.
-- - Both W3 roles are designed to consume customer-context data anyway
--   (the worker calls Freshdesk with the customer's phone). Granting SELECT
--   here doesn't widen the trust surface — the workers already see the
--   phone via callback_queue.customer_phone.
-- - PII discipline scoping (per DESIGN-PRINCIPLES §P6, Mohan 2026-05-14):
--   customer info is PII; M10 substrate (safe view + SECURITY DEFINER reveal
--   for raw `order_patient` columns) remains in place for higher-tier raw
--   columns (address_line, tests_ordered, exact age, full pincode). The
--   `customer` table's customer_mobile_e164 is the join key, equivalent
--   in sensitivity to callback_queue.customer_phone which the W3 roles
--   already access.
--
-- Down-migration: 068_customer_360_grant_for_freshdesk_recent.down.sql

BEGIN;

GRANT SELECT ON customer_360.customer TO voc_freshdesk_recent;
GRANT SELECT ON customer_360.customer TO voc_orchestrator;

-- Self-record
INSERT INTO migrations.applied(name)
    VALUES ('068_customer_360_grant_for_freshdesk_recent')
    ON CONFLICT DO NOTHING;

COMMIT;
