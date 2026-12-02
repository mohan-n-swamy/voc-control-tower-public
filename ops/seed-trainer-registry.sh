#!/usr/bin/env bash
# seed-trainer-registry.sh — seed TrainingAcademy.trainer_registry from Mohan's roster.
#
# WHY: trainer_registry gated V2-LOG's actor→trainer resolution
# (src/services/specialist_360_api/routes/training_log.py:_resolve_trainer, email
# match) behind an specialist_id PK/FK — but trainers are not FieldSpecialist, so most of
# the roster could never be registered (403 "not registered as trainer").
# Migration 221 makes email the identity (trainer_id surrogate PK, specialist_id
# nullable link); this script seeds ALL roster trainers, specialist-linked or not.
#
# SOURCE OF TRUTH — the embedded roster below (roster given by Mohan
# 2026-08-31; email is the identity, Mohan's spelling wins over
# training.user_registry, which holds at least one typo'd domain:
# trainer5@typo-domain.example.org). Two groups: field (16) + crm (6).
#
# Per-row derivation (SELECT-driven, nothing invented except the courses
# policy default):
#   - email          — the roster spelling, verbatim
#   - name_full      — people.employee (first+last via company_email match),
#                      fallback: the roster name
#   - specialisation — training.user_registry.designation where the email
#                      matches an active row, else NULL
#   - specialist_id      — user_registry.employee_code → exact
#                      specialist_360.identity.emp_id (status='active',
#                      is_deleted=false; ties broken by latest
#                      snowflake_synced_at), else NULL. NO fuzzy/ltrim join:
#                      trimmed-zero joins provably hit other people
#                      (emp 0023 → "Sample Testing specialist").
#   - courses_facilitated — POLICY DEFAULT: the delivery_mode='in_person' set
#                      from TrainingAcademy.course_config (the only courses V2-LOG can
#                      log). Not derived truth — the training team owns the
#                      real per-trainer list. --empty-courses seeds '{}'.
#                      A non-empty existing list is NEVER overwritten.
#
# USAGE (on the prod host, or anywhere with PGURL set):
#   ./seed-trainer-registry.sh                  # DRY-RUN (default): prints rows, writes nothing
#   ./seed-trainer-registry.sh --apply          # idempotent UPSERT (requires migration 221)
#   ./seed-trainer-registry.sh --apply --empty-courses
#
# Idempotent: re-run → 0 net new rows. ON CONFLICT (lower(email)) DO UPDATE
# refreshes name/specialisation, fills specialist_id only where it was NULL, and
# never clobbers a non-empty courses_facilitated.
set -euo pipefail

APPLY=0
EMPTY_COURSES=0
for arg in "$@"; do
  case "$arg" in
    --apply) APPLY=1 ;;
    --dry-run) APPLY=0 ;;
    --empty-courses) EMPTY_COURSES=1 ;;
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

# Single source for the candidate set — the same CTEs drive dry-run and apply.
# roster given by Mohan 2026-08-31 (email = identity; field 16 + crm 6 = 22).
CANDIDATE_CTES=$(cat <<'SQL'
WITH roster(email, roster_name, team) AS (VALUES
  -- field trainers (Mohan 2026-08-31)
  ('staff25@ops.example.org',          'FieldTrainerA',          'field'),
  ('staff16@ops.example.org',            'ClinicalLead ClinicalAuditor',        'field'),
  ('staff26@ops.example.org',         'FieldTrainerG',              'field'),
  ('staff27@ops.example.org', 'FieldTrainerB',      'field'),
  ('staff28@ops.example.org', 'FieldTrainerC',       'field'),
  ('staff29@ops.example.org',  'FieldTrainerD',        'field'),
  ('staff30@ops.example.org',      'FieldTrainerE',            'field'),
  ('staff31@ops.example.org',       'FieldTrainerH',             'field'),
  ('staff32@ops.example.org',      'FieldTrainerI',            'field'),
  ('staff33@ops.example.org',          'FieldTrainerJ',                'field'),
  ('staff34@ops.example.org',    'FieldTrainerK',          'field'),
  ('staff35@ops.example.org',        'FieldTrainerL',             'field'),
  ('staff36@ops.example.org',         'FieldTrainerM',      'field'),
  ('staff37@ops.example.org',        'FieldTrainerN',              'field'),
  ('staff38@ops.example.org',  'FieldTrainerO','field'),
  ('staff39@ops.example.org',     'FieldTrainerF',        'field'),
  -- crm training team (Mohan 2026-08-31, second list)
  ('staff40@ops.example.org',      'CrmTrainerB',            'crm'),
  ('staff41@ops.example.org',         'CrmTrainerA',          'crm'),
  ('staff15@ops.example.org',        'TrainingLeadB',              'crm'),
  ('staff14@ops.example.org',      'TrainingLead',            'crm'),
  ('staff42@ops.example.org',     'TrainingAuthorA',           'crm'),
  ('staff43@ops.example.org',         'CrmTrainerC',               'crm')
),
ur AS (
  SELECT DISTINCT ON (lower(u.email))
         lower(u.email) AS email, u.employee_code, u.designation
    FROM training.user_registry u
   WHERE u.is_active AND u.email IS NOT NULL AND u.email <> ''
   ORDER BY lower(u.email), u.employee_code
),
resolved AS (
  SELECT r.email, r.roster_name, r.team,
         ur.employee_code, ur.designation,
         i.specialist_id,
         nullif(trim(coalesce(e.first_name,'') || ' ' || coalesce(e.last_name,'')), '') AS emp_name
    FROM roster r
    LEFT JOIN ur ON ur.email = lower(r.email)
    LEFT JOIN LATERAL (
      -- exact emp_id join only; latest snowflake sync wins on duplicates
      SELECT id.specialist_id
        FROM specialist_360.identity id
       WHERE id.emp_id = ur.employee_code
         AND id.status = 'active' AND id.is_deleted = FALSE
       ORDER BY id.snowflake_synced_at DESC NULLS LAST, id.specialist_id DESC
       LIMIT 1
    ) i ON TRUE
    LEFT JOIN people.employee e ON lower(e.company_email) = lower(r.email)
),
courses AS (
  SELECT CASE WHEN :'empty_courses' = '1' THEN '{}'::text[]
              ELSE coalesce(
                     (SELECT array_agg(course_name ORDER BY course_name)
                        FROM TrainingAcademy.course_config
                       WHERE delivery_mode = 'in_person'),
                     '{}'::text[])
         END AS facilitated
),
seedable AS (
  SELECT s.email,                                   -- roster spelling, verbatim
         coalesce(s.emp_name, s.roster_name) AS name_full,
         s.designation                       AS specialisation,
         s.specialist_id,
         s.team,
         c.facilitated                       AS courses_facilitated
    FROM resolved s
   CROSS JOIN courses c
)
SQL
)

