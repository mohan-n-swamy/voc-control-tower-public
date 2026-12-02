#!/usr/bin/env bash
# ops/lint-pg-conn-substrate.sh
#
# G-guard for the src/lib/sync_db.py + src/lib/fastapi_db.py substrate moves
# (Round 2 + Round 3, 2026-05-16).
#
# Fails the build if a worker/script/tool defines a bespoke `_get_pg_conn`/
# `get_pg_conn` helper outside src/lib/sync_db.py, OR if a FastAPI service
# defines a bespoke `pg_conn()` / `pg_conn_write()` / `_rbac_pg_conn()`
# context-manager outside src/lib/fastapi_db.py.
#
# Substrate principle: every sync DB-conn factory in voc-control-tower goes
# through either:
#   - src.lib.sync_db.get_sync_conn(role=...)  for workers + scripts + tools
#   - src.lib.fastapi_db.fastapi_sync_conn_ctx(role=...)  for FastAPI services
#
# Acceptable shape (worker — one-line thunk):
#   def _get_pg_conn():
#       from src.lib.sync_db import get_sync_conn
#       return get_sync_conn("voc_<role>", autocommit=...)
#
# Acceptable shape (FastAPI service — one-line thunk):
#   @contextmanager
#   def pg_conn():
#       with fastapi_sync_conn_ctx("voc_<role>") as conn:
#           yield conn
#
# Why this lint exists: per memory/feedback_shared_lib_substrate.md, the
# previous state was 38 bespoke worker helpers + 14 bespoke service deps.
# Each diverged silently — port, role, autocommit default, driver-suffix
# stripping. Refactoring required touching all 52. These G-guards keep the
# two substrate modules consolidated.
#
# CI integration: invoked from .github/workflows/ci.yml as a separate job
# `pg-conn-substrate-lint`. Pre-commit usage:
#   bash ops/lint-pg-conn-substrate.sh
#
# Escape hatch: any module can opt out by adding the marker comment
#   # pg-conn-substrate-lint: ignore
# on the line BEFORE the helper definition. The comment must include a
# one-line reason ("# pg-conn-substrate-lint: ignore — bespoke <reason>").
# The lint treats any line with the marker as exempt.

set -euo pipefail

repo_root="$(cd "$(dirname "$0")/.." && pwd)"
cd "$repo_root"

# Patterns: any helper def whose body opens a raw psycopg.connect() instead of
# delegating to src.lib.sync_db.
HELPER_PATTERNS=(
    'def _get_pg_conn\>'
    'def get_pg_conn\>'
    'def _get_db_conn\>'
    'def get_db_conn\>'
    'def _connect\>'
    'def _get_conn\>'
    'def get_conn\>'
)

# Files in scope: workers, scripts, tools. NOT services/ (FastAPI deps use
# their own per-service pattern; that's Phase 2 of the substrate move).
SCOPE_DIRS=(src/workers scripts tools)

violations=0
violating_files=()

