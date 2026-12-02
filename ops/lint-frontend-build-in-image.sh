#!/usr/bin/env bash
# G-guard: the auth-gate dashboard bundle must be BUILT IN-IMAGE and OVERLAID
# after the shared runtime — never re-introduced as a host-tree COPY.
#
# Prevents the 2026-07-21 prod outage class (app.example.org/dashboard/v2 → 404,
# TrainingAcademy reload-loop): the built v2/ dir is gitignored (PR #123) + vite
# emptyOutDir. If the Dockerfile only COPY'd it from the host tree, an image built
# when the host tree lacked index.html shipped a 404 shell (auth_gate/main.py
# gates the /dashboard/v2/ route on index.html existing). The fix (2026-07-22)
# builds the bundle in Dockerfile.auth-gate and overlays it. This lint asserts the
# structure that makes the failure impossible, catching a future edit that reverts it.
#
# Invariants:
#   1. Dockerfile.auth-gate exists and has a `RUN npm run build` frontend stage.
#   2. It COPY --from=frontend the v2/ dir into the runtime.
#   3. The COPY --from=frontend comes AFTER `FROM base` (overlay wins over base) —
#      the "must come after" comment is a reminder; this is the mechanism.
#   4. The SHARED Dockerfile does NOT contain a frontend/node build stage
#      (adversary H2: keeps the node build off all 11 services + 7 workers).
set -euo pipefail
cd "$(dirname "$0")/.."

FAIL=0
AG="Dockerfile.auth-gate"
SHARED="Dockerfile"

if [[ ! -f "$AG" ]]; then
    echo "FRONTEND-BUILD-LINT FAIL — $AG missing (auth-gate must build the bundle in-image)."
    exit 1
fi

# 1. frontend build stage present
grep -qE '^RUN npm run build' "$AG" || {
    echo "FRONTEND-BUILD-LINT FAIL — $AG has no 'RUN npm run build' frontend stage."
    FAIL=1
}

# 2 + 3. COPY --from=frontend of v2/ present AND after FROM base.
# Match only real instructions (line starts with COPY, ignore comment lines), and
# treat the COPY as multi-line (target dashboard/v2 may be on a continuation line).
COPY_LINE=$(grep -nE '^COPY --from=frontend' "$AG" | head -1 | cut -d: -f1 || true)
BASE_LINE=$(grep -nE '^FROM base' "$AG" | head -1 | cut -d: -f1 || true)
if [[ -z "$COPY_LINE" ]]; then
    echo "FRONTEND-BUILD-LINT FAIL — $AG has no 'COPY --from=frontend' overlay instruction."
    FAIL=1
elif [[ -z "$BASE_LINE" ]]; then
    echo "FRONTEND-BUILD-LINT FAIL — $AG has no 'FROM base' runtime stage (expected shared runtime as base)."
    FAIL=1
elif (( COPY_LINE < BASE_LINE )); then
    echo "FRONTEND-BUILD-LINT FAIL — COPY --from=frontend (line $COPY_LINE) precedes FROM base (line $BASE_LINE);"
    echo "  the overlay must come AFTER the base or the stale-shell 404 class returns."
    FAIL=1
fi
# The overlay must land on the runtime path /app/.../dashboard/v2 (COPY dest line;
# comment lines don't start with /app, so this ignores them).
grep -qE '^\s*/app/src/services/auth_gate/static/dashboard/v2/?' "$AG" || {
    echo "FRONTEND-BUILD-LINT FAIL — $AG COPY --from=frontend does not overlay onto /app/.../dashboard/v2."
    FAIL=1
}

# 4. shared Dockerfile must NOT carry a node/frontend build stage
if grep -qE '^FROM node.*AS frontend|^RUN npm run build' "$SHARED"; then
    echo "FRONTEND-BUILD-LINT FAIL — shared $SHARED contains a frontend/node build stage."
    echo "  This drags the node build onto all 11 services + 7 workers (adversary H2)."
    echo "  Keep the frontend stage in $AG only."
    FAIL=1
fi

if (( FAIL )); then
    exit 1
fi
echo "FRONTEND-BUILD-LINT OK — auth-gate bundle built in-image + overlaid; shared Dockerfile clean."
