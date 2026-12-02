-- 219 down — revert the G-10 national grants written by the up migration.
UPDATE rbac.user_role
   SET scope = '{}'::jsonb,
       updated_at = now()
 WHERE scope = '{"type": "national"}'::jsonb
   AND notes LIKE '%G-10 national grant (mig 219%';

DELETE FROM migrations.applied WHERE name = '219_g10_scope_grants';
