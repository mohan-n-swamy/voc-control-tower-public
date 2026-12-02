-- 108_order_patient_surrogate_pk.down.sql
-- WARNING: data-loss path. Reverting requires collapsing multi-patient rows
-- (which only exist after the re-backfill) back to 1 row per request_id.
-- This DOWN script handles both the pre-truncate state (only surrogate
-- added) and the post-backfill state (rows now have oms_order_id and multi
-- patient rows exist).

-- Drop the partial UNIQUE on oms_order_id.
DROP INDEX IF EXISTS customer_360.order_patient_oms_order_id_uniq;
DROP INDEX IF EXISTS customer_360.idx_order_patient_request_id;

-- If multi-patient rows exist (post-backfill state), collapse to 1 per
-- request_id by keeping the smallest order_patient_id surrogate per group.
DELETE FROM customer_360.order_patient a
USING customer_360.order_patient b
WHERE a.request_id = b.request_id
  AND a.order_patient_id > b.order_patient_id;

-- Drop surrogate PK + columns.
ALTER TABLE customer_360.order_patient
  DROP CONSTRAINT order_patient_pkey;
ALTER TABLE customer_360.order_patient
  DROP COLUMN oms_order_id;
ALTER TABLE customer_360.order_patient
  DROP COLUMN order_patient_id;

-- Restore old PK on request_id.
ALTER TABLE customer_360.order_patient
  ADD CONSTRAINT order_patient_pkey PRIMARY KEY (request_id);
