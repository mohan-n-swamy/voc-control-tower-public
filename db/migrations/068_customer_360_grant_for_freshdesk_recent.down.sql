-- 068_customer_360_grant_for_freshdesk_recent.down.sql
-- Reverse the SELECT grants added in mig 068. W3 worker + API will start
-- returning permission-denied errors after this rolls back.

BEGIN;

REVOKE SELECT ON customer_360.customer FROM voc_freshdesk_recent;
REVOKE SELECT ON customer_360.customer FROM voc_orchestrator;

DELETE FROM migrations.applied WHERE name = '068_customer_360_grant_for_freshdesk_recent';
INSERT INTO migrations.applied(name)
    VALUES ('068_customer_360_grant_for_freshdesk_recent.down')
    ON CONFLICT DO NOTHING;

COMMIT;
