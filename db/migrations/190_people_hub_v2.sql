-- 190_people_hub_v2.sql
-- 2026-08-03  spec 208 — People Hub v2: Darwinbox = canonical org-wide spine.
--
-- Darwinbox enablement (2026-08-03) widened the dataset to the WHOLE org
-- (6,082 rows, active + exited) and added the person's own employee_id
-- (100% populated, live-probed). This migration re-anchors people.* on
-- darwinbox_employee_id and REBASELINES the polluted wave-1 data.
--
-- ⚠ DESTRUCTIVE: truncates all four people.* tables. Runbook (spec 208 §D):
--   pg_dump people.* snapshot FIRST; timer masked; this mig + new worker image
--   deploy as one atomic unit; manual bootstrap run (DARWINBOX_BOOTSTRAP=1);
--   verify; then re-enable the timer.
--
-- Namespace law (LOCKED, Mohan 2026-08-03): darwinbox_employee_id, emp_id
-- (Snowflake scheduler), specialist_id, mple_user_id are SEPARATE namespaces —
-- joins only through the person row, never by equating ids (mig-104 lesson).
-- Spec: specs/208-people-hub/spec.md
-- Rollback: 190_people_hub_v2.down.sql (schema shape only — data is not
-- restorable; use the pg_dump snapshot from the runbook).
-- ----------------------------------------------------------------------------

BEGIN;

-- 0. Rebaseline — wave-1 + the Jul-31 partial-widening pollution goes away.
TRUNCATE people.movement_event, people.employee_history,
         people.resolution_conflict, people.employee
         RESTART IDENTITY;

-- 1. employee v2 — anchor swap + org fields ---------------------------------

ALTER TABLE people.employee
    ADD COLUMN darwinbox_employee_id   TEXT NOT NULL,
    ADD COLUMN l2_manager_employee_id  TEXT,
    ADD COLUMN l2_manager_name         TEXT,
    ADD COLUMN hod_employee_id         TEXT,
    ADD COLUMN hod_email               TEXT,
    ADD COLUMN date_of_birth           DATE,          -- PII: TrainingAcademy-only grant
    ADD COLUMN is_specialist_scope         BOOLEAN NOT NULL DEFAULT FALSE;

ALTER TABLE people.employee
    ADD CONSTRAINT people_employee_darwinbox_employee_id_key
        UNIQUE (darwinbox_employee_id);

-- email demoted: whole-org rows may lack a company email; it is no longer
-- the anchor and no longer unique (emails get reused after exits).
-- Constraint drops are lookup-based — mig 188 used inline constraints, so
-- names are Postgres defaults (employee_darwinbox_key_key etc.); resolving
-- from pg_constraint is deploy-proof either way.
DO $$
DECLARE c TEXT;
BEGIN
    SELECT conname INTO c FROM pg_constraint
    WHERE conrelid = 'people.employee'::regclass AND contype = 'u'
      AND conkey = (SELECT ARRAY[attnum] FROM pg_attribute
                    WHERE attrelid = 'people.employee'::regclass
                      AND attname = 'darwinbox_key');
    IF c IS NOT NULL THEN
        EXECUTE format('ALTER TABLE people.employee DROP CONSTRAINT %I', c);
    END IF;
END
$$;
ALTER TABLE people.employee ALTER COLUMN darwinbox_key  DROP NOT NULL;
ALTER TABLE people.employee ALTER COLUMN company_email  DROP NOT NULL;

