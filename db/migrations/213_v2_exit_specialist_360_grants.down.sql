-- 213 down — revokes only what 213 granted. Leaves 084 / 201 / 208 grants intact.
BEGIN;

DO $$
BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'voc_specialist_360') THEN
    RETURN;
  END IF;
  REVOKE INSERT ON rbac.access_log FROM voc_specialist_360;
  REVOKE USAGE, SELECT ON SEQUENCE rbac.access_log_access_id_seq FROM voc_specialist_360;
  REVOKE SELECT, INSERT, UPDATE ON specialist_wbr.outcome_event FROM voc_specialist_360;
  REVOKE USAGE, SELECT ON SEQUENCE specialist_wbr.outcome_event_outcome_id_seq FROM voc_specialist_360;
  REVOKE INSERT ON specialist_wbr.export_log FROM voc_specialist_360;
  REVOKE USAGE, SELECT ON SEQUENCE specialist_wbr.export_log_export_id_seq FROM voc_specialist_360;
  REVOKE SELECT ON specialist_wbr.intervention, specialist_wbr.build_run FROM voc_specialist_360;
  REVOKE SELECT (status) ON people.employee FROM voc_specialist_360;
END $$;

DELETE FROM migrations.applied WHERE name = '213_v2_exit_specialist_360_grants';

COMMIT;
