#!/usr/bin/env bash
# seed-training-matrix.sh — derive TrainingAcademy.training_matrix rows from
# TrainingAcademy.course_config.role_mandatory (the real, training-team-maintained
# persona→course mapping) so specialist_wbr.certification_due_v stops returning
# 0 rows.
#
# WHY: training_matrix holds only the 4 fixture rows migration 148 copied from
# data/TrainingAcademy-config/training_matrix.csv ('Trainer'/'Onboarder'/'Clinician' —
# sample values). certification_due_v (migration 203) joins
# training_matrix.designation_code = people.employee.designation_code, which
# holds DES_xxx codes — overlap today: 0 rows. No worker/API writes
# training_matrix (repo-wide sweep: the only INSERT is migration 148).
#
# WHAT IS DERIVED (SELECT-driven, nothing invented):
#   role_mandatory on course_config holds personas {specialist,RUNNER,CONNECTOR}
#   (matches specialist_360.identity.persona_raw), edited live by the training
#   team (last_edited_by: TrainingLead@, TrainingLead.bs@). We map:
#     designation_code → dominant persona of its identity-linked holders
#                        (same join as the view: pe.specialist_id = i.specialist_id,
#                        i.status='active', i.is_deleted=false)
#     persona → courses where persona = ANY(role_mandatory)
#               AND cc.kind='certifying'  (explicitly excludes the four
#               in_person intervention pseudo-courses whose role_mandatory
#               still holds legacy boolean text {true,false,false})
#   → (designation_code, course_name, mandatory=true)
#
# INSERT-ONLY: ON CONFLICT DO NOTHING. Removal of matrix rows is a
# migration-level decision (migration 183's contract) — this script never
# deletes, except --purge-placeholders, which removes EXACTLY the 4 literal
# migration-148 fixture rows and nothing else.
#
# USAGE (on the prod host, or anywhere with PGURL set):
#   ./seed-training-matrix.sh                       # DRY-RUN (default): counts, rows, view simulation
#   ./seed-training-matrix.sh --apply               # idempotent insert
#   ./seed-training-matrix.sh --apply --purge-placeholders
set -euo pipefail

APPLY=0
PURGE=0
for arg in "$@"; do
  case "$arg" in
    --apply) APPLY=1 ;;
    --dry-run) APPLY=0 ;;
    --purge-placeholders) PURGE=1 ;;
    *) echo "unknown arg: $arg" >&2; exit 3 ;;
  esac
done

if [[ -z "${PGURL:-}" ]]; then
  ENV_FILE="${VOC_ENV_FILE:-/opt/voc-control-tower/.env}"
  if [[ ! -f "$ENV_FILE" ]]; then
    echo "no PGURL and no $ENV_FILE — set PGURL or run on the prod host" >&2
    exit 3
  fi
  set -a; . "$ENV_FILE"; set +a
  PGURL="postgresql://voc_ct_admin:${VOC_PG_ADMIN_PASSWORD}@127.0.0.1:5434/${PG_DB:-voc_control_tower}"
fi

# Single source for the derived rows — drives dry-run, simulation, and apply.
DERIVED_CTES=$(cat <<'SQL'
WITH holder AS (
  -- persona distribution per designation, over the SAME population the view
  -- sees (pe.specialist_id = i.specialist_id, active, not deleted; no employee_status
  -- filter — the view has none)
  SELECT pe.designation_code, i.persona_raw, count(*) AS c
    FROM people.employee pe
    JOIN specialist_360.identity i ON i.specialist_id = pe.specialist_id
   WHERE i.status = 'active' AND i.is_deleted = FALSE
     AND pe.designation_code IS NOT NULL
     AND nullif(i.persona_raw, '') IS NOT NULL
   GROUP BY 1, 2
),
dominant AS (
  SELECT DISTINCT ON (designation_code) designation_code, persona_raw
    FROM holder
   ORDER BY designation_code, c DESC, persona_raw
),
derived AS (
  SELECT d.designation_code, cc.course_name, TRUE AS mandatory
    FROM dominant d
    JOIN TrainingAcademy.course_config cc ON d.persona_raw = ANY (cc.role_mandatory)
   WHERE cc.kind = 'certifying'
),
new_rows AS (
  SELECT dv.* FROM derived dv
  WHERE NOT EXISTS (SELECT 1 FROM TrainingAcademy.training_matrix tm
                     WHERE tm.designation_code = dv.designation_code
                       AND tm.course_name = dv.course_name)
)
SQL
)

