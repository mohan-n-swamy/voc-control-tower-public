-- 103_voc_orchestrator_order_patient_grant.down.sql
-- Reverse mig 103: revoke SELECT on customer_360.order_patient from voc_orchestrator.
-- USAGE on schema customer_360 is NOT revoked — it pre-existed (mig 099
-- depends on it) and other migrations may still rely on it.

BEGIN;

REVOKE SELECT ON customer_360.order_patient FROM voc_orchestrator;

DELETE FROM migrations.applied
    WHERE name = '103_voc_orchestrator_order_patient_grant';

COMMIT;
