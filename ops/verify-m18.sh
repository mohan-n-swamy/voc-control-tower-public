#!/usr/bin/env bash
# ops/verify-m18.sh — post-deploy verification for M18 audit (mig 062).
#
# Runs V1-V7 from docs/plans/audit-spec.md §9 as scalar SQL checks.
# Exits 0 on all-pass, 1 on any fail.
#
# Usage:
#   bash ops/verify-m18.sh
#   DATA_QUALITY_PSQL_CMD="docker exec voc-ct-db psql -U voc_ct_admin -d voc_control_tower" bash ops/verify-m18.sh
#
# Pre-deploy snapshot recommended:
#   pg_dump --schema=audit --data-only --file=backups/pre-m18-2026-05-14.sql.gz

set -uo pipefail

# ─── psql invocation ──────────────────────────────────────────────────────
if [[ -n "${DATA_QUALITY_PSQL_CMD:-}" ]]; then
    PSQL="${DATA_QUALITY_PSQL_CMD}"
elif [[ -n "${DATABASE_URL:-}" ]]; then
    PSQL="psql ${DATABASE_URL}"
elif command -v docker >/dev/null 2>&1 && docker ps --format '{{.Names}}' 2>/dev/null | grep -q '^voc-ct-db$'; then
    PSQL="docker exec voc-ct-db psql -U voc_ct_admin -d voc_control_tower"
else
    echo "[verify-m18] no psql invocation available (set DATA_QUALITY_PSQL_CMD or DATABASE_URL)" >&2
    exit 2
fi

FAILS=0

scalar() {
    # shellcheck disable=SC2086
    ${PSQL} -At -c "$1" 2>&1
}

check_v() {
    local name="$1"
    local sql="$2"
    local expected="$3"
    local actual
    actual="$(scalar "${sql}")"
    if [[ "${actual}" == "${expected}" ]]; then
        printf "[PASS] %-6s %s\n" "${name}" "actual=${actual}"
    else
        printf "[FAIL] %-6s expected=%s actual=%s\n" "${name}" "${expected}" "${actual}" >&2
        FAILS=$((FAILS + 1))
    fi
}

# V1 — voc_audit role exists, owns audit.pii_access
check_v "V1a" \
    "SELECT COUNT(*) FROM pg_roles WHERE rolname='voc_audit'" \
    "1"
check_v "V1b" \
    "SELECT tableowner FROM pg_tables WHERE schemaname='audit' AND tablename='pii_access'" \
    "voc_audit"
check_v "V1c" \
    "SELECT nspowner::regrole::text FROM pg_namespace WHERE nspname='audit'" \
    "voc_audit"

# V2 — audit.log_reveal exists w/ SECURITY DEFINER
check_v "V2" \
    "SELECT COUNT(*) FROM pg_proc WHERE proname='log_reveal' AND pronamespace='audit'::regnamespace AND prosecdef=true" \
    "1"

# V6 — row count floor (table preserved through migration)
ROW_COUNT="$(scalar "SELECT COUNT(*) FROM audit.pii_access")"
if [[ "${ROW_COUNT}" =~ ^[0-9]+$ ]] && [[ "${ROW_COUNT}" -ge 800 ]]; then
    printf "[PASS] %-6s row_count=%s (floor 800)\n" "V6" "${ROW_COUNT}"
else
    printf "[FAIL] %-6s row_count=%s (must be >= 800)\n" "V6" "${ROW_COUNT}" >&2
    FAILS=$((FAILS + 1))
fi

# V7 — no inline INSERT INTO audit.pii_access in caller code (src/)
REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
INLINE_HITS="$(grep -rEn "INSERT INTO audit\\.pii_access" "${REPO_ROOT}/src/" 2>/dev/null | wc -l | tr -d ' ')"
if [[ "${INLINE_HITS}" == "0" ]]; then
    printf "[PASS] %-6s no inline INSERT in src/\n" "V7"
else
    printf "[FAIL] %-6s %s inline INSERT(s) remaining in src/\n" "V7" "${INLINE_HITS}" >&2
    grep -rEn "INSERT INTO audit\\.pii_access" "${REPO_ROOT}/src/" >&2
    FAILS=$((FAILS + 1))
fi

# Single-writer GRANT check — direct write GRANTs to non-voc_audit roles
NON_OWNER_WRITES="$(scalar "SELECT COUNT(*) FROM information_schema.table_privileges WHERE table_schema='audit' AND table_name='pii_access' AND privilege_type IN ('INSERT','UPDATE','DELETE','TRUNCATE') AND grantee NOT IN ('voc_audit','voc_ct_admin','postgres')")"
if [[ "${NON_OWNER_WRITES}" == "0" ]]; then
    printf "[PASS] %-6s no non-owner write grants on audit.pii_access\n" "G1"
else
    printf "[FAIL] %-6s %s non-owner write grants (must be 0)\n" "G1" "${NON_OWNER_WRITES}" >&2
    FAILS=$((FAILS + 1))
fi

echo ""
if [[ "${FAILS}" -gt 0 ]]; then
    echo "[verify-m18] ${FAILS} verification(s) FAILED" >&2
    exit 1
fi
echo "[verify-m18] all verifications PASSED"
exit 0