if [[ "$APPLY" -eq 0 ]]; then
  echo "== DRY-RUN (no writes) =="
  psql "$PGURL" -v ON_ERROR_STOP=1 <<SQL
${DERIVED_CTES}
SELECT 'derived_rows' AS bucket, count(*) FROM derived
UNION ALL SELECT 'new_rows_to_insert', count(*) FROM new_rows
UNION ALL SELECT 'existing_matrix_rows', count(*) FROM TrainingAcademy.training_matrix
UNION ALL SELECT 'distinct_designations_derived', count(DISTINCT designation_code) FROM derived;
SQL
  psql "$PGURL" -v ON_ERROR_STOP=1 <<SQL
${DERIVED_CTES}
SELECT * FROM new_rows ORDER BY designation_code, course_name;
SQL
  echo "== SIMULATION: certification_due_v with derived rows (SELECT-only) =="
  psql "$PGURL" -v ON_ERROR_STOP=1 <<SQL
${DERIVED_CTES}
, mandatory AS (
  SELECT m.designation_code, m.course_name, cc.validity_months
    FROM (SELECT designation_code, course_name FROM derived
          UNION SELECT designation_code, course_name
            FROM TrainingAcademy.training_matrix WHERE mandatory) m
    JOIN TrainingAcademy.course_config cc ON cc.course_name = m.course_name
),
mple AS (
  SELECT DISTINCT ON (s.employee_code, s.training_name)
         s.employee_code, s.training_name AS course_name,
         s.completed_at, s.ladder_level
    FROM TrainingAcademy.learner_course_snapshot s
   ORDER BY s.employee_code, s.training_name, s.assigned_at DESC
),
joined AS (
  SELECT i.specialist_id, m.course_name, m.validity_months,
         p.completed_at AS last_completed_at, p.ladder_level AS last_mple_level
    FROM specialist_360.identity i
    JOIN people.employee pe ON pe.specialist_id = i.specialist_id
    JOIN mandatory m ON m.designation_code = pe.designation_code
    LEFT JOIN mple p ON p.employee_code = i.emp_id AND p.course_name = m.course_name
   WHERE i.status = 'active' AND i.is_deleted = FALSE
)
SELECT CASE
    WHEN last_completed_at IS NULL
         AND (last_mple_level IS NULL
              OR last_mple_level NOT IN ('completed','expert_certified')) THEN 'never'
    WHEN validity_months IS NOT NULL
         AND last_completed_at + (validity_months || ' months')::interval < now() THEN 'due'
    ELSE 'valid'
  END AS due_state,
  count(*) AS rows, count(DISTINCT specialist_id) AS specialist
FROM joined GROUP BY 1 ORDER BY 1;
SQL
  echo "Dry-run only. Re-run with --apply to write."
  exit 0
fi

echo "== APPLY: INSERT into TrainingAcademy.training_matrix (ON CONFLICT DO NOTHING) =="
psql "$PGURL" -v ON_ERROR_STOP=1 <<SQL
BEGIN;
${DERIVED_CTES}
INSERT INTO TrainingAcademy.training_matrix (designation_code, course_name, mandatory)
SELECT designation_code, course_name, mandatory FROM derived
ON CONFLICT (designation_code, course_name) DO NOTHING;
COMMIT;
SELECT count(*) AS training_matrix_rows_after FROM TrainingAcademy.training_matrix;
SQL

if [[ "$PURGE" -eq 1 ]]; then
  echo "== PURGE: removing the 4 literal migration-148 fixture rows =="
  psql "$PGURL" -v ON_ERROR_STOP=1 <<'SQL'
BEGIN;
DELETE FROM TrainingAcademy.training_matrix
 WHERE (designation_code, course_name) IN
       (('Trainer',   'Painless Prick'),
        ('Trainer',   'Bloodborne Basics'),
        ('Onboarder', 'Bloodborne Basics'),
        ('Clinician', 'Soft Skills for Ops'));
COMMIT;
SELECT count(*) AS training_matrix_rows_after FROM TrainingAcademy.training_matrix;
SQL
fi
