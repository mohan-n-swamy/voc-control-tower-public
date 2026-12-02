#!/usr/bin/env bash
# W1 migration extractor — assembles 200..205 VERBATIM from pack sources.
# Contract: every byte of SQL comes from a source file range. The only permitted
# mutation is the declared rename map (slices carry pre-renumber names; lld.md §1 renumbers).
# Proof: reverse-substitute the assembled file and diff against the concatenated source.
set -euo pipefail
PACK="/Users/developer/code workshop/claude projects/NorthstarOps/voc-control-tower/specs/217-specialist-360-v2"
OUT="/Users/developer/code workshop/claude projects/NorthstarOps/voc-control-tower/db/migrations"
WORK="${W1_WORK:-/tmp/w1-extract}"
mkdir -p "$WORK"
cd "$PACK"

# name|ranges (file:start-end , ordered)|old_ledger_name|new_ledger_name
# Sources are addressed as <file>#sql<N> -- the Nth ```sql fence in that file --
# NOT by line number. Line ranges are brittle: editing a source shifts every range
# after the edit, and the verbatim gate CANNOT catch it because the copy is still
# faithful to the (now wrong) range. That is not hypothetical: adding the active-only
# filter to V2-VISIT lld §2 pushed its closing fence from 179 to 184, silently
# truncating certification_due_v mid-SELECT. Only the live apply found it.
# `:INSERT` restricts a fence to the lines matching that pattern.
MANIFEST='
200_specialist_wbr_cohorts|pack/V2-WAVES/lld.md#sql1,pack/V2-WAVES/lld.md#sql2,pack/V2-WAVES/lld.md#sql4,pack/V2-WAVES/lld.md#sql3:INSERT|200_specialist_wbr_cohorts|200_specialist_wbr_cohorts
201_specialist_wbr_order_fact|components/S1a.md#sql1|201_specialist_wbr_order_fact|201_specialist_wbr_order_fact
202_v2_gov_governance|pack/V2-GOV/lld.md#sql1,components/C15a.md#sql1|NONE|202_v2_gov_governance
203_v2_visit_substrate|pack/V2-VISIT/lld.md#sql1,pack/V2-VISIT/lld.md#sql2|202_v2_visit_substrate|203_v2_visit_substrate
204_v2_exit_outcome_event|pack/V2-EXIT/lld.md#sql1|202_v2_exit_outcome_event|204_v2_exit_outcome_event
205_v2_defs_issues_restatements|pack/V2-DEFS/lld.md#sql1,pack/V2-DEFS/lld.md#sql2|203_v2_defs_issues_restatements|205_v2_defs_issues_restatements
'

FAIL=0
echo "=== W1 EXTRACTION ==="
while IFS='|' read -r name ranges oldn newn; do
  [ -z "$name" ] && continue
  raw="$WORK/$name.raw.sql"; : > "$raw"
  for r in ${ranges//,/ }; do
    spec="${r#*#}"; f="${r%%#*}"
    filter=""; case "$spec" in *:*) filter="${spec#*:}"; spec="${spec%%:*}";; esac
    idx="${spec#sql}"
    if [ ! -f "$f" ]; then echo "  MISSING SOURCE $f"; FAIL=1; continue; fi
    body=$(FENCE_IDX="$idx" python3 - "$f" <<'FENCE'
import os, sys, re
idx = int(os.environ["FENCE_IDX"])
lines = open(sys.argv[1]).read().split("\n")
n, out, inside = 0, [], False
for ln in lines:
    if ln.startswith("```"):
        if not inside:
            if ln.strip() == "```sql":
                n += 1
                inside = (n == idx)
            continue
        else:
            inside = False
            break
    elif inside:
        out.append(ln)
print("\n".join(out))
FENCE
)
    if [ -z "$body" ]; then echo "  EMPTY FENCE $f#sql$idx — addressing is wrong"; FAIL=1; continue; fi
    if [ -n "$filter" ]; then body=$(grep -- "$filter" <<< "$body"); fi
    printf '%s\n\n' "$body" >> "$raw"
  done
  # Repo contract (CLAUDE.md:370-375): ops/migrate.sh NEVER writes the ledger.
  # A migration with no self-registration re-applies forever. GOV(202)/DEFS(205)
  # sources carry none -- add it BEFORE assembly, and mark the file NOT-VERBATIM.
  ADDED=""; PATCHED=""
  if ! grep -q 'INSERT INTO migrations.applied' "$raw"; then
    lname="$newn"; [ "$oldn" != "NONE" ] && lname="$oldn"
    printf '\n-- [added by W1 assembly: source carries no self-registration; repo contract CLAUDE.md:370-375 requires it]\nINSERT INTO migrations.applied(name) VALUES (%s%s%s) ON CONFLICT DO NOTHING;\n' "'" "$lname" "'" >> "$raw"
    ADDED=" +ledger-added"
  fi

  # assembled = raw with the declared rename applied
  asm="$WORK/$name.sql"
  if [ "$oldn" = "NONE" ]; then cp "$raw" "$asm"; else sed "s/${oldn}/${newn}/g" "$raw" > "$asm"; fi

  # PROOF: reverse-substituting the rename must reproduce raw byte-for-byte
  if [ "$oldn" = "NONE" ]; then rev="$asm"; else rev="$WORK/$name.rev.sql"; sed "s/${newn}/${oldn}/g" "$asm" > "$rev"; fi
  if diff -q "$raw" "$rev" >/dev/null 2>&1; then verdict="VERBATIM-OK"; else verdict="DRIFT"; FAIL=1; fi

  # ── DECLARED PATCHES (post-verbatim, each one recorded in the receipt) ──────
  # P1 LEDGER-LAST (general rule, all files). Repo contract: the up file must END with
  #    its self-registration. Assembling section-1-then-section-2 can leave DDL after it,
  #    so a later failure still marks the migration applied. Move it to the end, always.
  #
  #    Moves the WHOLE STATEMENT, not the matching line. 204's source splits it as
  #        INSERT INTO migrations.applied(name) VALUES ('...')
  #          ON CONFLICT DO NOTHING;
  #    and a line-wise move stranded the second line and left the relocated INSERT with
  #    no terminator -- broken SQL that the "no statements after the ledger" check waved
  #    through, because ON CONFLICT is not a statement keyword. Caught by the structural
  #    gate below, after the live dry run had already died on it.
  if grep -q 'INSERT INTO migrations.applied' "$asm"; then
    python3 - "$asm" <<'LEDGER'
