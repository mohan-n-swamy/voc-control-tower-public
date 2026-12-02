-- 109_uncallable_sentinel_customer.sql
--
-- Per Mohan 2026-05-17 "1 ORDERS row = 1 draw" — even ORDERS rows with
-- empty PATIENT_NUMBER are real draws and must land in PG.order_patient
-- for the draws_lifetime metric to RECONCILE with SF.
--
-- Previously, the backfill worker filtered `PATIENT_NUMBER IS NOT NULL`
-- (which allowed empty strings) and the canonical_e164('') helper returned
-- None, so the row was skipped as `skipped_no_mobile`. ~6% of completed
-- orders system-wide had empty PATIENT_NUMBER → ~160K rows missing.
--
-- This mig creates a sentinel customer row that mobile-empty order_patient
-- rows reference via FK. Workers (next commit) look up sentinel_id at
-- startup and use it when canonical_e164 returns None.
--
-- The sentinel's mobile_hash is deterministic ('__SENTINEL_UNCALLABLE__')
-- so re-applying the mig is idempotent via ON CONFLICT.

INSERT INTO customer_360.customer
  (mobile_hash, customer_name, customer_mobile_e164,
   is_shared_mobile_flag, distinct_name_count, total_orders_seen,
   first_seen_at, last_seen_at)
VALUES
  ('__SENTINEL_UNCALLABLE__', '(uncallable customer)', NULL,
   FALSE, 0, 0,
   NOW(), NOW())
ON CONFLICT (mobile_hash) DO UPDATE SET
  updated_at = NOW();

COMMENT ON COLUMN customer_360.customer.mobile_hash IS
  'sha256(customer_mobile_e164). Sentinel value ''__SENTINEL_UNCALLABLE__'' is reserved for orders with empty PATIENT_NUMBER (uncallable, but still real draws — mig 109, 2026-05-17). Workers look it up at startup and reuse the customer_id for all mobile-empty inserts.';
