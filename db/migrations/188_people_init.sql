-- 188_people_init.sql
-- 2026-07-31  spec 207 — People Substrate: canonical Darwinbox-sourced employee layer.
--
-- Person-first: every row is a full citizen; emp_id / specialist_id / mple_user_id are
-- OPTIONAL links, never membership requirements (PRD locked 2026-07-31 by Mohan).
-- Single writer: voc_darwinbox_sync. history is APPEND-ONLY (050 identity pattern).
-- darwinbox_key = lower(company_email_id) — verified unique across full employee dataset
-- rows on 2026-07-31; mobile + personal email also unique that day.
-- Spec: specs/207-people-substrate/ (prd.md · lld.md §1)
-- Rollback: 188_people_init.down.sql
-- ----------------------------------------------------------------------------

BEGIN;

DO $$
BEGIN
    IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'voc_darwinbox_sync') THEN
        CREATE ROLE voc_darwinbox_sync WITH NOLOGIN;
    END IF;
END
$$;

CREATE SCHEMA IF NOT EXISTS people AUTHORIZATION voc_darwinbox_sync;

CREATE TABLE people.employee (
    person_id             BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    darwinbox_key         TEXT NOT NULL UNIQUE,
    first_name            TEXT NOT NULL,
    last_name             TEXT NOT NULL DEFAULT '',
    employee_status       TEXT NOT NULL,
    status                TEXT NOT NULL DEFAULT 'active'
                          CHECK (status IN ('active','missing','exited')),
    date_of_joining       DATE,
    date_of_exit          DATE,
    departments_hierarchy TEXT NOT NULL,
    sub_function          TEXT,
    sub_function_code     TEXT,
    designation           TEXT,
    designation_code      TEXT,
    company_email         TEXT NOT NULL,
    personal_email        TEXT,
    manager_darwinbox_id  TEXT,
    manager_name          TEXT,
    mobile_e164_10        TEXT NOT NULL,
    office_city           TEXT,
    office_state          TEXT,
    emp_id                TEXT,
    specialist_id             BIGINT,
    mple_user_id          TEXT,
    resolution            TEXT NOT NULL DEFAULT 'unresolved'
                          CHECK (resolution IN
                          ('mobile_unique','email_registry','fuzzy_name','manual','unresolved')),
    resolution_confidence NUMERIC(4,3),
    absent_syncs          INT NOT NULL DEFAULT 0,
    first_seen_at         TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    last_seen_at          TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    darwinbox_synced_at   TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    extra                 JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at            TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at            TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX idx_people_employee_emp_id  ON people.employee (emp_id)  WHERE emp_id IS NOT NULL;
CREATE INDEX idx_people_employee_specialist  ON people.employee (specialist_id) WHERE specialist_id IS NOT NULL;
CREATE INDEX idx_people_employee_status  ON people.employee (status);
CREATE INDEX idx_people_employee_manager ON people.employee (manager_darwinbox_id);

CREATE TABLE people.employee_history (
    history_id    BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    person_id     BIGINT NOT NULL,
    field_changed TEXT NOT NULL,
    old_value     TEXT,
    new_value     TEXT,
    changed_at    TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    source        TEXT NOT NULL DEFAULT 'darwinbox_sync'
);
CREATE INDEX idx_people_history_person ON people.employee_history (person_id, changed_at DESC);

CREATE TABLE people.movement_event (
    event_id           BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    person_id          BIGINT NOT NULL,
    event_type         TEXT NOT NULL CHECK (event_type IN
                       ('joiner','leaver','manager_change','dept_change',
                        'designation_change','location_change')),
    payload            JSONB NOT NULL DEFAULT '{}'::jsonb,
    detected_at        TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    academy_acked_at   TIMESTAMPTZ,
    specialist360_acked_at TIMESTAMPTZ,
    capa_acked_at      TIMESTAMPTZ
);
CREATE INDEX idx_people_event_type   ON people.movement_event (event_type, detected_at DESC);
CREATE INDEX idx_people_event_person ON people.movement_event (person_id);

CREATE TABLE people.resolution_conflict (
    conflict_id        BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    darwinbox_key      TEXT NOT NULL,
    conflict_type      TEXT NOT NULL CHECK (conflict_type IN
                       ('dup_mobile','ambiguous_fuzzy','status_disagreement')),
    candidates         JSONB NOT NULL,
    detected_at        TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    resolved_person_id BIGINT,
    resolved_by        TEXT,
    resolved_at        TIMESTAMPTZ
);
CREATE INDEX idx_people_conflict_open ON people.resolution_conflict (darwinbox_key)
    WHERE resolved_at IS NULL;

-- hierarchy: manager_darwinbox_id is a Darwinbox employee number; wave-1 rows
-- carry their own number only via resolved emp_id, so the join is m.emp_id.
CREATE VIEW people.hierarchy_v AS
WITH RECURSIVE chain AS (
    SELECT e.person_id, e.person_id AS root_person_id, 0 AS depth,
           ARRAY[e.person_id] AS path,
           e.manager_darwinbox_id
    FROM people.employee e
    UNION ALL
    SELECT m.person_id, c.root_person_id, c.depth + 1,
           c.path || m.person_id,
           m.manager_darwinbox_id
    FROM chain c
    JOIN people.employee m
      ON m.emp_id = c.manager_darwinbox_id
     AND m.emp_id IS NOT NULL
    WHERE c.depth < 10
      AND NOT m.person_id = ANY(c.path)
)
SELECT r.person_id,
       r.first_name || CASE WHEN r.last_name <> '' THEN ' ' || r.last_name ELSE '' END
           AS name,
       r.company_email,
       m.person_id     AS manager_person_id,
       m.first_name || CASE WHEN m.last_name <> '' THEN ' ' || m.last_name ELSE '' END
           AS manager_resolved_name,
       m.company_email AS manager_email,
       r.manager_name,
       r.manager_darwinbox_id
FROM people.employee r
LEFT JOIN people.employee m
       ON m.emp_id = r.manager_darwinbox_id AND m.emp_id IS NOT NULL;

CREATE VIEW people.joiners_v AS
SELECT ev.event_id, ev.payload, ev.detected_at, e.*
FROM people.movement_event ev
JOIN people.employee e USING (person_id)
WHERE ev.event_type = 'joiner' AND ev.academy_acked_at IS NULL;

-- e.status filter: a rejoined (active) person must never appear in the
-- offboard queue even if a stale unacked leaver event exists (adversary
-- finding 2026-07-31; the worker also voids stale leavers on rejoin).
CREATE VIEW people.leavers_v AS
SELECT ev.event_id, ev.payload, ev.detected_at, e.*
FROM people.movement_event ev
JOIN people.employee e USING (person_id)
WHERE ev.event_type = 'leaver' AND ev.academy_acked_at IS NULL
  AND e.status = 'exited';

-- ---------------------------------------------------------------------------
-- Grants — single-writer; history APPEND-ONLY; PII column walls
-- ---------------------------------------------------------------------------
GRANT USAGE ON SCHEMA people TO voc_darwinbox_sync;
GRANT ALL ON people.employee, people.movement_event, people.resolution_conflict
    TO voc_darwinbox_sync;
GRANT SELECT, INSERT ON people.employee_history TO voc_darwinbox_sync;
GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA people TO voc_darwinbox_sync;

-- writer reads the resolution sources
GRANT USAGE  ON SCHEMA specialist   TO voc_darwinbox_sync;
GRANT SELECT ON specialist.master   TO voc_darwinbox_sync;
GRANT USAGE  ON SCHEMA training TO voc_darwinbox_sync;
GRANT SELECT ON training.user_registry TO voc_darwinbox_sync;
GRANT USAGE  ON SCHEMA specialist_360 TO voc_darwinbox_sync;
GRANT SELECT ON specialist_360.identity TO voc_darwinbox_sync;
GRANT USAGE  ON SCHEMA sync TO voc_darwinbox_sync;
GRANT SELECT, INSERT, UPDATE ON sync.state TO voc_darwinbox_sync;

-- reader fan-out (050 list + voc_academy), PII columns EXCLUDED at table level:
-- personal_email + mobile_e164_10 are column-granted below.
DO $$
DECLARE r TEXT;
BEGIN
    FOREACH r IN ARRAY ARRAY[
        'voc_orchestrator','voc_llm_extract','voc_case_summary','voc_specialist_sync',
        'voc_sheet_sync','voc_freshdesk_webhook','voc_pattern_detect','voc_stt_worker',
        'voc_cdr_import','voc_email_dispatch','voc_coc_catalog','voc_hub_org',
        'voc_request_journey','voc_academy','voc_academy_reader']
    LOOP
        IF EXISTS (SELECT FROM pg_roles WHERE rolname = r) THEN
            EXECUTE format('GRANT USAGE ON SCHEMA people TO %I', r);
            EXECUTE format(
              'GRANT SELECT (person_id, darwinbox_key, first_name, last_name,
                 employee_status, status, date_of_joining, date_of_exit,
                 departments_hierarchy, sub_function, sub_function_code,
                 designation, designation_code, company_email,
                 manager_darwinbox_id, manager_name, office_city, office_state,
                 emp_id, specialist_id, mple_user_id, resolution,
                 resolution_confidence, absent_syncs, first_seen_at,
                 last_seen_at, darwinbox_synced_at, created_at, updated_at)
               ON people.employee TO %I', r);
            -- employee_history EXCLUDED from fan-out: history rows carry
            -- old/new values of PII fields (adversary finding 2026-07-31).
            EXECUTE format('GRANT SELECT ON people.movement_event,
                 people.resolution_conflict TO %I', r);
        END IF;
    END LOOP;
END
$$;

-- TrainingAcademy additionally needs PII columns (MPLE files carry mobile + emails)
GRANT SELECT (personal_email, mobile_e164_10, extra) ON people.employee TO voc_academy;
-- TrainingAcademy ack path (C5): column-scoped UPDATE on the ack timestamp only.
-- REALITY (fastapi_db.py registry): academy-api logs in as voc_orchestrator —
-- voc_academy/voc_academy_reader are NOLOGIN privilege groups. The API-serving
-- grants therefore target voc_orchestrator; PII exposure on the API surface is
-- gated at the APPLICATION tier (downloads + ack require >= voc_agent).
GRANT UPDATE (academy_acked_at) ON people.movement_event TO voc_academy;
GRANT UPDATE (academy_acked_at) ON people.movement_event TO voc_orchestrator;
GRANT SELECT (personal_email, mobile_e164_10, extra) ON people.employee TO voc_orchestrator;
GRANT SELECT ON people.employee_history TO voc_orchestrator;
DO $$ BEGIN
    IF EXISTS (SELECT FROM pg_roles WHERE rolname = 'voc_academy_reader') THEN
        GRANT UPDATE (academy_acked_at) ON people.movement_event TO voc_academy_reader;
    END IF;
END $$;
DO $$ BEGIN
    IF EXISTS (SELECT FROM pg_roles WHERE rolname = 'voc_academy_reader') THEN
        GRANT SELECT (personal_email, mobile_e164_10, extra) ON people.employee TO voc_academy_reader;
    END IF;
END $$;

-- views run with owner privileges; grant SELECT on them to the fan-out
DO $$
DECLARE r TEXT;
BEGIN
    FOREACH r IN ARRAY ARRAY[
        'voc_orchestrator','voc_llm_extract','voc_case_summary','voc_specialist_sync',
        'voc_sheet_sync','voc_freshdesk_webhook','voc_pattern_detect','voc_stt_worker',
        'voc_cdr_import','voc_email_dispatch','voc_coc_catalog','voc_hub_org',
        'voc_request_journey','voc_academy','voc_academy_reader']
    LOOP
        IF EXISTS (SELECT FROM pg_roles WHERE rolname = r) THEN
            EXECUTE format('GRANT SELECT ON people.hierarchy_v TO %I', r);
        END IF;
    END LOOP;
END
$$;

-- joiners_v / leavers_v expose PII columns (mobile, personal_email) because the
-- MPLE file builders need them; they are therefore granted ONLY to the TrainingAcademy
-- roles, NOT the general fan-out (FR-11 PII wall).
GRANT SELECT ON people.joiners_v, people.leavers_v TO voc_academy;
GRANT SELECT ON people.joiners_v, people.leavers_v TO voc_orchestrator;
DO $$ BEGIN
    IF EXISTS (SELECT FROM pg_roles WHERE rolname = 'voc_academy_reader') THEN
        GRANT SELECT ON people.joiners_v, people.leavers_v TO voc_academy_reader;
        -- enriched-roster download (FR-12) runs ENRICHED_SQL through the TrainingAcademy
        -- connection role — it joins specialist.master + training.user_registry:
        GRANT USAGE  ON SCHEMA specialist   TO voc_academy_reader;
        GRANT SELECT ON specialist.master   TO voc_academy_reader;
        GRANT USAGE  ON SCHEMA training TO voc_academy_reader;
        GRANT SELECT ON training.user_registry TO voc_academy_reader;
    END IF;
END $$;

REVOKE ALL ON SCHEMA people FROM PUBLIC;
REVOKE ALL ON ALL TABLES IN SCHEMA people FROM PUBLIC;

INSERT INTO migrations.applied(name) VALUES ('188_people_init') ON CONFLICT DO NOTHING;

COMMIT;
