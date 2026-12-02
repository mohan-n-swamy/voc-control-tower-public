-- 198_department_canonical_v2.sql
-- TrainingAcademy: make the department list MECE.
--
-- What was wrong (probed prod 2026-08-28):
--   * mig 174 seeded the alias table with INITCAP output, so every acronym was
--     mangled: CCS -> "Ccs", ServiceHub -> "Occ", IS -> "Is", OMT -> "Omt", CRM -> "Crm".
--   * assignment_department_attribution_v returned the RAW history old_value on
--     the exact path and department_canonical on the fallback path, so one
--     department showed up twice ("Logistics" x10,367 and "Logistic" x3;
--     "IS" x281 next to "Is"; "CCS" next to "Ccs").
--   * /summary and the department drill-down read ur.department (raw), while
--     course detail read the view and CourseConfig read department_canonical -
--     three surfaces, three spellings.
--   * TrainingAcademy.course_config.dept_mandatory stored whatever spelling the screen
--     offered at the time: "Empathy Building" lists both "CCS" and "Ccs"; the
--     seeded Specialised courses say "CCS","IS","OMT" which never matched the
--     canonical "Ccs","Is","Omt", so those policies silently missed everyone.
--
-- Fix: ONE function, training.canonical_department(text), is the single source
-- for canonical spelling. Alias lookup is case-insensitive on a whitespace
-- collapsed key; the fallback keeps the source case (no INITCAP). Every
-- reader goes through it: the view (both branches), the registry backfill,
-- the sync worker (src/workers/mple_user_registry_sync.py), the policy arrays.
--
-- Deliberately NOT merged (org question, flagged to Mohan 2026-08-28):
--   "Training" (2 active) stays separate from "Training & Development".

BEGIN;

-- 1. Repair the seed rows: acronyms keep their case.
UPDATE training.department_alias SET canonical_name = v.canonical, source = 'manual', updated_at = NOW()
  FROM (VALUES
    ('CCS', 'CCS'),
    ('CEO', 'CEO'),
    ('CRM', 'CRM'),
    ('IS', 'IS'),
    ('ServiceHub', 'ServiceHub'),
    ('OMT', 'OMT'),
    ('Doctor OMT', 'Doctor OMT'),
    ('Partner OMT', 'Partner OMT')
  ) AS v(raw, canonical)
 WHERE training.department_alias.raw_name = v.raw;

-- 2. Spellings seen in prod (registry + history) that are the same department.
--    Case variants ("AT Home", "Ccs") need no row: the lookup is case-insensitive.
INSERT INTO training.department_alias (raw_name, canonical_name, source) VALUES
    ('At - Home',    'At Home',                'manual'),
    ('At Home',      'At Home',                'manual'),
    ('E-Clinic',     'E-Clinic',               'manual'),
    ('Logistic',     'Logistics',              'manual'),
    ('T & D',        'Training & Development', 'manual'),
    ('Inside Sales', 'Inside Sales',           'manual'),
    ('Operations',   'Operations',             'manual')
ON CONFLICT (raw_name) DO UPDATE
   SET canonical_name = EXCLUDED.canonical_name, source = 'manual', updated_at = NOW();

-- 3. Lookups are case-insensitive, so two rows that differ only by case must
--    agree on the canonical name. (A unique index is too strict: legitimate
--    raw variants like "At Home" / "AT Home" may both exist as rows.)
DO $$
DECLARE conflicting INT;
BEGIN
    SELECT COUNT(*) INTO conflicting
      FROM (SELECT LOWER(BTRIM(REGEXP_REPLACE(raw_name, '\s+', ' ', 'g'))) AS k
              FROM training.department_alias
             GROUP BY 1 HAVING COUNT(DISTINCT canonical_name) > 1) x;
    IF conflicting > 0 THEN
        RAISE EXCEPTION 'department_alias: % keys map to more than one canonical name', conflicting;
    END IF;
END
$$;

