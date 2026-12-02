-- 210 down — revoke exactly what the up granted. Leaves 201's order_fact grants and
-- the schema USAGE alone: 201 also grants USAGE, and revoking it here would break the
-- fact build even though 201 is still applied.
BEGIN;

DO $$
BEGIN
  IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'voc_orchestrator') THEN
    REVOKE SELECT, INSERT, UPDATE ON specialist_wbr.build_run FROM voc_orchestrator;
    REVOKE USAGE, SELECT ON SEQUENCE specialist_wbr.build_run_run_id_seq FROM voc_orchestrator;
    REVOKE SELECT ON specialist_wbr.cohort, specialist_wbr.cohort_member, specialist_wbr.cohort_wave
      FROM voc_orchestrator;
    REVOKE SELECT ON specialist_wbr.state_code FROM voc_orchestrator;
  END IF;
END $$;

DELETE FROM migrations.applied WHERE name = '210_specialist_wbr_orchestrator_grants';

COMMIT;
