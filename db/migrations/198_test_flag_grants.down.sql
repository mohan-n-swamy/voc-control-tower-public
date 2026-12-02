-- Rollback 198 — revoke SELECT on the is_test columns.
-- Rarely useful on its own: 197's down-migration drops the columns entirely,
-- which removes these grants with them. Provided for completeness.

BEGIN;

DO $$
DECLARE
    r RECORD;
BEGIN
    FOR r IN
        SELECT DISTINCT c.table_schema, c.table_name, c.grantee
        FROM information_schema.column_privileges c
        WHERE c.privilege_type = 'SELECT'
          AND c.column_name = 'is_test'
          AND (   (c.table_schema = 'people'   AND c.table_name = 'employee')
               OR (c.table_schema = 'specialist'   AND c.table_name = 'master')
               OR (c.table_schema = 'training' AND c.table_name = 'user_registry'))
          AND c.grantee NOT IN ('PUBLIC', 'voc_ct_admin')
    LOOP
        EXECUTE format(
            'REVOKE SELECT (is_test) ON %I.%I FROM %I',
            r.table_schema, r.table_name, r.grantee);
    END LOOP;
END
$$;

COMMIT;
