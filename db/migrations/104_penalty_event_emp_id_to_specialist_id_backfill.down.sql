-- Down for 104_penalty_event_emp_id_to_specialist_id_backfill.sql
--
-- Down is best-effort: we don't snapshot the prior values inside the
-- forward migration, so a true revert would require a backup. The cleanest
-- recovery if the backfill mis-maps is:
--   1. `pg_dump --schema=penalty --table=penalty.event` BEFORE applying 104
--      (operator-side, not part of this script).
--   2. If 104 went wrong, restore from that dump.
--
-- This .down.sql just removes the ledger entry so the forward migration
-- can be re-applied with corrected logic.

BEGIN;
DELETE FROM migrations.applied WHERE name = '104_penalty_event_emp_id_to_specialist_id_backfill';
COMMIT;
