BEGIN;
DROP TABLE IF EXISTS training.mple_user_no_code;
DELETE FROM migrations.applied WHERE name = '243_mple_user_no_code';
COMMIT;