for pattern in "${HELPER_PATTERNS[@]}"; do
    while IFS= read -r match; do
        [[ -z "$match" ]] && continue
        file="${match%%:*}"
        line_no="${match#*:}"
        line_no="${line_no%%:*}"
        # Skip src/lib/sync_db.py itself
        [[ "$file" == "src/lib/sync_db.py" ]] && continue
        # Skip the lib's own tests
        [[ "$file" == tests/* ]] && continue
        # Look at the helper body — first 10 lines after the def. If they
        # contain "from src.lib.sync_db import get_sync_conn", that's a
        # one-line thunk: accepted. If they contain "psycopg.connect("
        # (raw), that's a bespoke helper: violation.
        body=$(awk -v start="$line_no" 'NR>=start && NR<=start+12' "$file")
        if echo "$body" | grep -qE 'from src\.lib\.sync_db import get_sync_conn'; then
            continue  # one-line thunk, accepted
        fi
        # Check for the explicit escape-hatch marker on the line BEFORE the def
        prev_line=$(awk -v n="$((line_no - 1))" 'NR==n' "$file")
        if echo "$prev_line" | grep -qE '# pg-conn-substrate-lint: ignore'; then
            continue  # exempt
        fi
        if echo "$body" | grep -qE 'psycopg(2)?\.connect\('; then
            violations=$((violations + 1))
            violating_files+=("$file:$line_no")
        fi
    done < <(grep -rnE "$pattern" "${SCOPE_DIRS[@]}" 2>/dev/null | grep -v __pycache__ || true)
done

# Phase 2 (Round 3, 2026-05-16) — FastAPI service deps.py / ctx.py scan.
#
# Service-side patterns: pg_conn / pg_conn_write / _rbac_pg_conn as @contextmanager.
# Allowed when the body delegates to src.lib.fastapi_db.fastapi_sync_conn_ctx.
SERVICE_HELPER_PATTERNS=(
    'def pg_conn\>'
    'def pg_conn_write\>'
    'def _rbac_pg_conn\>'
)
SERVICE_SCOPE_DIRS=(src/services)

for pattern in "${SERVICE_HELPER_PATTERNS[@]}"; do
    while IFS= read -r match; do
        [[ -z "$match" ]] && continue
        file="${match%%:*}"
        line_no="${match#*:}"
        line_no="${line_no%%:*}"
        # Body window — first 15 lines after def
        body=$(awk -v start="$line_no" 'NR>=start && NR<=start+15' "$file")
        # Acceptable: delegates to the FastAPI substrate
        if echo "$body" | grep -qE 'fastapi_sync_conn_ctx\|from src\.lib\.fastapi_db'; then
            continue
        fi
        # Acceptable: marked with the escape-hatch comment on the line before
        prev_line=$(awk -v n="$((line_no - 1))" 'NR==n' "$file")
        if echo "$prev_line" | grep -qE '# pg-conn-substrate-lint: ignore'; then
            continue
        fi
        # Also tolerate marker 2 lines back (some files put the docstring opener
        # on the line BEFORE the def)
        prev_line2=$(awk -v n="$((line_no - 2))" 'NR==n' "$file")
        if echo "$prev_line2" | grep -qE '# pg-conn-substrate-lint: ignore'; then
            continue
        fi
        # Violation: body opens raw psycopg connection without going through substrate
        if echo "$body" | grep -qE 'psycopg(2)?\.connect\('; then
            violations=$((violations + 1))
            violating_files+=("$file:$line_no  (service deps — bespoke psycopg.connect)")
        fi
    done < <(grep -rnE "$pattern" "${SERVICE_SCOPE_DIRS[@]}" 2>/dev/null | grep -v __pycache__ || true)
done

if [[ $violations -gt 0 ]]; then
    echo "FAIL: pg-conn-substrate-lint found $violations violation(s)" >&2
    echo "" >&2
    echo "Bespoke DB-connection helpers must delegate to the substrate:" >&2
    echo "  - Workers / scripts / tools → src.lib.sync_db.get_sync_conn(role=...)" >&2
    echo "  - FastAPI services         → src.lib.fastapi_db.fastapi_sync_conn_ctx(role=...)" >&2
    echo "" >&2
    echo "See: src/lib/sync_db.py · src/lib/fastapi_db.py · memory/feedback_shared_lib_substrate.md" >&2
    echo "" >&2
    echo "Violating helpers:" >&2
    for v in "${violating_files[@]}"; do
        echo "  - $v" >&2
    done
    echo "" >&2
    echo "Fix template (worker / script / tool — replace the helper body):" >&2
    echo "  def _get_pg_conn():" >&2
    echo "      from src.lib.sync_db import get_sync_conn" >&2
    echo "      return get_sync_conn(\"voc_<role>\", autocommit=False)" >&2
    echo "" >&2
    echo "Fix template (FastAPI service deps.py — keep the @contextmanager shape):" >&2
    echo "  from src.lib.fastapi_db import fastapi_sync_conn_ctx" >&2
    echo "  @contextmanager" >&2
    echo "  def pg_conn():" >&2
    echo "      with fastapi_sync_conn_ctx(\"voc_<role>\") as conn:" >&2
    echo "          yield conn" >&2
    echo "" >&2
    echo "Escape hatch (only when truly bespoke is required):" >&2
    echo "  # pg-conn-substrate-lint: ignore — bespoke reason here" >&2
    echo "  def _get_pg_conn():" >&2
    echo "      ..." >&2
    exit 1
fi

echo "OK: pg-conn-substrate-lint — no bespoke DB-connection helpers outside the substrate"
echo "      (src/lib/sync_db.py for workers/scripts/tools, src/lib/fastapi_db.py for FastAPI services)"
exit 0
