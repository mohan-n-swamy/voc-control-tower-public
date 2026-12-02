-- 174_department_alias_and_canonical.down.sql
-- Rollback C5 department canonicalization.
-- Restores assignment_department_attribution_v fallback to raw registry.department
-- (pre-C5 shape from mig 154).

BEGIN;

-- Restore pre-C5 view definition (fallback → registry.department).
CREATE OR REPLACE VIEW training.assignment_department_attribution_v AS
WITH assignment_waves AS (
    SELECT DISTINCT
           mme.mple_user_id,
           mme.training_name,
           mme.assigned_at
      FROM training.mple_module_event mme
)
SELECT
    waves.mple_user_id,
    registry.employee_code,
    waves.training_name,
    waves.assigned_at,
    CASE
        WHEN next_department.history_id IS NOT NULL THEN
            COALESCE(NULLIF(BTRIM(next_department.old_value), ''), 'Unknown')
        ELSE
            COALESCE(NULLIF(BTRIM(registry.department), ''), 'Unknown')
    END AS department_at_assignment,
    (next_department.history_id IS NOT NULL) AS attribution_exact,
    CASE
        WHEN next_department.history_id IS NOT NULL THEN 'history_old_value'
        ELSE 'current_registry_fallback'
    END AS attribution_source,
    CASE
        WHEN next_designation.history_id IS NOT NULL THEN
            COALESCE(NULLIF(BTRIM(next_designation.old_value), ''), 'Unknown')
        ELSE
            COALESCE(NULLIF(BTRIM(registry.designation), ''), 'Unknown')
    END AS designation_at_assignment,
    (next_designation.history_id IS NOT NULL) AS designation_attribution_exact,
    CASE
        WHEN next_designation.history_id IS NOT NULL THEN 'history_old_value'
        ELSE 'current_registry_fallback'
    END AS designation_attribution_source,
    NULLIF(BTRIM(registry.reporting_manager_id), '') AS manager_at_assignment,
    FALSE AS manager_attribution_exact,
    'current_registry_fallback'::text AS manager_attribution_source,
    COALESCE(
        NULLIF(BTRIM(registry.head_qtr), ''),
        NULLIF(BTRIM(registry.zone), ''),
        NULLIF(BTRIM(registry.region), '')
    ) AS location_at_assignment,
    FALSE AS location_attribution_exact,
    'current_registry_fallback'::text AS location_attribution_source
FROM assignment_waves waves
JOIN training.user_registry registry
  ON registry.mple_user_id = waves.mple_user_id
LEFT JOIN LATERAL (
    SELECT history.history_id,
           history.old_value
      FROM training.user_registry_history history
     WHERE history.employee_code = registry.employee_code
       AND history.field_changed = 'department'
       AND registry.created_at <= waves.assigned_at
       AND history.changed_at > waves.assigned_at
       AND NULLIF(BTRIM(history.old_value), '') IS NOT NULL
       AND NULLIF(BTRIM(history.new_value), '') IS NOT NULL
       AND BTRIM(history.old_value) <> BTRIM(history.new_value)
     ORDER BY history.changed_at ASC, history.history_id ASC
     LIMIT 1
) next_department ON TRUE
LEFT JOIN LATERAL (
    SELECT history.history_id,
           history.old_value
      FROM training.user_registry_history history
     WHERE history.employee_code = registry.employee_code
       AND history.field_changed = 'designation'
       AND registry.created_at <= waves.assigned_at
       AND history.changed_at > waves.assigned_at
       AND NULLIF(BTRIM(history.old_value), '') IS NOT NULL
       AND NULLIF(BTRIM(history.new_value), '') IS NOT NULL
       AND BTRIM(history.old_value) <> BTRIM(history.new_value)
     ORDER BY history.changed_at ASC, history.history_id ASC
     LIMIT 1
) next_designation ON TRUE;

ALTER VIEW training.assignment_department_attribution_v OWNER TO voc_training;
GRANT SELECT ON training.assignment_department_attribution_v TO voc_orchestrator;
REVOKE ALL ON training.assignment_department_attribution_v FROM PUBLIC;

ALTER TABLE training.user_registry
DROP COLUMN IF EXISTS department_canonical;

DROP TABLE IF EXISTS training.department_alias CASCADE;

DELETE FROM migrations.applied
 WHERE name = '174_department_alias_and_canonical';

COMMIT;
