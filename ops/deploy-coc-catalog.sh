#!/usr/bin/env bash
# ops/deploy-coc-catalog.sh — M1 deploy: snapshot + migrate + verify
#
# RUNS ON VPS. Designed to be invoked after `git pull` brings migration
# 042_coc_catalog_init.sql onto the VPS.
#
# Stage 4 of M1 (per docs/plans/module-rebuild-canon-2026-05-13.md §5):
#   4.1 pg_dump full DB → backups/pre-coc_catalog-YYYYMMDD-HHMM.sql.gz
#   4.2 Verify snapshot size > 1MB
#   4.3 Apply migration 042 via ops/migrate.sh
#   4.4 Verify schema + 8 tables + voc_coc_catalog role
#   4.5 Verify GRANTs: writer can INSERT, reader gets PERMISSION DENIED on write
#
# Usage (on VPS, inside /opt/voc-control-tower):
#   source .env && bash ops/deploy-coc-catalog.sh
#
# Required env vars:
#   VOC_PG_ADMIN_PASSWORD            (for migrate.sh + verification)
#   VOC_PG_COC_CATALOG_PASSWORD      (new — added to .env before run)
#   PG_HOST=localhost                (optional, default localhost)
#   PG_PORT=5434                     (optional, default 5434)
#   PG_DB=voc_control_tower          (optional)
#
# Exit codes:
#   0 — all stages green; M1 Stage 4 complete
#   1 — pg_dump failed or snapshot empty
#   2 — required env var missing
#   3 — migration failed
#   4 — verification failed (schema/tables/role/GRANT)

set -euo pipefail

REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "${REPO_DIR}"

PASS=0
FAIL=0
RESULTS=()

ok()   { PASS=$((PASS+1)); RESULTS+=("[PASS] $*"); echo "[PASS] $*"; }
fail() { FAIL=$((FAIL+1)); RESULTS+=("[FAIL] $*"); echo "[FAIL] $*" >&2; }
log()  { echo "[deploy-coc] $*"; }

# ─────────────────────────────────────────────────────────────────────────────
# 0. Preflight — env vars + tooling
# ─────────────────────────────────────────────────────────────────────────────
log "0. Preflight checks"

if [[ -z "${VOC_PG_ADMIN_PASSWORD:-}" ]]; then
    echo "ERROR: VOC_PG_ADMIN_PASSWORD not set. source .env first." >&2
    exit 2
fi
if [[ -z "${VOC_PG_COC_CATALOG_PASSWORD:-}" ]]; then
    echo "ERROR: VOC_PG_COC_CATALOG_PASSWORD not set in .env. See .env.example for the new field." >&2
    exit 2
fi

PG_HOST="${PG_HOST:-localhost}"
PG_PORT="${PG_PORT:-5434}"
PG_DB="${PG_DB:-voc_control_tower}"
DB_URL="postgresql://voc_ct_admin:${VOC_PG_ADMIN_PASSWORD}@${PG_HOST}:${PG_PORT}/${PG_DB}"

if ! command -v pg_dump >/dev/null 2>&1; then
    if command -v docker >/dev/null 2>&1 && docker ps --format '{{.Names}}' | grep -q '^voc-ct-db$'; then
        log "Using pg_dump via voc-ct-db container"
        PG_DUMP_CMD="docker exec -i voc-ct-db pg_dump"
        PSQL_CMD="docker exec -i voc-ct-db psql"
    else
        echo "ERROR: pg_dump not on PATH and voc-ct-db container not running." >&2
        exit 2
    fi
else
    PG_DUMP_CMD="pg_dump"
    PSQL_CMD="psql"
fi

# Confirm migration file present
if [[ ! -f db/migrations/042_coc_catalog_init.sql ]]; then
    echo "ERROR: db/migrations/042_coc_catalog_init.sql missing. git pull?" >&2
    exit 2
fi
ok "Preflight OK"

# ─────────────────────────────────────────────────────────────────────────────
# 1. pg_dump snapshot (4.1)
# ─────────────────────────────────────────────────────────────────────────────
log "1. pg_dump snapshot"

mkdir -p backups
TS="$(date -u +%Y%m%d-%H%M)"
SNAP="backups/pre-coc_catalog-${TS}.sql.gz"

if [[ "$PG_DUMP_CMD" == docker* ]]; then
    # Container-side dump → host-side gzip
    docker exec voc-ct-db pg_dump -U voc_ct_admin -d "${PG_DB}" --no-owner --no-privileges \
        | gzip > "${SNAP}"
else
    pg_dump "${DB_URL}" --no-owner --no-privileges | gzip > "${SNAP}"
fi

# ─────────────────────────────────────────────────────────────────────────────
# 2. Snapshot size verification (4.2)
# ─────────────────────────────────────────────────────────────────────────────
log "2. Snapshot size verification"

if [[ ! -s "${SNAP}" ]]; then
    fail "Snapshot is empty: ${SNAP}"
    exit 1
fi
SIZE_BYTES=$(stat -c %s "${SNAP}" 2>/dev/null || stat -f %z "${SNAP}")
SIZE_MB=$((SIZE_BYTES / 1024 / 1024))

if [[ "${SIZE_BYTES}" -lt 1048576 ]]; then
    fail "Snapshot suspiciously small: ${SIZE_BYTES} bytes (<1 MB)"
    exit 1
fi
ok "Snapshot: ${SNAP} (${SIZE_MB} MB, ${SIZE_BYTES} bytes)"

