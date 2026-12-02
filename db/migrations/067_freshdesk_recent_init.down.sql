-- 067_freshdesk_recent_init.down.sql
-- Reverse migration for 067. Drops the freshdesk_recent schema (CASCADE),
-- drops the voc_freshdesk_recent role.
--
-- Data loss WARNING: this destroys cached FD ticket snapshots and the fetch_log
-- audit trail. The interaction table can be re-populated by re-running W3
-- backfill mode; the fetch_log is genuinely lost (audit-only).
--
-- Pre-flight: confirm pg_dump backup exists before running:
--   pg_dump --schema=freshdesk_recent > backups/freshdesk_recent-YYYY-MM-DD.sql

BEGIN;

-- 1. Drop schema (CASCADE wipes interaction + fetch_log + indexes + sequence)
DROP SCHEMA IF EXISTS freshdesk_recent CASCADE;

-- 2. Revoke the no-longer-needed REFERENCES grants on FK parent tables
-- (these were granted in the up migration so voc_freshdesk_recent could
--  build the FK constraints).
DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'voc_freshdesk_recent') THEN
        REVOKE REFERENCES ON customer_360.customer  FROM voc_freshdesk_recent;
        REVOKE REFERENCES ON nps.callback_queue     FROM voc_freshdesk_recent;
        REVOKE USAGE      ON SCHEMA customer_360    FROM voc_freshdesk_recent;
        REVOKE USAGE      ON SCHEMA nps             FROM voc_freshdesk_recent;
    END IF;
END
$$;

-- 3. Drop the role. PG refuses if it owns any objects; the CASCADE on schema
-- drop above should have transferred ownership of leftover sequences. If
-- DROP ROLE still fails, reassign first:
--   REASSIGN OWNED BY voc_freshdesk_recent TO postgres;
--   DROP OWNED   BY voc_freshdesk_recent;
DROP ROLE IF EXISTS voc_freshdesk_recent;

-- 4. Self-record the rollback
DELETE FROM migrations.applied WHERE name = '067_freshdesk_recent_init';

INSERT INTO migrations.applied(name)
    VALUES ('067_freshdesk_recent_init.down')
    ON CONFLICT DO NOTHING;

COMMIT;