import sys
path = sys.argv[1]
lines = open(path).read().split("\n")
kept, stmt, i = [], [], 0
while i < len(lines):
    if "INSERT INTO migrations.applied" in lines[i]:
        while i < len(lines):
            stmt.append(lines[i])
            if lines[i].rstrip().endswith(";"):
                i += 1
                break
            i += 1
        continue
    kept.append(lines[i])
    i += 1
while kept and not kept[-1].strip():
    kept.pop()
kept += [
    "",
    "-- [W1 patch P1: ledger self-registration moved to end of file "
    "(repo contract CLAUDE.md:370-375)]",
] + stmt + [""]
open(path, "w").write("\n".join(kept))
LEDGER
    PATCHED="$PATCHED P1"
  fi

  # P2 RESOLVE-STOP (203 only). pack/V2-VISIT/lld.md:181 declares an assemble-time STOP:
  #    "if specialist_360.identity lacks designation_code, probe and join via the real
  #     designation source before applying." Probed: 050_specialist_360_identity_init.sql has
  #    no such column; the real source is people.employee.designation_code
  #    (188_people_init.sql:39), joinable on specialist_id and already granted to
  #    voc_specialist_360 by 208. Executing the STOP, not overriding it.
  if [ "$name" = "203_v2_visit_substrate" ]; then
    if grep -q 'JOIN mandatory m ON m.designation_code = i.designation_code' "$asm"; then
      perl -0pi -e "s{    JOIN mandatory m ON m\.designation_code = i\.designation_code   -- probe real column at assemble}{    JOIN people.employee pe ON pe.specialist_id = i.specialist_id\n    JOIN mandatory m ON m.designation_code = pe.designation_code  -- [W1 patch P2] STOP resolved: specialist_360.identity has no designation_code (050); real source is people.employee.designation_code (188:39), granted by 208}" "$asm"
      PATCHED="$PATCHED P2"
    fi
  fi

  # STRUCTURAL GATE. The truncation above produced an assembled file whose parens do
  # not balance and whose final statement never terminates. Neither the verbatim diff
  # nor a line count can see that; this can.
  struct=$(python3 - "$asm" <<'STRUCT'
import re, sys
raw = open(sys.argv[1]).read()
# strip line comments and single-quoted literals before counting
noc = re.sub(r"--[^\n]*", "", raw)
noc = re.sub(r"'(?:[^']|'')*'", "''", noc)
depth = noc.count("(") - noc.count(")")
body = [l for l in noc.split("\n") if l.strip()]
last = body[-1].strip() if body else ""
problems = []
if depth != 0:
    problems.append(f"unbalanced-parens({depth:+d})")
if not last.endswith(";"):
    problems.append("last-statement-unterminated")
print(",".join(problems) if problems else "OK")
STRUCT
)
  if [ "$struct" != "OK" ]; then
    echo "  STRUCTURAL FAILURE $name: $struct"
    FAIL=1
  fi

  ddl=$(grep -cE '^\s*(CREATE|ALTER|INSERT|DROP)' "$asm" || true)
  ledger=$(grep -c 'INSERT INTO migrations.applied' "$asm" || true)
  fence=$(grep -c '^```' "$asm" || true)
  printf '  %-34s lines=%-4s ddl=%-3s ledger=%-2s stray_fence=%-2s %s\n' \
    "$name" "$(wc -l < "$asm" | tr -d ' ')" "$ddl" "$ledger" "$fence" "$verdict$ADDED$PATCHED"
done <<< "$MANIFEST"
echo "=== FAIL=$FAIL ==="
