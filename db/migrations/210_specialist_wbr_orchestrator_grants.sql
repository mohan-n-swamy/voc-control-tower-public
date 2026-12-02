-- 210_specialist_wbr_orchestrator_grants.sql
--
-- WHY THIS EXISTS. S1b assumed these grants already existed: its POSTCONDITIONS say
-- "S1P0 P4 shows every grant t for voc_orchestrator". That W0 probe ran BEFORE the
-- specialist_wbr schema existed, so it could not have checked these and never did.
-- Migration 201 granted voc_orchestrator DML on order_fact only. 200 (cohorts) and
-- 202 (build_run) granted it nothing.
--
-- Found by running the worker, not by reading it:
--   InsufficientPrivilege: permission denied for table build_run
--     at specialist_wbr_fact_build.py:338, the first statement the worker executes.
--
-- Relations the W2 code touches as voc_orchestrator (grep of the two modules):
--   specialist_wbr.build_run       read + write  (records every run; a 'running' row is
--                                             committed up-front so a timeout is never
--                                             mistaken for a pass)
--   specialist_wbr.cohort          read
--   specialist_wbr.cohort_member   read
--   specialist_wbr.cohort_wave     read
--   specialist_wbr.order_fact      already granted by 201
--
-- Read-only on the cohort tables on purpose: the fact build never writes cohort
-- membership. Wave creation is V2-WAVES' job and must not be reachable from here.
-- No DELETE on build_run: the run log is append-and-update, never erased.

BEGIN;

DO $$
BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'voc_orchestrator') THEN
    RAISE EXCEPTION 'role voc_orchestrator does not exist — nothing to grant';
  END IF;

  GRANT USAGE ON SCHEMA specialist_wbr TO voc_orchestrator;   -- idempotent; 201 also grants it

  -- the run log: insert a 'running' row, update it to succeeded/failed, read the watermark
  GRANT SELECT, INSERT, UPDATE ON specialist_wbr.build_run TO voc_orchestrator;
  GRANT USAGE, SELECT ON SEQUENCE specialist_wbr.build_run_run_id_seq TO voc_orchestrator;

  -- cohort membership, read-only (MEA-1 needs in_cohort_at_event_time)
  GRANT SELECT ON specialist_wbr.cohort, specialist_wbr.cohort_member, specialist_wbr.cohort_wave
    TO voc_orchestrator;

  -- the state registry, read-only
  GRANT SELECT ON specialist_wbr.state_code TO voc_orchestrator;
END $$;

INSERT INTO migrations.applied(name) VALUES ('210_specialist_wbr_orchestrator_grants') ON CONFLICT DO NOTHING;

COMMIT;
