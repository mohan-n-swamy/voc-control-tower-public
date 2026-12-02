-- 109_uncallable_sentinel_customer.down.sql
-- Removes the sentinel row. Will fail if any order_patient rows still
-- reference it (FK ON DELETE NO ACTION default). To roll back fully:
-- 1) DELETE FROM order_patient WHERE customer_id = sentinel_id;
-- 2) Re-backfill the affected slice;
-- 3) Then run this DOWN.

DELETE FROM customer_360.customer WHERE mobile_hash = '__SENTINEL_UNCALLABLE__';
