#!/usr/bin/env bash
# ops/migrate.sh — apply db/migrations/*.sql in order, idempotently.
#
# IMPORTANT: Agent-A's 008_roles_and_grants.sql uses shell-style ${VAR} placeholders
# for service-role passwords. psql -f does NOT expand env vars. This script uses
# envsubst to render the SQL into a temp file before piping to psql.
#
# Usage:
#   source .env && bash ops/migrate.sh
#   DATABASE_URL=postgresql://voc_ct_admin:secret@localhost:5434/voc_control_tower bash ops/migrate.sh
#
# Exit codes:
#   0 — all migrations applied (or already skipped)
#   1 — psql connection failure or migration error
#   2 — missing required env var (VOC_PG_ADMIN_PASSWORD or DATABASE_URL)

set -euo pipefail

# Bound lock waits so a busy worker cannot hang a deploy indefinitely. Bound
# individual statements too; operators may raise these positive millisecond
# values for an intentionally long migration.
MIGRATION_LOCK_TIMEOUT_MS="${MIGRATION_LOCK_TIMEOUT_MS:-15000}"
MIGRATION_STATEMENT_TIMEOUT_MS="${MIGRATION_STATEMENT_TIMEOUT_MS:-900000}"
for timeout_name in MIGRATION_LOCK_TIMEOUT_MS MIGRATION_STATEMENT_TIMEOUT_MS; do
    timeout_value="${!timeout_name}"
    if [[ ! "${timeout_value}" =~ ^[1-9][0-9]*$ ]]; then
        echo "[migrate.sh] ERROR: ${timeout_name} must be a positive integer (milliseconds)." >&2
        exit 2
    fi
done
export PGOPTIONS="${PGOPTIONS:+${PGOPTIONS} }-c lock_timeout=${MIGRATION_LOCK_TIMEOUT_MS} -c statement_timeout=${MIGRATION_STATEMENT_TIMEOUT_MS}"

# ─────────────────────────────────────────────────────────────────────────────
# Resolve DATABASE_URL — prefer explicit env var; fall back to components
# ─────────────────────────────────────────────────────────────────────────────
if [[ -z "${DATABASE_URL:-}" ]]; then
    if [[ -z "${VOC_PG_ADMIN_PASSWORD:-}" ]]; then
        echo "[migrate.sh] ERROR: set DATABASE_URL or VOC_PG_ADMIN_PASSWORD before running." >&2
        exit 2
    fi
    PG_HOST="${PG_HOST:-localhost}"
    PG_PORT="${PG_PORT:-5434}"
    PG_DB="${PG_DB:-voc_control_tower}"
    DB_URL="postgresql://voc_ct_admin:${VOC_PG_ADMIN_PASSWORD}@${PG_HOST}:${PG_PORT}/${PG_DB}"
else
    DB_URL="${DATABASE_URL}"
fi

MIGRATIONS_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/../db/migrations" && pwd)"
RENDER_DIR="$(mktemp -d /tmp/voc-ct-migrations-rendered.XXXXXX)"
trap 'rm -rf "$RENDER_DIR"' EXIT

echo "[migrate.sh] DB: ${DB_URL//:*@/:***@}"  # mask password in log
echo "[migrate.sh] Migrations dir: ${MIGRATIONS_DIR}"
echo "[migrate.sh] Timeouts: lock=${MIGRATION_LOCK_TIMEOUT_MS}ms statement=${MIGRATION_STATEMENT_TIMEOUT_MS}ms"
echo ""

# ─────────────────────────────────────────────────────────────────────────────
# Wait for Postgres to be ready (useful when called right after compose up)
# ─────────────────────────────────────────────────────────────────────────────
MAX_WAIT=30
COUNT=0
until psql "${DB_URL}" -c '\q' 2>/dev/null; do
    COUNT=$((COUNT + 1))
    if [[ $COUNT -ge $MAX_WAIT ]]; then
        echo "[migrate.sh] ERROR: Postgres not ready after ${MAX_WAIT}s." >&2
        exit 1
    fi
    echo "[migrate.sh] Waiting for Postgres... (${COUNT}/${MAX_WAIT})"
    sleep 1
done
echo "[migrate.sh] Postgres ready."
echo ""

