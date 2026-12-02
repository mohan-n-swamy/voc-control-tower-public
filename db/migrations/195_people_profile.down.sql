-- 195_people_profile.down.sql — rollback spec 210 phone book substrate.
-- Drops the people_profile schema (CASCADE removes the 5 tables, indexes,
-- identity sequences, FKs). Profile data is NOT restorable from here —
-- pg_dump --schema=people_profile FIRST if real rows exist.
-- No ${...} placeholders — apply with plain psql -f (no envsubst needed).

BEGIN;

DROP SCHEMA IF EXISTS people_profile CASCADE;

-- Guarded role drop (lld.md §1: "drop role — guarded: only if owns nothing").
-- DROP OWNED strips every grant voc_people holds in THIS database (incl. the
-- people.* column grants and hierarchy_v). voc_people owns no objects — the
-- schema was owned by voc_ct_admin — so DROP OWNED removes grants only.
-- DROP ROLE then succeeds unless another database still references the role;
-- in that case the role is kept and the operator drops it manually.
DO $$
BEGIN
    IF EXISTS (SELECT FROM pg_roles WHERE rolname = 'voc_people') THEN
        DROP OWNED BY voc_people;
        BEGIN
            DROP ROLE voc_people;
        EXCEPTION WHEN dependent_objects_still_exist THEN
            RAISE NOTICE 'voc_people still referenced elsewhere — role kept; drop manually';
        END;
    END IF;
END $$;

DELETE FROM migrations.applied WHERE name = '195_people_profile';

COMMIT;
