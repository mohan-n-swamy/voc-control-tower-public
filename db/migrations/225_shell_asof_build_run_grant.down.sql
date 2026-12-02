-- 225 down — revoke the build_run read grant this migration gave voc_people.
REVOKE SELECT ON specialist_wbr.build_run FROM voc_people;
REVOKE USAGE ON SCHEMA specialist_wbr FROM voc_people;

DELETE FROM migrations.applied WHERE name = '225_shell_asof_build_run_grant';
