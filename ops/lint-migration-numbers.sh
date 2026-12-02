#!/usr/bin/env bash
# lint-migration-numbers.sh — fail if two migrations share a numeric prefix.
#
# WHY THIS EXISTS (2026-07-26): during a parallel assemble run, two components
# each authored a migration numbered 175 twelve seconds apart. Both checked
# "what is the next free slot?" at the same moment, both got the same answer,
# and both applied to the production database before anyone noticed. No data was
# lost, but the migration ledger then had two distinct rows claiming 175, which
# breaks ordering and makes rollback ambiguous.
#
# "Pick the next free number" is inherently racy the moment more than one author
# is active. This guard does not prevent the race; it makes the result impossible
# to merge, which is the part that matters.
#
# Checks:
#   1. no two migration files share a numeric prefix (excluding .down.sql pairs)
#   2. every .sql has a matching .down.sql (rollback exists)
#   3. numbering has no gaps from the highest contiguous run downward — a gap
#      usually means a migration was renamed or dropped without its ledger row
#
# Exit 0 = clean. Exit 1 = duplicate/missing detected.
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
MIG_DIR="${REPO_ROOT}/db/migrations"
FAIL=0

# Legacy debt, grandfathered deliberately.
#
# 032 and 037 each have two migrations, both applied on production long before
# this guard existed. Renumbering them now would mean rewriting migrations.applied
# rows for changes that shipped and have been stable for months — more risk than
# the ambiguity costs. They are frozen here so the guard fails ONLY on new
# collisions, which is the failure mode that actually bites.
#
# Do not add to this list to silence a new duplicate. Renumber instead.
GRANDFATHERED_DUPES="032 037"

# 70 early migrations predate the rollback convention. Requiring .down.sql for
# all of them would fail every CI run, and a guard that always fails gets
# disabled. NEW migrations must ship a rollback; the floor below is the boundary.
DOWN_REQUIRED_FROM=151

if [[ ! -d "${MIG_DIR}" ]]; then
    echo "    [SKIP] no db/migrations directory at ${MIG_DIR}"
    exit 0
fi

# ── 1. Duplicate numeric prefixes ───────────────────────────────────────────
# Strip .down.sql first so an up/down pair is counted once. Anything left with
# the same NNN prefix is two different migrations claiming one slot.
DUPES="$(
    find "${MIG_DIR}" -maxdepth 1 -name '[0-9][0-9][0-9]_*.sql' -print0 \
      | xargs -0 -n1 basename \
      | sed 's/\.down\.sql$//; s/\.sql$//' \
      | sort -u \
      | sed -n 's/^\([0-9]\{3\}\)_.*/\1/p' \
      | sort \
      | uniq -d
)"

# Drop grandfathered numbers before deciding pass/fail.
NEW_DUPES=""
while read -r num; do
    [[ -z "${num}" ]] && continue
    if [[ " ${GRANDFATHERED_DUPES} " == *" ${num} "* ]]; then
        echo "    [note] ${num} is a known pre-existing duplicate (grandfathered)."
        continue
    fi
    NEW_DUPES+="${num}"$'\n'
done <<< "${DUPES}"
DUPES="$(printf '%s' "${NEW_DUPES}")"

if [[ -n "${DUPES}" ]]; then
    echo "    [FAIL] duplicate migration numbers:" >&2
    while read -r num; do
        [[ -z "${num}" ]] && continue
        echo "      ${num} claimed by:" >&2
        find "${MIG_DIR}" -maxdepth 1 -name "${num}_*.sql" -print0 \
          | xargs -0 -n1 basename \
          | sed 's/^/        /' >&2
    done <<< "${DUPES}"
    echo "" >&2
    echo "      Two migrations cannot share a number: the runner orders by it and" >&2
    echo "      rollback becomes ambiguous. Renumber the one applied LATER." >&2
    echo "      If both are already applied, also correct migrations.applied so" >&2
    echo "      the ledger matches disk, or the runner re-runs the renamed one:" >&2
    echo "        UPDATE migrations.applied SET name='<new>' WHERE name='<old>';" >&2
    FAIL=1
fi

# ── 2. Every up-migration has a down ────────────────────────────────────────
MISSING_DOWN=""
while IFS= read -r up; do
    base="$(basename "${up}" .sql)"
    [[ "${base}" == *.down ]] && continue
    num="${base%%_*}"
    (( 10#${num} < DOWN_REQUIRED_FROM )) && continue
    [[ -f "${MIG_DIR}/${base}.down.sql" ]] || MISSING_DOWN+="        ${base}.sql"$'\n'
done < <(find "${MIG_DIR}" -maxdepth 1 -name '[0-9][0-9][0-9]_*.sql' ! -name '*.down.sql' | sort)

if [[ -n "${MISSING_DOWN}" ]]; then
    echo "    [FAIL] migrations at or above ${DOWN_REQUIRED_FROM} without a .down.sql:" >&2
    printf '%s' "${MISSING_DOWN}" >&2
    echo "      Every migration ships a rollback. A change you cannot revert is" >&2
    echo "      a one-way door on production." >&2
    FAIL=1
fi

# ── 3. Gaps in the numbering ────────────────────────────────────────────────
# Informational, not fatal: historical gaps are common in a long-lived repo, but
# a NEW gap at the top usually means a rename lost its ledger row.
NUMS="$(
    find "${MIG_DIR}" -maxdepth 1 -name '[0-9][0-9][0-9]_*.sql' ! -name '*.down.sql' -print0 \
      | xargs -0 -n1 basename \
      | sed -n 's/^\([0-9]\{3\}\)_.*/\1/p' \
      | sort -n | uniq
)"
HIGHEST="$(echo "${NUMS}" | tail -1)"
if [[ -n "${HIGHEST}" ]]; then
    PREV=""
    GAPS=""
    while read -r n; do
        if [[ -n "${PREV}" ]]; then
            expected=$((10#${PREV} + 1))
            if (( 10#${n} > expected )); then
                GAPS+="${expected}..$((10#${n} - 1)) "
            fi
        fi
        PREV="${n}"
    done <<< "${NUMS}"
    if [[ -n "${GAPS}" ]]; then
        echo "    [note] gaps in migration numbering: ${GAPS}"
        echo "           Usually harmless. If a gap is NEW, check that a renamed"
        echo "           migration also had its migrations.applied row updated."
    fi
    echo "    [ok] highest migration: ${HIGHEST}"
fi

if [[ "${FAIL}" -eq 0 ]]; then
    echo "    [ok] no duplicate migration numbers; every migration has a rollback."
fi

exit "${FAIL}"
