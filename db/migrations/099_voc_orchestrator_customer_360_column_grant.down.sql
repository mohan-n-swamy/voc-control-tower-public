-- 099_voc_orchestrator_customer_360_column_grant.down.sql
-- Reverses mig 099: revokes the column-level SELECT grant added above.
-- After rollback, voc_orchestrator has no access to customer_360.customer
-- (same state as immediately after mig 094).

BEGIN;

REVOKE SELECT (customer_id, customer_mobile_e164)
    ON customer_360.customer
    FROM voc_orchestrator;

DELETE FROM migrations.applied
    WHERE name = '099_voc_orchestrator_customer_360_column_grant';

COMMIT;
