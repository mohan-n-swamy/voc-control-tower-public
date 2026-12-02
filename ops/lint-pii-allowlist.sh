#!/usr/bin/env bash
# ops/lint-pii-allowlist.sh — Iter-5 (b) field-name grep tripwire.
#
# G-guard for the PII substrate fix (council 2026-05-14).
# Pairs with `tests/lint/test_pii_value_shapes.py` (Iter-5 (a)).
#
# Background
# ----------
# The P3 / P4 wave fixes (2026-05-13/14) closed 12 PII leaks where Pydantic
# models or asyncpg `dict(row)` returns shipped raw mobile / dob / e-mail /
# address fields to default API responses. The patches were field-by-field
# strip — honor-system. This guard makes the next regression noisy at CI
# time before review.
#
# Scope
# -----
# PII = CUSTOMER info only (per Mohan 2026-05-14, see
# memory/feedback_hmo_email_not_pii.md). Employee info (FieldSpecialist mobile, dob,
# address; hub-manager hmo_email) is NOT classified as PII for this project
# and is NOT blocked here.
#
# Scans `src/services/**/*.py` (FastAPI route + model code only).
# Pattern: line starts with optional whitespace, then a raw-CUSTOMER-PII
# column name, then `:` — i.e. a Pydantic-style type annotation.
#
#   class QueueRow(BaseModel):
#       customer_phone: str           ← caught
#       customer_phone_last4: str     ← allowed
#       patient_mobile_e164: str      ← caught
#       patient_mobile_last4: str     ← allowed
#
# Allowed field names (paired with masking semantics):
#   customer_phone_last4, patient_mobile_last4, patient_age_bucket,
#   pincode (3-digit prefix only)
#
# Blocked field names (raw customer PII — must go through reveal-pii route):
#   customer_phone, patient_mobile_e164, patient_mobile, address_line
#   (when on customer_360.*; FieldSpecialist address_line is NOT customer PII —
#   exempt those files via `# pii-lint: ignore`)
#
# Escape hatch
# ------------
# Add `# pii-lint: ignore` anywhere in a file to skip it entirely.
# Use for the audit-gated reveal-pii route files where raw column names
# legitimately appear in SQL.
#
# Limitations (acknowledged in council pre-mortem)
# -----------------------------------------------
# 1. Catches ONLY the named fields — a renamed field (`mobile_e164`,
#    `subscriber_phone`) bypasses. Layer (a) value-shape test catches
#    the rename via regex on response JSON.
# 2. Does NOT detect dynamic `return dict(row)` returns where the SQL
#    selects raw columns. Layer (a) test catches that path too.
# 3. Local variable annotations inside function bodies will be caught
#    as false-positives. Use the escape hatch for those files OR refactor
#    to remove the annotation.
#
# Usage
# -----
#   bash ops/lint-pii-allowlist.sh             # scan whole src/services tree
#   bash ops/lint-pii-allowlist.sh file.py     # scan specific files
#   git diff --name-only --cached | grep '\.py$' | \
#     xargs bash ops/lint-pii-allowlist.sh     # pre-commit mode
#
# Exit codes
# ----------
#   0 — no violations
#   1 — one or more violations found

set -uo pipefail

RED='\033[0;31m'
YELLOW='\033[1;33m'
GREEN='\033[0;32m'
CYAN='\033[0;36m'
NC='\033[0m'

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"

# Raw-CUSTOMER-PII field names — pipe-separated for grep -E.
# Scope narrowed 2026-05-14 to customer info only (see header note).
# Notes:
#   - `customer_phone` must NOT match `customer_phone_last4` — handled by
#     requiring `:` immediately (no `_` after the name).
#   - `address_line` here matches inside any `class CustomerXxx(BaseModel)`
#     scope — use file-level escape hatch `# pii-lint: ignore` in FieldSpecialist /
#     employee model files (FieldSpecialist address is internal-employee data,
#     not customer PII).
PII_FIELDS_PATTERN='^[[:space:]]*(customer_phone|patient_mobile_e164|patient_mobile|address_line)[[:space:]]*:'

# ── collect files ────────────────────────────────────────────────────────────
FILES=()
if [[ $# -eq 0 ]]; then
    while IFS= read -r f; do FILES+=("$f"); done < <(
        find "${REPO_ROOT}/src/services" -name "*.py" -type f \
            -not -path "*/__pycache__/*" \
            | sort
    )
else
    for arg in "$@"; do
        [[ "$arg" == /* ]] && FILES+=("$arg") || FILES+=("${REPO_ROOT}/${arg}")
    done
fi

ERRORS=0
SKIPPED=0
CHECKED=0

# ── per-file scan ────────────────────────────────────────────────────────────
for filepath in "${FILES[@]}"; do
    [[ -f "$filepath" ]] || continue
    [[ "$filepath" == *.py ]] || continue

    relpath="${filepath#${REPO_ROOT}/}"

    # File-level escape hatch
    if grep -q "# pii-lint: ignore" "$filepath" 2>/dev/null; then
        SKIPPED=$(( SKIPPED + 1 ))
        continue
    fi

    CHECKED=$(( CHECKED + 1 ))

    while IFS=: read -r lineno matched_line; do
        # Skip lines that themselves carry an inline ignore marker
        if echo "$matched_line" | grep -q "# pii-lint: ignore"; then
            continue
        fi
        echo -e "${RED}[ERROR]${NC} ${relpath}:${lineno} — raw PII field declared:"
        echo    "        ${matched_line}"
        ERRORS=$(( ERRORS + 1 ))
    done < <(grep -nE "${PII_FIELDS_PATTERN}" "$filepath" 2>/dev/null)
done

# ── summary ──────────────────────────────────────────────────────────────────
echo ""
echo -e "${CYAN}[pii-allowlist-lint]${NC} Checked: ${CHECKED} files  Skipped (escape-hatch): ${SKIPPED}"

if [[ $ERRORS -gt 0 ]]; then
    echo -e "${RED}[pii-allowlist-lint] FAILED — ${ERRORS} raw customer-PII field declaration(s) found.${NC}" >&2
    echo -e "${RED}  Use masked variants (customer_phone_last4 / patient_mobile_last4) ${NC}" >&2
    echo -e "${RED}  in default responses. Raw values must be served by the audit-gated ${NC}" >&2
    echo -e "${RED}  reveal-pii routes.${NC}" >&2
    echo -e "${RED}  See docs/DESIGN-PRINCIPLES.md §Principle 6 for the substrate decision.${NC}" >&2
    echo -e "${RED}  PII scope = CUSTOMER info only — FieldSpecialist / employee fields are NOT PII${NC}" >&2
    echo -e "${RED}  (see memory/feedback_hmo_email_not_pii.md).${NC}" >&2
    echo -e "${RED}  To exempt a file (e.g. reveal-pii routes) add '# pii-lint: ignore'.${NC}" >&2
    exit 1
fi

echo -e "${GREEN}[pii-allowlist-lint] PASSED.${NC}"
exit 0
