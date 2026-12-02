-- 218_v2_fleet_reader_grants.down.sql — reverse only what 218 granted.
BEGIN;

DO $$
BEGIN
    IF EXISTS (SELECT FROM pg_roles WHERE rolname = 'voc_specialist_360') THEN
        EXECUTE 'REVOKE SELECT ON specialist_wbr.build_run, specialist_wbr.latest_course_wave,
                                  specialist_wbr.cohort, specialist_wbr.cohort_wave, specialist_wbr.cohort_member,
                                  specialist_wbr.certification_due_v
                 FROM voc_specialist_360';
        EXECUTE 'REVOKE SELECT ON training_offline.session, training_offline.attendance FROM voc_specialist_360';
        EXECUTE 'REVOKE USAGE ON SCHEMA training_offline FROM voc_specialist_360';
        EXECUTE 'REVOKE SELECT, INSERT ON rbac.access_log FROM voc_specialist_360';
        EXECUTE 'REVOKE USAGE, SELECT ON ALL SEQUENCES IN SCHEMA rbac FROM voc_specialist_360';
        -- USAGE on specialist_wbr (201) and rbac (user_role reads, pre-existing) are left in place.
    END IF;
END $$;

DELETE FROM migrations.applied WHERE name = '218_v2_fleet_reader_grants';

COMMIT;
