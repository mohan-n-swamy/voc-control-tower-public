-- 085_m23_incident_intelligence.down.sql
-- Rollback for M23 incident_intelligence v1-slim.
--
-- Drops the schema (CASCADE removes the 4 tables, indexes, sequences, FKs).
-- Role voc_incident_intel survives — drop manually only after confirming
-- no other DB depends on it.
--
-- Does NOT remove the migrations.applied row (forward-only ledger discipline).

BEGIN;

DROP SCHEMA IF EXISTS incident_intelligence CASCADE;

-- Role drop is intentionally LEFT OUT — DROP ROLE fails if any object still
-- owned. Operator runs `DROP ROLE voc_incident_intel` manually after verifying
-- no dependent grants remain.

COMMIT;
