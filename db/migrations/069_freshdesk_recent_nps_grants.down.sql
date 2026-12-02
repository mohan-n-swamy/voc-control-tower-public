-- 069_freshdesk_recent_nps_grants.down.sql
BEGIN;
REVOKE SELECT ON nps.callback_queue FROM voc_freshdesk_recent;
REVOKE USAGE  ON SCHEMA nps         FROM voc_freshdesk_recent;
DELETE FROM migrations.applied WHERE name = '069_freshdesk_recent_nps_grants';
INSERT INTO migrations.applied(name)
    VALUES ('069_freshdesk_recent_nps_grants.down')
    ON CONFLICT DO NOTHING;
COMMIT;
