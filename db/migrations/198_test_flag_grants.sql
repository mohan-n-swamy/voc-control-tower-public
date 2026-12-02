-- 198 — Grant SELECT on the is_test columns added by migration 197.
--
-- DEFECT FIX. Migration 197 added is_test to three tables but did not grant it.
-- people.employee uses COLUMN-SCOPED grants (12 service roles, 23-39 columns
-- each), and a column added by ALTER TABLE inherits nothing. The result:
--
--   * no service role could read is_test, which defeats the entire purpose of
--     the flag — consumers exist to filter on it;
--   * any future `SELECT *` against people.employee would fail for every role.
--
-- Caught by ops/verify.sh follow-up probing on 2026-08-14, same day, before any
-- consumer was wired to the flag. Nothing was broken in production: a repo-wide
-- grep confirmed no `SELECT *` against people.employee, and academy_api touches
-- that table only through explicit column references.
--
-- LESSON worth keeping: on a column-scoped table, ADD COLUMN is only half the
-- change. The grant is the other half, and it is invisible until something
-- reads it. Any future migration adding a column to people.employee must ship
-- its GRANT in the same migration.
--
-- Grants are derived from who already holds SELECT rather than hard-coded, so
-- this cannot invent a role that should not have access or miss one that
-- should.

BEGIN;

DO $$
DECLARE
    r RECORD;
BEGIN
    FOR r IN
        SELECT DISTINCT c.table_schema, c.table_name, c.grantee
        FROM information_schema.column_privileges c
        WHERE c.privilege_type = 'SELECT'
          AND (   (c.table_schema = 'people'   AND c.table_name = 'employee')
               OR (c.table_schema = 'specialist'   AND c.table_name = 'master')
               OR (c.table_schema = 'training' AND c.table_name = 'user_registry'))
          -- only roles that do NOT already reach is_test
          AND NOT EXISTS (
              SELECT 1 FROM information_schema.column_privileges c2
              WHERE c2.table_schema = c.table_schema
                AND c2.table_name   = c.table_name
                AND c2.grantee      = c.grantee
                AND c2.column_name  = 'is_test'
                AND c2.privilege_type = 'SELECT')
          AND c.grantee NOT IN ('PUBLIC', 'voc_ct_admin')
    LOOP
        EXECUTE format(
            'GRANT SELECT (is_test) ON %I.%I TO %I',
            r.table_schema, r.table_name, r.grantee);
        RAISE NOTICE 'granted SELECT(is_test) on %.% to %',
            r.table_schema, r.table_name, r.grantee;
    END LOOP;
END
$$;


-- Self-register. ops/migrate.sh READS migrations.applied as its idempotency
-- gate but never writes it; each migration records itself or it re-runs on
-- every deploy.
INSERT INTO migrations.applied(name) VALUES ('198_test_flag_grants') ON CONFLICT DO NOTHING;

COMMIT;

-- Verification (expect zero rows):
--   SELECT c.table_schema, c.table_name, c.grantee
--   FROM information_schema.column_privileges c
--   WHERE c.privilege_type='SELECT'
--     AND ((c.table_schema='people' AND c.table_name='employee')
--       OR (c.table_schema='specialist' AND c.table_name='master')
--       OR (c.table_schema='training' AND c.table_name='user_registry'))
--     AND c.grantee NOT IN ('PUBLIC','voc_ct_admin')
--   GROUP BY 1,2,3
--   HAVING NOT bool_or(c.column_name='is_test');