if [[ "$APPLY" -eq 0 ]]; then
  echo "== DRY-RUN (no writes) =="
  psql "$PGURL" -v ON_ERROR_STOP=1 -v empty_courses="$EMPTY_COURSES" <<SQL
${CANDIDATE_CTES}
SELECT 'roster' AS bucket, count(*) FROM seedable
UNION ALL
SELECT 'with_specialist_id', count(*) FROM seedable WHERE specialist_id IS NOT NULL
UNION ALL
SELECT 'without_specialist_id', count(*) FROM seedable WHERE specialist_id IS NULL
UNION ALL
SELECT 'already_in_registry', count(*) FROM TrainingAcademy.trainer_registry;
SQL
  psql "$PGURL" -v ON_ERROR_STOP=1 -v empty_courses="$EMPTY_COURSES" <<SQL
${CANDIDATE_CTES}
SELECT email, name_full, specialisation, specialist_id, team FROM seedable ORDER BY team, email;
SQL
  echo "Dry-run only. Re-run with --apply to write."
  exit 0
fi

# --apply needs migration 221 (email NOT NULL, full lower(email) unique index,
# nullable specialist_id) — refuse loudly on the pre-221 shape.
MIG_OK=$(psql "$PGURL" -t -A -c "SELECT count(*) FROM information_schema.columns
  WHERE table_schema = 'trainingacademy' AND table_name='trainer_registry' AND column_name='trainer_id'")
if [[ "$MIG_OK" != "1" ]]; then
  echo "migration 221 not applied (no trainer_registry.trainer_id) — run ops/migrate.sh first" >&2
  exit 4
fi

echo "== APPLY: UPSERT into TrainingAcademy.trainer_registry =="
psql "$PGURL" -v ON_ERROR_STOP=1 -v empty_courses="$EMPTY_COURSES" <<SQL
BEGIN;
${CANDIDATE_CTES}
INSERT INTO TrainingAcademy.trainer_registry
       (email, name_full, specialisation, specialist_id, courses_facilitated)
SELECT email, name_full, specialisation, specialist_id, courses_facilitated
  FROM seedable
ON CONFLICT (lower(email)) DO UPDATE SET
  email          = EXCLUDED.email,   -- roster spelling wins on case drift
  name_full      = EXCLUDED.name_full,
  specialisation = coalesce(EXCLUDED.specialisation, TrainingAcademy.trainer_registry.specialisation),
  -- fill the FieldSpecialist link only where it was missing; never null-out or rewrite one
  specialist_id      = coalesce(TrainingAcademy.trainer_registry.specialist_id, EXCLUDED.specialist_id),
  -- never clobber a real facilitation list (e.g. from a CSV run)
  courses_facilitated = CASE
    WHEN TrainingAcademy.trainer_registry.courses_facilitated = '{}'::text[]
    THEN EXCLUDED.courses_facilitated
    ELSE TrainingAcademy.trainer_registry.courses_facilitated END;
COMMIT;
SELECT count(*) AS trainer_registry_rows_after FROM TrainingAcademy.trainer_registry;
SQL
