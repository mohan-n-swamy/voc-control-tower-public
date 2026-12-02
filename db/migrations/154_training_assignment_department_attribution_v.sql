-- 154_training_assignment_department_attribution_v.sql
-- TrainingAcademy S4: attribute each assignment wave to the learner's organisation
-- state when the course was assigned, without pretending the field-change log
-- is a full SCD2 table.
--
-- training.user_registry_history has one row per CHANGE only. It has no insert
-- baseline and no effective_from/effective_to interval. Therefore:
--   * exact department/designation = registry tracking began on/before the
--     assignment AND the earliest credible same-field change strictly after
--     assigned_at; its old_value held immediately before that change;
--   * fallback = current user_registry value when no such row exists; fallback
--     is always marked attribution_exact = FALSE;
--   * manager/location = current registry fallback only. The history feed has
--     no approved baseline/interval contract for either dimension, so these
--     columns are deliberately never labelled exact.
--
-- Null-to-value and value-to-null changes are deliberately not evidence. Live
-- history contains bulk field wipes/restores from stale worker payloads; treating
-- those as transfers would manufacture 98%+ "exact" coverage from bad data.
--
-- One row per (learner, course, assignment wave). Consumers can aggregate
-- attribution_exact to publish coverage instead of overstating history quality.

BEGIN;

CREATE VIEW training.assignment_department_attribution_v AS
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

COMMENT ON VIEW training.assignment_department_attribution_v IS
    'Assignment-wave organisation attribution. Department and designation are '
    'exact only when a credible post-assignment change proves the historical '
    'old_value. Manager and location are current-registry fallbacks and are '
    'always marked inexact.';

INSERT INTO migrations.applied(name)
VALUES ('154_training_assignment_department_attribution_v')
    ON CONFLICT DO NOTHING;

COMMIT;
