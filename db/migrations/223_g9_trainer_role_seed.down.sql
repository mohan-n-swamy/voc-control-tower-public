-- 223 down — remove only the trainer-tier rows this migration created.
UPDATE rbac.user_role
   SET active = false, updated_at = now()
 WHERE tier = 'trainer'
   AND granted_by = '223_g9_trainer_role_seed';

DELETE FROM migrations.applied WHERE name = '223_g9_trainer_role_seed';
