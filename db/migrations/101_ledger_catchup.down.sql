-- Reverses 101_ledger_catchup.sql.
--
-- Removes the ledger row for 101 only. We DO NOT remove the 092 / 094 rows
-- the catch-up inserted: those are still the truth about what's applied on
-- prod, so removing them on rollback would diverge the ledger from reality.
-- If a rollback drill needs to re-test those migs from scratch, run the
-- individual *.down.sql files for 092 and 094 explicitly.

BEGIN;

DELETE FROM migrations.applied WHERE name = '101_ledger_catchup';

COMMIT;
