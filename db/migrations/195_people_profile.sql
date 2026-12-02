-- 195_people_profile.sql
-- 2026-08-05  spec 210 — Phone Book: people_profile substrate + voc_people role.
--
-- Employee-editable profile layer over the Darwinbox spine (people.employee,
-- migs 188/190). Single writer: people_api (:8025) connecting as voc_people.
-- 5 tables: profile · work_history · education · photo · access_log.
-- access_log is written by voc_people ONLY — every emergency-contact reveal
-- the API serves is logged here (skip-own-profile logic lives in the API).
--
-- PII wall: voc_people reads people.employee through COLUMN grants only —
-- personal_email / mobile_e164_10 / date_of_birth are granted (the API masks
-- them: birthday day+month only, no year; mobile sentinel -> null). The
-- append-only people history table gets NO grant at all: its rows carry
-- old/new values of PII fields (mig 188 adversary finding 2026-07-31); the
-- manifest G-guard greps this file for its name to keep it that way.
--
-- Lessons reused:
--   - mig 084/085: guarded CREATE ROLE via DO-block + envsubst password
--   - mig 076:     USAGE on schema MUST precede table grants
--   - ops/migrate.sh REQUIRED_PG_PWD_VARS gains VOC_PG_PEOPLE_PASSWORD in the
--     same commit — envsubst renders the placeholder below before psql runs.
--
-- Spec: specs/210-phone-book/lld.md §1
-- Rollback: 195_people_profile.down.sql
-- ----------------------------------------------------------------------------

BEGIN;

-- =============================================================================
-- 1. ROLE — guarded; password from deploy env via envsubst
-- =============================================================================

DO $do$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'voc_people') THEN
        EXECUTE 'CREATE ROLE voc_people LOGIN PASSWORD ' || quote_literal('${VOC_PG_PEOPLE_PASSWORD}');
    END IF;
END$do$;

-- =============================================================================
-- 2. SCHEMA + TABLES — DDL verbatim from specs/210-phone-book/lld.md §1
-- =============================================================================
-- Schema stays owned by voc_ct_admin (the migration runner); voc_people gets
-- DML grants only — the API role must not own or ALTER the substrate.

CREATE SCHEMA people_profile;

CREATE TABLE people_profile.profile (
  person_id          bigint PRIMARY KEY REFERENCES people.employee(person_id) ON DELETE CASCADE,
  interests          text[] NOT NULL DEFAULT '{}',
  personal_email     text,
  mobile_display     text,
  office_building    text,
  emergency_name     text,
  emergency_relation text,
  emergency_phone    text,
  updated_at         timestamptz NOT NULL DEFAULT now(),
  updated_by_email   text NOT NULL
);

CREATE TABLE people_profile.work_history (
  id               bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  person_id        bigint NOT NULL REFERENCES people.employee(person_id) ON DELETE CASCADE,
  is_NorthstarOps boolean NOT NULL,
  title            text NOT NULL,
  org_name         text NOT NULL,
  area_of_work     text,
  reported_to      text,
  start_month      date NOT NULL,
  end_month        date,
  updated_at       timestamptz NOT NULL DEFAULT now(),
  updated_by_email text NOT NULL,
  CONSTRAINT wh_dates CHECK (end_month IS NULL OR end_month >= start_month)
);
CREATE INDEX idx_pp_work_history_person ON people_profile.work_history(person_id);

CREATE TABLE people_profile.education (
  id               bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  person_id        bigint NOT NULL REFERENCES people.employee(person_id) ON DELETE CASCADE,
  degree           text NOT NULL,
  institution      text NOT NULL,
  start_year       smallint,
  end_year         smallint,
  updated_at       timestamptz NOT NULL DEFAULT now(),
  updated_by_email text NOT NULL,
  CONSTRAINT edu_years CHECK (start_year IS NULL OR end_year IS NULL OR end_year >= start_year)
);
CREATE INDEX idx_pp_education_person ON people_profile.education(person_id);

CREATE TABLE people_profile.photo (
  person_id         bigint PRIMARY KEY REFERENCES people.employee(person_id) ON DELETE CASCADE,
  storage_key       text NOT NULL UNIQUE,
  content_type      text NOT NULL,
  byte_size         integer NOT NULL,
  uploaded_at       timestamptz NOT NULL DEFAULT now(),
  uploaded_by_email text NOT NULL
);

CREATE TABLE people_profile.access_log (
  id           bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  viewer_email text NOT NULL,
  person_id    bigint NOT NULL REFERENCES people.employee(person_id) ON DELETE CASCADE,
  field        text NOT NULL,
  at           timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX idx_pp_access_log_person ON people_profile.access_log(person_id, at DESC);

-- =============================================================================
-- 3. GRANTS — column-walled reads on people.*, full DML on people_profile.*
--    (verbatim from specs/210-phone-book/lld.md §1)
-- =============================================================================
-- Identity-column sequences need no separate grant on PG >= 10.2 — INSERT
-- privilege on the table suffices (unlike SERIAL); no sequence grants here.

GRANT USAGE ON SCHEMA people_profile TO voc_people;
GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA people_profile TO voc_people;
GRANT USAGE ON SCHEMA people TO voc_people;
GRANT SELECT (person_id, darwinbox_employee_id, first_name, last_name, employee_status, status,
  date_of_joining, departments_hierarchy, sub_function, designation, designation_code,
  company_email, manager_darwinbox_id, manager_name, l2_manager_employee_id, l2_manager_name,
  office_city, office_state, emp_id, is_specialist_scope) ON people.employee TO voc_people;
GRANT SELECT (personal_email, mobile_e164_10, date_of_birth) ON people.employee TO voc_people;
GRANT SELECT ON people.hierarchy_v TO voc_people;

-- RBAC tier resolution (mig 084 §6 consumer pattern). src/shared/auth_gate.py
-- runs _TIER_QUERY against rbac.user_role on THIS role's connection. Without
-- these two grants the query raises, auth_gate swallows it
-- (`except Exception` -> rbac_downgrade_total{reason="db_error"}) and floors
-- EVERY caller to org_viewer: can_edit false for all, rbac_admin
-- edit-anyone dead, silently. voc_people is created above in this same
-- migration, so no IF EXISTS guard is needed.
GRANT USAGE ON SCHEMA rbac TO voc_people;
GRANT SELECT ON rbac.user_role TO voc_people;

-- APPEND-ONLY ENFORCEMENT on access_log (mig 084 §7 precedent: mechanism, not
-- honor-system). The blanket "ALL TABLES IN SCHEMA" grant above hands voc_people
-- UPDATE/DELETE on its own audit trail, so the service could erase the record of
-- who read whose emergency contact. Revoke them: INSERT + SELECT is all the
-- reveal path needs. Caught by the adversarial pass 2026-08-06.
REVOKE UPDATE, DELETE, TRUNCATE ON people_profile.access_log FROM voc_people;

REVOKE ALL ON SCHEMA people_profile FROM PUBLIC;
REVOKE ALL ON ALL TABLES IN SCHEMA people_profile FROM PUBLIC;

INSERT INTO migrations.applied(name) VALUES ('195_people_profile') ON CONFLICT DO NOTHING;

COMMIT;
