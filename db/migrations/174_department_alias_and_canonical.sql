-- 174_department_alias_and_canonical.sql
-- TrainingAcademy v1.1: department canonicalization (C5).
--
-- Creates two new artifacts:
-- 1. training.department_alias — raw_name (PK) → canonical_name mapping
--    (populated from seed CSV, extensible for manual aliases)
-- 2. training.user_registry.department_canonical — TEXT column
--    (computed on upsert via: COALESCE(alias.canonical_name, INITCAP(TRIM(regexp_replace(department, '\s+', ' ', 'g')))))
--
-- Rationale: department names are entered raw (inconsistent case, extra spaces,
-- typos). Canonical form is single source for GROUP BY/DISTINCT/filter across
-- all TrainingAcademy surfaces. Alias table allows manual corrections post-sync.
--
-- Backfill: rows without a canonical value after migration = data error; caught
-- by G-guard (data-quality-check.sh).
--
-- Note: migration number is 174 (not 169 as in C5.md draft) because 169 is
-- already taken by 169_freshdesk_fetch_log_skipped_reason_add_deadline_timeout.
--
-- Also redefines training.assignment_department_attribution_v fallback path to
-- read department_canonical (CREATE OR REPLACE — 154 already applied in prod).

BEGIN;

CREATE TABLE training.department_alias (
    raw_name TEXT PRIMARY KEY,
    canonical_name TEXT NOT NULL,
    source TEXT NOT NULL DEFAULT 'seed',
    created_at TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT CURRENT_TIMESTAMP
);

COMMENT ON TABLE training.department_alias IS
    'Mapping from raw Mple department strings to canonical (normalized) names. '
    'Created from seed (DISTINCT departments at build-time), extensible for manual corrections.';

COMMENT ON COLUMN training.department_alias.raw_name IS
    'Exact string as it appears in training.user_registry.department (PK).';

COMMENT ON COLUMN training.department_alias.canonical_name IS
    'Normalized form: INITCAP(TRIM(regexp_replace(raw_name, ''\s+'', '' '', ''g'')))';

COMMENT ON COLUMN training.department_alias.source IS
    'seed | manual | (future) — distinguishes auto-seeded vs hand-corrected aliases.';

ALTER TABLE training.department_alias OWNER TO voc_training;
GRANT SELECT ON training.department_alias TO voc_orchestrator;
REVOKE ALL ON training.department_alias FROM PUBLIC;

-- Add canonical column to user_registry.
ALTER TABLE training.user_registry
ADD COLUMN IF NOT EXISTS department_canonical TEXT;

COMMENT ON COLUMN training.user_registry.department_canonical IS
    'Canonical department name (normalized + alias-resolved). Computed on every sync upsert. '
    'Nullable only during migration; should be NOT NULL after backfill. Used by all TrainingAcademy '
    'department GROUP BY/DISTINCT/filter surfaces (not raw .department column).';

-- Seed aliases from live DISTINCT probe (run by scripts/seed_department_aliases.py at build-time).
-- CSV file: db/migrations/174_department_alias_seed.csv (generated, then committed to version control).
-- This ensures that the migration is deterministic: same seed data for all deployments.
INSERT INTO training.department_alias (raw_name, canonical_name, source) VALUES
('CCS','Ccs','seed'),
('CEO','Ceo','seed'),
('Control Tower','Control Tower','seed'),
('CRM','Crm','seed'),
('Doctor OMT','Doctor Omt','seed'),
('IS','Is','seed'),
('Logistics','Logistics','seed'),
('Marketing','Marketing','seed'),
('ServiceHub','Occ','seed'),
('OMT','Omt','seed'),
('Partner OMT','Partner Omt','seed'),
('Retail','Retail','seed'),
('Sales','Sales','seed'),
('Training','Training','seed'),
('Training & Development','Training & Development','seed')
ON CONFLICT (raw_name) DO NOTHING;

-- Backfill: populate department_canonical for all rows where department IS NOT NULL.
-- Normalization: INITCAP(TRIM(regexp_replace(department, '\s+', ' ', 'g')))
-- + alias lookup (fallback to normalized if no alias exists).
UPDATE training.user_registry ur
  SET department_canonical = COALESCE(
        alias.canonical_name,
        INITCAP(TRIM(REGEXP_REPLACE(ur.department, '\s+', ' ', 'g')))
      )
 FROM (SELECT raw_name, canonical_name FROM training.department_alias) alias
 WHERE ur.department IS NOT NULL
   AND ur.department = alias.raw_name;

-- Backfill rows where no alias exists (fallback to normalized form).
UPDATE training.user_registry ur
  SET department_canonical = INITCAP(TRIM(REGEXP_REPLACE(ur.department, '\s+', ' ', 'g')))
 WHERE ur.department IS NOT NULL
   AND ur.department_canonical IS NULL;

-- Verify backfill completeness.
DO $$
DECLARE
    orphan_count INT;
BEGIN
    SELECT COUNT(*) INTO orphan_count
      FROM training.user_registry
     WHERE department IS NOT NULL
       AND department_canonical IS NULL;

    IF orphan_count > 0 THEN
        RAISE EXCEPTION 'Backfill incomplete: % rows have department but no canonical', orphan_count;
    END IF;
END
$$;

-- Redefine attribution view: fallback path uses department_canonical.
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
            COALESCE(NULLIF(BTRIM(registry.department_canonical), ''), 'Unknown')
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
    'old_value. Fallback department uses department_canonical (C5). Manager and '
    'location are current-registry fallbacks and are always marked inexact.';

INSERT INTO migrations.applied(name)
VALUES ('174_department_alias_and_canonical')
    ON CONFLICT DO NOTHING;

COMMIT;