-- lifecycle gains 'pending' (Darwinbox Pending = hired, pre-DOJ);
-- resolution gains 'not_attempted' (non-FieldSpecialist-scope + exited rows are never
-- pushed through the FieldSpecialist-only resolution ladder — they'd only make noise)
DO $$
DECLARE c TEXT;
BEGIN
    FOR c IN SELECT conname FROM pg_constraint
             WHERE conrelid = 'people.employee'::regclass AND contype = 'c'
               AND (pg_get_constraintdef(oid) LIKE '%status%'
                    OR pg_get_constraintdef(oid) LIKE '%resolution%')
    LOOP
        EXECUTE format('ALTER TABLE people.employee DROP CONSTRAINT %I', c);
    END LOOP;
END
$$;
ALTER TABLE people.employee ADD CONSTRAINT people_employee_status_check
    CHECK (status IN ('active','pending','missing','exited'));
ALTER TABLE people.employee ADD CONSTRAINT people_employee_resolution_check
    CHECK (resolution IN ('mobile_unique','email_registry','fuzzy_name',
                          'manual','unresolved','not_attempted'));

CREATE INDEX idx_people_employee_scope ON people.employee (is_specialist_scope)
    WHERE is_specialist_scope;
CREATE INDEX idx_people_employee_key ON people.employee (darwinbox_key)
    WHERE darwinbox_key IS NOT NULL;
-- dup-link guard probes these per resolved row (review finding: mple had none)
CREATE INDEX idx_people_employee_mple ON people.employee (mple_user_id)
    WHERE mple_user_id IS NOT NULL;
-- resolve_row's mobile rung matches on the normalized last-10 expression —
-- give it an expression index instead of a per-row seq scan over master
-- (regexp_replace is IMMUTABLE — probe-rule §5 satisfied)
CREATE INDEX IF NOT EXISTS idx_master_mobile_last10 ON specialist.master
    (RIGHT(regexp_replace(COALESCE(mobile_number,''),'\D','','g'),10));
-- ENRICHED_SQL emp_id fallback arm + registry joins
CREATE INDEX IF NOT EXISTS idx_master_emp_id ON specialist.master (emp_id)
    WHERE emp_id IS NOT NULL;

-- 2. movement_event gains scope_change (internal transfers in/out of the
--    FieldSpecialist universe must reach the MPLE actuation queues) -------------------

DO $$
DECLARE c TEXT;
BEGIN
    FOR c IN SELECT conname FROM pg_constraint
             WHERE conrelid = 'people.movement_event'::regclass AND contype = 'c'
    LOOP
        EXECUTE format('ALTER TABLE people.movement_event DROP CONSTRAINT %I', c);
    END LOOP;
END
$$;
ALTER TABLE people.movement_event ADD CONSTRAINT movement_event_event_type_check
    CHECK (event_type IN
        ('joiner','leaver','manager_change','dept_change',
         'designation_change','location_change','scope_change'));

-- 3. resolution_conflict re-anchored on the employee id (email can be NULL
--    org-wide — the old NOT NULL email anchor would abort whole syncs) -------

ALTER TABLE people.resolution_conflict
    ADD COLUMN darwinbox_employee_id TEXT NOT NULL;
ALTER TABLE people.resolution_conflict ALTER COLUMN darwinbox_key DROP NOT NULL;
DROP INDEX people.idx_people_conflict_open;
CREATE INDEX idx_people_conflict_open
    ON people.resolution_conflict (darwinbox_employee_id)
    WHERE resolved_at IS NULL;

-- 4. hierarchy_v v2 — SAME-NAMESPACE join (darwinbox → darwinbox). The v1
--    join m.emp_id = c.manager_darwinbox_id equated Snowflake EMP_ID with
--    Darwinbox ids — the exact mig-104-class conflation; gone. --------------

DROP VIEW people.hierarchy_v;
CREATE VIEW people.hierarchy_v AS
SELECT r.person_id,
       r.darwinbox_employee_id,
       r.first_name || CASE WHEN r.last_name <> '' THEN ' ' || r.last_name ELSE '' END
           AS name,
       r.company_email,
       m.person_id      AS manager_person_id,
       m.first_name || CASE WHEN m.last_name <> '' THEN ' ' || m.last_name ELSE '' END
           AS manager_resolved_name,
       m.company_email  AS manager_email,
       m.status         AS manager_status,   -- exited managers must be visible
       r.manager_name,
       r.manager_darwinbox_id,
       l2.person_id     AS l2_person_id,
       l2.company_email AS l2_email,
       r.l2_manager_name,
       hod.person_id    AS hod_person_id,
       COALESCE(r.hod_email, hod.company_email) AS hod_email,
       -- ONE escalation rule for every consumer (MPLE files, movements
       -- screen, future person_360): first non-exited of manager → l2 → HOD.
       COALESCE(
           CASE WHEN m.status   IS DISTINCT FROM 'exited' THEN m.company_email  END,
           CASE WHEN l2.status  IS DISTINCT FROM 'exited' THEN l2.company_email END,
           CASE WHEN hod.status IS DISTINCT FROM 'exited'
                THEN COALESCE(r.hod_email, hod.company_email) END
       ) AS effective_manager_email
FROM people.employee r
LEFT JOIN people.employee m
       ON m.darwinbox_employee_id = r.manager_darwinbox_id
LEFT JOIN people.employee l2
       ON l2.darwinbox_employee_id = r.l2_manager_employee_id
LEFT JOIN people.employee hod
       ON hod.darwinbox_employee_id = r.hod_employee_id;

-- 5. joiners_v / leavers_v — FieldSpecialist-scoped (the TrainingAcademy/MPLE audience).
--    Events exist org-wide in movement_event; the views scope them. ----------

DROP VIEW people.joiners_v;
CREATE VIEW people.joiners_v AS
SELECT ev.event_id, ev.event_type, ev.payload, ev.detected_at, e.*
FROM people.movement_event ev
JOIN people.employee e USING (person_id)
WHERE ev.event_type IN ('joiner','scope_change')
  AND ev.academy_acked_at IS NULL
  AND e.is_specialist_scope
  AND e.status IN ('active','pending')
  AND (ev.event_type = 'joiner'
       OR (ev.payload->>'direction') = 'in');

-- leaver rows keep the scope the person HAD when the leaver fired
-- (payload was_specialist_scope) — an exit that also cleared the FieldSpecialist
-- designation must not hide the leaver from the offboard queue.
DROP VIEW people.leavers_v;
CREATE VIEW people.leavers_v AS
SELECT ev.event_id, ev.event_type, ev.payload, ev.detected_at, e.*
FROM people.movement_event ev
JOIN people.employee e USING (person_id)
WHERE ev.event_type IN ('leaver','scope_change')
  AND ev.academy_acked_at IS NULL
  AND ((ev.event_type = 'leaver' AND e.status = 'exited'
        AND (e.is_specialist_scope
             OR (ev.payload->>'was_specialist_scope')::boolean))
       -- transfer OUT of FieldSpecialist scope: still active, but must leave MPLE
       OR (ev.event_type = 'scope_change'
           AND (ev.payload->>'direction') = 'out'));

-- 6. Grants for the new surfaces ---------------------------------------------

-- non-PII new columns → the same reader fan-out as mig 188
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
            EXECUTE format(
              'GRANT SELECT (darwinbox_employee_id, l2_manager_employee_id,
                 l2_manager_name, hod_employee_id, hod_email, is_specialist_scope)
               ON people.employee TO %I', r);
            EXECUTE format('GRANT SELECT ON people.hierarchy_v TO %I', r);
        END IF;
    END LOOP;
END
$$;

-- date_of_birth is PII — TrainingAcademy/orchestrator wall only (same as mobile/email)
GRANT SELECT (date_of_birth) ON people.employee TO voc_academy;
GRANT SELECT (date_of_birth) ON people.employee TO voc_orchestrator;
DO $$ BEGIN
    IF EXISTS (SELECT FROM pg_roles WHERE rolname = 'voc_academy_reader') THEN
        GRANT SELECT (date_of_birth) ON people.employee TO voc_academy_reader;
    END IF;
END $$;

-- re-grant the recreated PII views (DROP VIEW dropped the old grants).
-- voc_darwinbox_sync itself needs them too — its mple-files CLI reads
-- joiners_v/leavers_v + hierarchy_v (review finding: was never granted).
GRANT SELECT ON people.joiners_v, people.leavers_v TO voc_academy;
GRANT SELECT ON people.joiners_v, people.leavers_v TO voc_orchestrator;
GRANT SELECT ON people.joiners_v, people.leavers_v, people.hierarchy_v
    TO voc_darwinbox_sync;
DO $$ BEGIN
    IF EXISTS (SELECT FROM pg_roles WHERE rolname = 'voc_academy_reader') THEN
        GRANT SELECT ON people.joiners_v, people.leavers_v TO voc_academy_reader;
    END IF;
END $$;

INSERT INTO migrations.applied(name) VALUES ('190_people_hub_v2') ON CONFLICT DO NOTHING;

COMMIT;
