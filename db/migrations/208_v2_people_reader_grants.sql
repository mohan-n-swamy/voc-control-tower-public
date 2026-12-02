-- 208_v2_people_reader_grants.sql
-- 2026-08-29  spec 217 — FieldSpecialist 360 v2: column-scoped people.employee reads for the
--             two service roles the v2 components actually run as.
--
-- WHY. The W0 substrate probe (specs/217-specialist-360-v2/.qa/s1-probe.log) showed
-- has_table_privilege(voc_orchestrator,'people.employee','SELECT') = false and that was
-- mis-read as the blocker. has_table_privilege returns false when only COLUMN grants
-- exist, and 188_people_init.sql:181-198 + 190_people_hub_v2.sql:205-218 already give
-- voc_orchestrator every column this spec needs. The real gaps, found with
-- has_column_privilege per (role, column), are in the two roles that serve the v2 code:
--
--   voc_people        specialist_id = false   -> C1a (src/services/people_api/routes_shell.py)
--   voc_specialist_360    no USAGE on schema people at all; no column privilege on
--                     people.employee; no SELECT on people.hierarchy_v
--                     -> C1c C3b C3f C5g C14h (src/services/specialist_360_api/routes/*)
--
-- SCOPE. Column-scoped, never table-wide: people.employee carries PII (personal_email,
-- mobile_e164_10, date_of_birth) that no v2 component reads, and this migration must not
-- widen either role to it. Columns below are the exact union the five specialist_360_api
-- components select, per their component specs:
--   C1c  company_email, specialist_id                       C3f  company_email, specialist_id
--   C3b  person_id, first_name, last_name,              C5g  date_of_joining, specialist_id
--        designation_code, specialist_id, company_email     C14h date_of_joining, emp_id, specialist_id
--
-- DELIBERATELY NOT GRANTED: people.joiners_v. C14h.md:27 marks it
-- "FORBIDDEN: FROM people.joiners_v" and C5g.md:79 repeats the STOP. Withholding the grant
-- keeps that ban enforceable at the database rather than by code review alone.
--
-- Additive and idempotent. No DDL on tables, no data change. Reversible: 206_*.down.sql.

BEGIN;

-- 1. voc_people — one missing column (C1a selects it at C1a.md:78 and :115)
DO $$
BEGIN
    IF EXISTS (SELECT FROM pg_roles WHERE rolname = 'voc_people') THEN
        EXECUTE 'GRANT SELECT (specialist_id) ON people.employee TO voc_people';
    END IF;
END $$;

-- 2. voc_specialist_360 — schema usage, then the exact column union, then the hierarchy view
DO $$
BEGIN
    IF EXISTS (SELECT FROM pg_roles WHERE rolname = 'voc_specialist_360') THEN
        EXECUTE 'GRANT USAGE ON SCHEMA people TO voc_specialist_360';
        EXECUTE 'GRANT SELECT (person_id, first_name, last_name, designation_code,
                               specialist_id, company_email, date_of_joining, emp_id)
                 ON people.employee TO voc_specialist_360';
        -- C3b joins people.hierarchy_v (5 references in C3b.md); the view is the
        -- manager-chain spine defined at 190_people_hub_v2.sql:135-168.
        EXECUTE 'GRANT SELECT ON people.hierarchy_v TO voc_specialist_360';
    END IF;
END $$;

INSERT INTO migrations.applied (name) VALUES ('208_v2_people_reader_grants')
ON CONFLICT DO NOTHING;

COMMIT;
