-- 073_training_bridges_init.down.sql
-- Rollback for 073_training_bridges_init.sql (M5 cross-link bridges).
--
-- Reverses: tables, indexes, grants. Idempotent. Does NOT drop training schema
-- or voc_training role (owned by mig 060).
--
-- WARNING: CASCADE drop loses all ingested VPP/MP + WOW rows. Use only if
-- bridge ingest has not collected production data yet.

BEGIN;

DROP TABLE IF EXISTS training.complaint_link CASCADE;
DROP TABLE IF EXISTS training.vpp_mp_event   CASCADE;

DELETE FROM migrations.applied WHERE name = '073_training_bridges_init';

COMMIT;
