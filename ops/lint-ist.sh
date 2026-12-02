#!/usr/bin/env bash
# G-guard: user-visible frontend timestamps must use frontend/src/lib/time.ts.
set -euo pipefail
cd "$(dirname "$0")/.."
hits=$(grep -rn --include='*.tsx' --include='*.ts' \
  -e 'toLocaleDateString(' -e 'toLocaleTimeString(' \
  -e 'toISOString()' -e 'toUTCString(' \
  frontend/src/screens frontend/src/components 2>/dev/null \
  | grep -v 'lib/time' \
  | grep -v 'ist-lint-exempt: non-display' || true)
if [ -n "$hits" ]; then
  echo "IST-LINT FAIL — raw time rendering (use fmtIST from lib/time.ts):"
  echo "$hits"
  exit 1
fi
echo "IST-LINT OK"
