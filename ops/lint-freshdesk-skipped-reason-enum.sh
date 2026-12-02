#!/usr/bin/env bash
# G-guard for mig-169 bug class: every skipped_reason value the freshdesk worker
# WRITES must exist in the fetch_log CHECK enum (migrations). If a dev adds a new
# skipped_reason string in code without adding it to the enum migration, the INSERT
# silently CHECK-violates + rolls back → lost audit rows + tail-starvation.
#
# Fail (exit 1) if any code-written skipped_reason is NOT covered by the enum SQL.
set -uo pipefail   # NOT -e: grep-no-match returns 1 and is expected in several spots below

REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
WORKER="$REPO/src/workers/freshdesk_recent_sync.py"
# Enum values live in 067 (init) + any later migration that ALTERs the constraint (169+).
# Forward migrations only (.sql, not .down.sql) — down-migrations intentionally omit new values.
mapfile -t ENUM_SQL_FILES < <(grep -rl "fetch_log_skipped_reason_check\|skipped_reason        TEXT CHECK\|skipped_reason IN" "$REPO/db/migrations/"*.sql 2>/dev/null | grep -v '\.down\.sql' || true)

[ -f "$WORKER" ] || { echo "[lint-fd-skipped-reason] worker not found: $WORKER"; exit 0; }

# 1. Extract every skipped_reason string literal the worker assigns (kwarg or SQL-arg position).
#    Matches: skipped_reason="X", skipped_reason='X', and FreshdeskRecentResult(... skipped_reason="X" ...)
CODE_REASONS=$(grep -oE "skipped_reason=[\"'][a-z0-9_]+[\"']" "$WORKER" \
    | grep -oE "[\"'][a-z0-9_]+[\"']$" | tr -d "\"'" | sort -u)

# 2. Extract every value present in ANY forward enum SQL (067 + 169 + future).
if [ "${#ENUM_SQL_FILES[@]}" -eq 0 ]; then
    echo "[lint-fd-skipped-reason] FAIL — no forward enum migration found (expected 067 + 169)."; exit 1
fi
ENUM_REASONS=$(grep -hoE "'[a-z0-9_]+'" "${ENUM_SQL_FILES[@]}" 2>/dev/null | tr -d "'" | sort -u)

# 3. Any code reason not in the enum = the mig-169 bug.
MISSING=""
for r in $CODE_REASONS; do
    if ! echo "$ENUM_REASONS" | grep -qx "$r"; then
        MISSING="$MISSING $r"
    fi
done

if [ -n "${MISSING# }" ]; then
    echo "[lint-fd-skipped-reason] FAIL — worker writes skipped_reason value(s) NOT in the fetch_log CHECK enum:"
    for r in $MISSING; do echo "    - '$r'  (add to a new db/migrations/1NN ALTER of fetch_log_skipped_reason_check)"; done
    echo "  This is the mig-169 bug class: the INSERT will CHECK-violate + roll back → lost audit row + tail-starvation."
    exit 1
fi

echo "[lint-fd-skipped-reason] PASS — all worker skipped_reason values covered by the enum."
