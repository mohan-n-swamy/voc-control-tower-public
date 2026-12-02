#!/usr/bin/env bash
# ops/schema-snapshot.sh — canonical schema snapshot for drift detection.
# specs/003-postgres-in-ci SC-007.
#
# Why: this codebase degrades gracefully (Optional fields, meta.degraded_panels),
# so a renamed/dropped column often still returns HTTP 200 — route smokes alone
# give false confidence. This snapshot makes EVERY schema change a reviewable
# diff: a migration that alters schema must update db/schema-snapshot.txt in
# the same PR or CI goes red.
#
# Canonical form (deterministic across runs/machines):
#   schema|table|column|data_type|is_nullable   — one line per column,
#   BASE TABLEs only (views excluded — Phase 1 scope, documented in spec),
#   ORDER BY the whole line. No OIDs, no defaults (default-expression
#   rendering varies across pg minor versions; types+nullable+presence cover
#   the rename/drop/type-change drift classes).
#
# Usage:
#   DATABASE_URL=postgresql://... bash ops/schema-snapshot.sh --check    # diff vs committed; exit 1 on drift
#   DATABASE_URL=postgresql://... bash ops/schema-snapshot.sh --update   # regenerate committed file
#
# Exit codes: 0 ok · 1 drift (--check) or dump failure · 2 usage/env error

set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
SNAPSHOT_FILE="${REPO_ROOT}/db/schema-snapshot.txt"
MODE="${1:---check}"

if [[ -z "${DATABASE_URL:-}" ]]; then
    echo "[schema-snapshot] ERROR: DATABASE_URL is required." >&2
    exit 2
fi

CANONICAL_SQL="
SELECT c.table_schema || '|' || c.table_name || '|' || c.column_name || '|' ||
       c.data_type || '|' || c.is_nullable
FROM information_schema.columns c
JOIN information_schema.tables t
  ON t.table_schema = c.table_schema AND t.table_name = c.table_name
WHERE t.table_type = 'BASE TABLE'
  AND c.table_schema NOT IN ('pg_catalog', 'information_schema')
ORDER BY 1;
"

dump() { psql "${DATABASE_URL}" -t -A -v ON_ERROR_STOP=1 -c "${CANONICAL_SQL}"; }

case "${MODE}" in
    --update)
        dump > "${SNAPSHOT_FILE}"
        echo "[schema-snapshot] wrote $(wc -l < "${SNAPSHOT_FILE}" | tr -d ' ') column rows -> ${SNAPSHOT_FILE}"
        ;;
    --check)
        if [[ ! -f "${SNAPSHOT_FILE}" ]]; then
            echo "[schema-snapshot] ERROR: ${SNAPSHOT_FILE} missing — run --update against a freshly-migrated DB and commit it." >&2
            exit 1
        fi
        CURRENT="$(mktemp /tmp/schema-snapshot.XXXXXX)"
        trap 'rm -f "${CURRENT}"' EXIT
        dump > "${CURRENT}"
        if diff -u "${SNAPSHOT_FILE}" "${CURRENT}"; then
            echo "[schema-snapshot] OK — schema matches committed snapshot ($(wc -l < "${CURRENT}" | tr -d ' ') column rows)."
        else
            echo "" >&2
            echo "[schema-snapshot] DRIFT — live schema differs from db/schema-snapshot.txt (diff above)." >&2
            echo "  If this PR intentionally changes schema, regenerate + commit:" >&2
            echo "    DATABASE_URL=<migrated-db> bash ops/schema-snapshot.sh --update" >&2
            exit 1
        fi
        ;;
    *)
        echo "Usage: schema-snapshot.sh [--check|--update]" >&2
        exit 2
        ;;
esac