-- 4. The single source of canonical spelling.
CREATE OR REPLACE FUNCTION training.canonical_department(raw TEXT)
RETURNS TEXT
LANGUAGE sql
STABLE
AS $fn$
    WITH k AS (
        SELECT NULLIF(BTRIM(REGEXP_REPLACE(COALESCE(raw, ''), '\s+', ' ', 'g')), '') AS key
    )
    SELECT COALESCE(
        (SELECT a.canonical_name
           FROM training.department_alias a, k
          WHERE LOWER(BTRIM(REGEXP_REPLACE(a.raw_name, '\s+', ' ', 'g'))) = LOWER(k.key)
          ORDER BY (a.raw_name = k.key) DESC, a.raw_name
          LIMIT 1),
        (SELECT key FROM k)
    );
$fn$;

COMMENT ON FUNCTION training.canonical_department(TEXT) IS
    'Single source for canonical department spelling. Case-insensitive alias lookup on a '
    'whitespace-collapsed key; fallback keeps the source case. Every department read '
    '(registry, attribution view, policy arrays, sync worker) must go through this.';

ALTER FUNCTION training.canonical_department(TEXT) OWNER TO voc_training;
GRANT EXECUTE ON FUNCTION training.canonical_department(TEXT) TO voc_orchestrator;

-- 5. Re-derive every registry row (not only aliased ones).
UPDATE training.user_registry
   SET department_canonical = training.canonical_department(department)
 WHERE department IS NOT NULL
   AND department_canonical IS DISTINCT FROM training.canonical_department(department);

-- 6. The view: BOTH branches canonical, so history spellings cannot leak.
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
            COALESCE(training.canonical_department(next_department.old_value), 'Unknown')
        ELSE
            COALESCE(NULLIF(BTRIM(registry.department_canonical), ''),
                     training.canonical_department(registry.department),
                     'Unknown')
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

COMMENT ON VIEW training.assignment_department_attribution_v IS
    'Assignment-wave organisation attribution. Department is canonical on BOTH the '
    'history path and the registry fallback (training.canonical_department), so a '
    'department has exactly one spelling everywhere. Designation is exact only when '
    'a credible post-assignment change proves the historical old_value. Manager and '
    'location are current-registry fallbacks and are always marked inexact.';

-- 7. Policy arrays: canonical, de-duplicated, sorted. "Empathy Building" held both
--    "CCS" and "Ccs"; seeded rows held "CCS","IS","OMT" that matched nothing.
UPDATE TrainingAcademy.course_config cc
   SET dept_mandatory = sub.depts
  FROM (
        SELECT course_name,
               ARRAY(SELECT DISTINCT training.canonical_department(d)
                       FROM unnest(dept_mandatory) AS d
                      WHERE training.canonical_department(d) IS NOT NULL
                      ORDER BY 1) AS depts
          FROM TrainingAcademy.course_config
         WHERE cardinality(dept_mandatory) > 0
       ) sub
 WHERE cc.course_name = sub.course_name
   AND cc.dept_mandatory IS DISTINCT FROM sub.depts;

-- 8. Prove it: no two canonical spellings differ only by case, no orphan rows.
DO $$
DECLARE
    dupes INT;
    orphans INT;
BEGIN
    SELECT COUNT(*) - COUNT(DISTINCT LOWER(department_canonical)) INTO dupes
      FROM (SELECT DISTINCT department_canonical FROM training.user_registry
             WHERE department_canonical IS NOT NULL) d;
    IF dupes > 0 THEN
        RAISE EXCEPTION 'department_canonical still has % case-variant duplicates', dupes;
    END IF;

    SELECT COUNT(*) INTO orphans
      FROM training.user_registry
     WHERE department IS NOT NULL AND department_canonical IS NULL;
    IF orphans > 0 THEN
        RAISE EXCEPTION 'Backfill incomplete: % rows have department but no canonical', orphans;
    END IF;
END
$$;

INSERT INTO migrations.applied(name)
VALUES ('198_department_canonical_v2')
ON CONFLICT DO NOTHING;

COMMIT;
