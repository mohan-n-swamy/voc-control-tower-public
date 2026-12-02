-- 219 down — revoke exactly what the up granted. Leaves schema USAGE alone
-- (201/210 also grant it; revoking here would break the fact build while those
-- migrations are still applied), and leaves 207's voc_specialist_360 grants untouched.
BEGIN;

DO $$
BEGIN
  IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'voc_orchestrator') THEN
    REVOKE SELECT, INSERT ON specialist_wbr.difficult_vein_event FROM voc_orchestrator;
    REVOKE USAGE, SELECT ON SEQUENCE specialist_wbr.difficult_vein_event_event_id_seq FROM voc_orchestrator;
  END IF;
END $$;

DELETE FROM migrations.applied WHERE name = '220_mea5_dv_sync_grants';

COMMIT;
