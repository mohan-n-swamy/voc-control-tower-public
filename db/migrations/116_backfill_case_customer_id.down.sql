-- 116_backfill_case_customer_id.down.sql
-- One-way mig — no auto-revert (we can't tell which customer_ids were
-- backfilled vs which were set by the live ingest path). To roll back
-- manually: UPDATE voc_complaints.case SET customer_id = NULL WHERE
-- <known-set>. Just removes the applied-mig marker.
BEGIN;
DELETE FROM migrations.applied WHERE name = '116_backfill_case_customer_id';
COMMIT;