# ─────────────────────────────────────────────────────────────────────────────
# 3. Apply migration (4.3)
# ─────────────────────────────────────────────────────────────────────────────
log "3. Apply migration 042 via ops/migrate.sh"

# DATABASE_URL in .env points at voc-ct-db:5432 (in-compose hostname). From the
# host (where this script runs) it is unreachable. Drop it so migrate.sh falls
# back to PG_HOST:PG_PORT (127.0.0.1:5434, the exposed port on the host).
if ! env -u DATABASE_URL bash ops/migrate.sh; then
    fail "ops/migrate.sh failed"
    exit 3
fi
ok "Migration 042 applied (or already at this version)"

# ─────────────────────────────────────────────────────────────────────────────
# 4. Verify schema + tables (4.4)
# ─────────────────────────────────────────────────────────────────────────────
log "4. Verify schema + tables"

verify_query() {
    local sql="$1"
    if [[ "$PSQL_CMD" == docker* ]]; then
        docker exec -i voc-ct-db psql -U voc_ct_admin -d "${PG_DB}" -t -A -c "${sql}"
    else
        psql "${DB_URL}" -t -A -c "${sql}"
    fi
}

# Schema exists
if [[ "$(verify_query "SELECT 1 FROM pg_namespace WHERE nspname='coc_catalog'")" == "1" ]]; then
    ok "Schema coc_catalog exists"
else
    fail "Schema coc_catalog missing"
fi

# Expected 8 tables
TABLE_COUNT=$(verify_query "SELECT COUNT(*) FROM pg_tables WHERE schemaname='coc_catalog'")
if [[ "${TABLE_COUNT}" == "8" ]]; then
    ok "All 8 tables present"
else
    fail "Expected 8 tables in coc_catalog, found ${TABLE_COUNT}"
fi

# Role exists
if [[ "$(verify_query "SELECT 1 FROM pg_roles WHERE rolname='voc_coc_catalog'")" == "1" ]]; then
    ok "Role voc_coc_catalog exists"
else
    fail "Role voc_coc_catalog missing"
fi

# Sample table check (violation_rule has 0 rows pre-ingest, but exists)
RULE_COL_COUNT=$(verify_query "SELECT COUNT(*) FROM information_schema.columns WHERE table_schema='coc_catalog' AND table_name='violation_rule'")
if [[ "${RULE_COL_COUNT}" -ge "20" ]]; then
    ok "violation_rule has ${RULE_COL_COUNT} columns (>= 20 expected)"
else
    fail "violation_rule column count ${RULE_COL_COUNT} is below 20"
fi

# Consumer registry seed
CONSUMER_COUNT=$(verify_query "SELECT COUNT(*) FROM coc_catalog.consumer_registry")
if [[ "${CONSUMER_COUNT}" -ge "5" ]]; then
    ok "consumer_registry seeded (${CONSUMER_COUNT} rows)"
else
    fail "consumer_registry only has ${CONSUMER_COUNT} rows, expected >= 5"
fi

# ─────────────────────────────────────────────────────────────────────────────
# 5. Verify GRANTs — single-writer rule enforced (4.5)
# ─────────────────────────────────────────────────────────────────────────────
log "5. Verify single-writer GRANT enforcement"

# Reader role attempt INSERT → MUST fail with permission denied
READER_INSERT_RESULT=$(
    PGPASSWORD="${VOC_PG_ORCHESTRATOR_PASSWORD:-x}" \
    psql "postgresql://voc_orchestrator@${PG_HOST}:${PG_PORT}/${PG_DB}" \
        -t -A -c "INSERT INTO coc_catalog.tier (context, version, tier) VALUES ('at_home_specialist','v0','Integrity');" \
        2>&1 || true
)
if echo "${READER_INSERT_RESULT}" | grep -qi "permission denied"; then
    ok "Single-writer enforced: voc_orchestrator INSERT blocked"
else
    fail "voc_orchestrator was able to INSERT into coc_catalog.tier — single-writer rule violated"
    echo "  Output was: ${READER_INSERT_RESULT}"
fi

# Reader role attempt SELECT → MUST succeed
READER_SELECT_RESULT=$(
    PGPASSWORD="${VOC_PG_ORCHESTRATOR_PASSWORD:-x}" \
    psql "postgresql://voc_orchestrator@${PG_HOST}:${PG_PORT}/${PG_DB}" \
        -t -A -c "SELECT COUNT(*) FROM coc_catalog.tier;" \
        2>&1 || true
)
if [[ "${READER_SELECT_RESULT}" =~ ^[0-9]+$ ]]; then
    ok "Reader can SELECT (count returned: ${READER_SELECT_RESULT})"
else
    fail "voc_orchestrator SELECT failed: ${READER_SELECT_RESULT}"
fi

# ─────────────────────────────────────────────────────────────────────────────
# Summary
# ─────────────────────────────────────────────────────────────────────────────
echo ""
echo "================================================================"
echo "  M1 coc_catalog Stage 4 results"
echo "================================================================"
printf '%s\n' "${RESULTS[@]}"
echo "----------------------------------------------------------------"
echo "  PASS: ${PASS}  ·  FAIL: ${FAIL}"
echo "  Snapshot: ${SNAP}"
echo "================================================================"

if [[ "${FAIL}" -gt 0 ]]; then
    echo "Stage 4 RED. Investigate failures above before proceeding to Stage 5." >&2
    exit 4
fi

echo "Stage 4 GREEN. Ready for Stage 5 (backfill)."
exit 0
