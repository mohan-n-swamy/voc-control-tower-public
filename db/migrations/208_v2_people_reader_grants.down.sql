-- 208_v2_people_reader_grants.down.sql — reverse of 206. Drops only what 206 created.
-- Leaves untouched every grant made by 188/190/195; those predate this spec.
BEGIN;

DO $$
BEGIN
    IF EXISTS (SELECT FROM pg_roles WHERE rolname = 'voc_people') THEN
        EXECUTE 'REVOKE SELECT (specialist_id) ON people.employee FROM voc_people';
    END IF;
    IF EXISTS (SELECT FROM pg_roles WHERE rolname = 'voc_specialist_360') THEN
        EXECUTE 'REVOKE SELECT ON people.hierarchy_v FROM voc_specialist_360';
        EXECUTE 'REVOKE SELECT (person_id, first_name, last_name, designation_code,
                                specialist_id, company_email, date_of_joining, emp_id)
                 ON people.employee FROM voc_specialist_360';
        EXECUTE 'REVOKE USAGE ON SCHEMA people FROM voc_specialist_360';
    END IF;
END $$;

DELETE FROM migrations.applied WHERE name = '208_v2_people_reader_grants';

COMMIT;
