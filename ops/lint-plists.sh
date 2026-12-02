#!/usr/bin/env bash
# ops/lint-plists.sh — validate all launchd plists in ops/launchd/.
#
# Uses `plutil -lint` (macOS built-in) to check XML/binary plist syntax.
# Returns nonzero if any plist is invalid.
#
# Usage:
#   bash ops/lint-plists.sh
#
# Exit codes:
#   0 — all plists valid (or no plists found)
#   1 — one or more plists failed plutil -lint

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PLIST_DIR="${SCRIPT_DIR}/launchd"

if [[ ! -d "${PLIST_DIR}" ]]; then
    echo "[lint-plists.sh] No ops/launchd/ directory found — nothing to lint."
    exit 0
fi

PASS=0
FAIL=0

for plist in "${PLIST_DIR}"/*.plist; do
    [[ -f "${plist}" ]] || continue
    name="$(basename "${plist}")"
    if plutil -lint "${plist}" > /dev/null 2>&1; then
        echo "  [ok]   ${name}"
        PASS=$((PASS+1))
    else
        echo "  [FAIL] ${name}"
        plutil -lint "${plist}" || true   # show error output
        FAIL=$((FAIL+1))
    fi
done

echo ""
echo "[lint-plists.sh] PASS: ${PASS}  FAIL: ${FAIL}"

if [[ $FAIL -gt 0 ]]; then
    echo "[lint-plists.sh] Plist lint FAILED." >&2
    exit 1
fi

echo "[lint-plists.sh] All plists valid."
exit 0
