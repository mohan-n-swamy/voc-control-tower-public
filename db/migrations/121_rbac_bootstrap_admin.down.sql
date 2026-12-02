-- 121_rbac_bootstrap_admin.down.sql
-- Rollback: deactivate (soft-delete) Mohan's rbac_admin grant. Leaves
-- the row in place for audit; sets active=FALSE so the tier resolver
-- treats him as org_viewer again.

BEGIN;

UPDATE rbac.user_role
   SET active = FALSE
 WHERE email = 'operator@ops.example.org'
   AND tier = 'rbac_admin'
   AND active = TRUE;

DELETE FROM migrations.applied WHERE name = '121_rbac_bootstrap_admin';

COMMIT;
