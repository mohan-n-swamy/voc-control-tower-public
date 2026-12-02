-- 057_customer_360_init.down.sql
-- 2026-05-13  M10 — rollback for 057_customer_360_init.sql
--
-- Rolls back: schema customer_360 (+ tables + views + functions),
-- request_journey.journey.customer_id rename, audit.pii_access column additions.
-- Role voc_customer_360 is kept (drop is destructive across environments).
--
-- WARNING: data in customer_360.customer + customer_360.order_patient is LOST.
-- Run pg_dump first if backfill rows matter.

BEGIN;

-- Drop reveal functions
DROP FUNCTION IF EXISTS customer_360.reveal_order_patient_pii(BIGINT, TEXT, TEXT, TEXT);
DROP FUNCTION IF EXISTS customer_360.reveal_customer_pii(BIGINT, TEXT, TEXT, TEXT);

-- Drop safe views
DROP VIEW IF EXISTS customer_360.order_patient_safe;
DROP VIEW IF EXISTS customer_360.customer_safe;

-- Drop tables (order matters: FK chain order_patient → customer)
DROP TABLE IF EXISTS customer_360.sync_dead_letter;
DROP TABLE IF EXISTS customer_360.sync_run;
DROP TABLE IF EXISTS customer_360.order_patient;
DROP TABLE IF EXISTS customer_360.customer;

-- Drop schema
DROP SCHEMA IF EXISTS customer_360;

-- Reverse the request_journey.journey rename
ALTER INDEX IF EXISTS request_journey.idx_journey_customer
    RENAME TO idx_journey_patient;
ALTER TABLE request_journey.journey
    RENAME COLUMN customer_id TO patient_id;

-- Reverse audit.pii_access column additions
-- Drop any M10-era reveal rows first (they have NULL specialist_id which would block SET NOT NULL)
DELETE FROM audit.pii_access WHERE specialist_id IS NULL;
ALTER TABLE audit.pii_access ALTER COLUMN specialist_id SET NOT NULL;
DROP INDEX IF EXISTS audit.idx_pii_access_batch;
DROP INDEX IF EXISTS audit.idx_pii_access_request;
DROP INDEX IF EXISTS audit.idx_pii_access_customer;
ALTER TABLE audit.pii_access
    DROP COLUMN IF EXISTS reason,
    DROP COLUMN IF EXISTS batch_request_id,
    DROP COLUMN IF EXISTS request_id,
    DROP COLUMN IF EXISTS customer_id;

-- Role kept; uncomment to drop in scratch DB:
-- DROP ROLE IF EXISTS voc_customer_360;

DELETE FROM migrations.applied WHERE name = '057_customer_360_init';

COMMIT;
