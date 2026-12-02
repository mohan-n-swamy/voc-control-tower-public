-- 098_voc_freshdesk_recent_customer_360_column_grant.down.sql
-- Reverses mig 098: revokes the column-level SELECT grant added above.
-- After rollback, voc_freshdesk_recent has no access to customer_360.customer
-- (same state as immediately after mig 094).

BEGIN;

REVOKE SELECT (customer_id, customer_mobile_e164)
    ON customer_360.customer
    FROM voc_freshdesk_recent;

DELETE FROM migrations.applied
    WHERE name = '098_voc_freshdesk_recent_customer_360_column_grant';

COMMIT;