# ─────────────────────────────────────────────────────────────────────────────
# Pre-flight: required env vars must be SET and NON-EMPTY.
# Without this guard, envsubst silently rewrites ${VAR} to '' and the
# resulting CREATE ROLE ... PASSWORD '' produces an unusable role. This is
# the root cause of the 2026-05-14 incident (voc_telephony + voc_audit roles
# shipped with empty passwords; APIs couldn't authenticate).
# ─────────────────────────────────────────────────────────────────────────────
REQUIRED_PG_PWD_VARS=(
    VOC_PG_ADMIN_PASSWORD
    VOC_PG_ORCHESTRATOR_PASSWORD
    VOC_PG_FRESHDESK_WEBHOOK_PASSWORD
    VOC_PG_EMAIL_DISPATCH_PASSWORD
    VOC_PG_CASE_SUMMARY_PASSWORD
    VOC_PG_SPECIALIST_SYNC_PASSWORD
    VOC_PG_CDR_IMPORT_PASSWORD
    VOC_PG_STT_WORKER_PASSWORD
    VOC_PG_LLM_EXTRACT_PASSWORD
    VOC_PG_PATTERN_DETECT_PASSWORD
    VOC_PG_SHEET_SYNC_PASSWORD
    VOC_PG_COC_CATALOG_PASSWORD
    VOC_PG_HUB_ORG_PASSWORD
    VOC_PG_REQUEST_JOURNEY_PASSWORD
    VOC_PG_PENALTY_PASSWORD
    VOC_PG_ROSTER_PASSWORD
    VOC_PG_NPS_PASSWORD
    VOC_PG_CUSTOMER_360_PASSWORD
    VOC_PG_TELEPHONY_PASSWORD
    VOC_PG_AUDIT_PASSWORD
    VOC_PG_TRAINING_PASSWORD
    VOC_PG_SPECIALIST_360_PASSWORD
    # voc_academy (mig 148) is a NOLOGIN privilege group — no password var needed.
    # Do NOT add VOC_PG_ACADEMY_PASSWORD here; it is unrequired and would break pre-flight.
    VOC_PG_FRESHDESK_RECENT_PASSWORD   # M12 W3 (mig 067) — added 2026-05-14
    VOC_PG_SOCIAL_INGEST_PASSWORD      # M14 (mig 070) — added 2026-05-14
    VOC_PG_ADHOC_PASSWORD              # M15 (mig 071) — added 2026-05-14
    VOC_PG_AGGREGATOR_PASSWORD         # M16 (mig 076) — added 2026-05-14
    VOC_PG_FRESHDESK_VOC_PASSWORD      # M6  (mig 083) — added 2026-05-15
    VOC_PG_RBAC_PASSWORD               # M24 (mig 084) — added 2026-05-15
    VOC_PG_INCIDENT_INTEL_PASSWORD     # M23 (mig 085) — added 2026-05-15
    VOC_PG_METRICS_WRITER_PASSWORD     # M28 (mig 086) — added 2026-05-15
    VOC_PG_ROUTING_PASSWORD            # M20 (mig 088) — added 2026-05-15
    VOC_PG_PEOPLE_PASSWORD             # 210 phone-book people_api (mig 195) — added 2026-08-05
)
MISSING_VARS=()
for v in "${REQUIRED_PG_PWD_VARS[@]}"; do
    if [[ -z "${!v:-}" ]]; then
        MISSING_VARS+=("$v")
    fi
done
if [[ ${#MISSING_VARS[@]} -gt 0 ]]; then
    echo "[migrate.sh] ERROR: required env vars are unset or empty:" >&2
    for v in "${MISSING_VARS[@]}"; do echo "  - $v" >&2; done
    echo "" >&2
    echo "Aborting. Set these in .env (see .env.example) and re-run." >&2
    echo "Without this guard, envsubst would rewrite \${VAR} to '' silently," >&2
    echo "producing roles with empty passwords (the 2026-05-14 incident pattern)." >&2
    exit 2
fi

# ─────────────────────────────────────────────────────────────────────────────
# Apply migrations in lexicographic order
# ─────────────────────────────────────────────────────────────────────────────
APPLIED=0
SKIPPED=0
FAILED=0

# Constrain envsubst to ONLY substitute these vars. Anything else with $foo
# syntax (e.g. plpgsql $$ ... $$ blocks, or comments) stays literal.
ENVSUBST_VARS="$(printf '${%s} ' "${REQUIRED_PG_PWD_VARS[@]}")"

for f in "${MIGRATIONS_DIR}"/*.sql; do
    [[ -f "$f" ]] || continue
    # Skip down-migrations — they MUST NOT be applied as forward migrations.
    # Without this, `*.sql` glob matches `*.down.sql` and rolls back live data.
    # G-guard: this guard rail is itself the bug fix from the 2026-05-14 incident.
    case "$f" in *.down.sql) continue ;; esac
    name="$(basename "$f" .sql)"
    rendered="${RENDER_DIR}/$(basename "$f")"

    # envsubst with explicit allowlist; pre-flight already ensured every var
    # in the list is set+non-empty. Unlisted ${...} stays literal.
    envsubst "${ENVSUBST_VARS}" < "$f" > "$rendered"

    # Check migrations.applied ledger (idempotency gate)
    already_applied="$(psql "${DB_URL}" -t -A \
        -c "SELECT 1 FROM migrations.applied WHERE name='${name}'" 2>/dev/null || true)"

    if [[ "$already_applied" == "1" ]]; then
        echo "  [skip]  ${name}"
        SKIPPED=$((SKIPPED + 1))
    else
        echo "  [apply] ${name}"
        if psql "${DB_URL}" -v ON_ERROR_STOP=1 -f "${rendered}"; then
            APPLIED=$((APPLIED + 1))
        else
            echo "[migrate.sh] ERROR: migration '${name}' failed." >&2
            FAILED=$((FAILED + 1))
            exit 1
        fi
    fi
done

echo ""
echo "[migrate.sh] Done — applied: ${APPLIED}, skipped: ${SKIPPED}, failed: ${FAILED}"

if [[ $FAILED -gt 0 ]]; then
    exit 1
fi
exit 0
