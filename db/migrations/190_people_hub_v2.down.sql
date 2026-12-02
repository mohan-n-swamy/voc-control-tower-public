-- 190_people_hub_v2.down.sql — schema-shape rollback only.
-- ⚠ Data is NOT restorable here (189 truncates people.*); restore from the
-- pg_dump snapshot taken in the spec 208 §D runbook.

BEGIN;

DROP VIEW IF EXISTS people.leavers_v;
DROP VIEW IF EXISTS people.joiners_v;
DROP VIEW IF EXISTS people.hierarchy_v;

TRUNCATE people.movement_event, people.employee_history,
         people.resolution_conflict, people.employee RESTART IDENTITY;

ALTER TABLE people.resolution_conflict DROP COLUMN darwinbox_employee_id;
ALTER TABLE people.resolution_conflict ALTER COLUMN darwinbox_key SET NOT NULL;
DROP INDEX IF EXISTS people.idx_people_conflict_open;
CREATE INDEX idx_people_conflict_open ON people.resolution_conflict (darwinbox_key)
    WHERE resolved_at IS NULL;

ALTER TABLE people.movement_event DROP CONSTRAINT movement_event_event_type_check;
ALTER TABLE people.movement_event ADD CONSTRAINT movement_event_event_type_check
    CHECK (event_type IN
        ('joiner','leaver','manager_change','dept_change',
         'designation_change','location_change'));

DROP INDEX IF EXISTS people.idx_people_employee_scope;
DROP INDEX IF EXISTS people.idx_people_employee_key;

ALTER TABLE people.employee DROP CONSTRAINT people_employee_resolution_check;
ALTER TABLE people.employee ADD CONSTRAINT people_employee_resolution_check
    CHECK (resolution IN ('mobile_unique','email_registry','fuzzy_name',
                          'manual','unresolved'));
ALTER TABLE people.employee DROP CONSTRAINT people_employee_status_check;
ALTER TABLE people.employee ADD CONSTRAINT people_employee_status_check
    CHECK (status IN ('active','missing','exited'));

ALTER TABLE people.employee ALTER COLUMN company_email SET NOT NULL;
ALTER TABLE people.employee ALTER COLUMN darwinbox_key SET NOT NULL;
ALTER TABLE people.employee ADD CONSTRAINT people_employee_darwinbox_key_key
    UNIQUE (darwinbox_key);

ALTER TABLE people.employee
    DROP COLUMN darwinbox_employee_id,
    DROP COLUMN l2_manager_employee_id,
    DROP COLUMN l2_manager_name,
    DROP COLUMN hod_employee_id,
    DROP COLUMN hod_email,
    DROP COLUMN date_of_birth,
    DROP COLUMN is_specialist_scope;

-- restore v1 views (mig 188 definitions)
CREATE VIEW people.hierarchy_v AS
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

CREATE VIEW people.leavers_v AS
SELECT ev.event_id, ev.payload, ev.detected_at, e.*
FROM people.movement_event ev
JOIN people.employee e USING (person_id)
WHERE ev.event_type = 'leaver' AND ev.academy_acked_at IS NULL
  AND e.status = 'exited';

GRANT SELECT ON people.joiners_v, people.leavers_v TO voc_academy;
GRANT SELECT ON people.joiners_v, people.leavers_v TO voc_orchestrator;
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
DO $$ BEGIN
    IF EXISTS (SELECT FROM pg_roles WHERE rolname = 'voc_academy_reader') THEN
        GRANT SELECT ON people.joiners_v, people.leavers_v TO voc_academy_reader;
    END IF;
END $$;

DELETE FROM migrations.applied WHERE name = '190_people_hub_v2';

COMMIT;
