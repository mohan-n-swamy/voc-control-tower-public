#!/usr/bin/env bash
# ops/state-of-system/pg-side.sh
# Emit a markdown section to stdout describing the live Postgres DB state.
# Usage: bash ops/state-of-system/pg-side.sh > report.md
# Requires: ssh alias "ops_host" with access to voc-ct-db container.
set -euo pipefail

TODAY=$(date +%Y-%m-%d)

# ---------------------------------------------------------------------------
# Helper: pipe SQL to remote psql via stdin. Returns raw TSV (no headers).
# Using -F$'\x01' (chr(1)) as column separator so we can embed it in SELECT
# values and then split reliably on chr(1), avoiding tab/space issues.
# ---------------------------------------------------------------------------
run_sql() {
  printf '%s' "$1" | ssh ops_host \
    "cat | docker exec -i voc-ct-db psql -U voc_ct_admin -d voc_control_tower -P pager=off -tAF$'\x01'"
}

# ---------------------------------------------------------------------------
# ROUND 1: inventory + freshness-col discovery — ONE SSH call
# Each output line: marker^Afield^Afield...  (chr(1) = ^A = \x01)
# Q1 lines: Q1^Aschema^Atable^Abytes^Arows
# Q2 lines: Q2^Aschema^Atable^Afreshness_col
# Q3 lines: Q3^Aschema^Atable
# ---------------------------------------------------------------------------
R1_SQL="
SELECT
  'Q1' || chr(1) || n.nspname || chr(1) || c.relname
       || chr(1) || pg_total_relation_size(c.oid)::text
       || chr(1) || CASE
           WHEN c.relkind = 'p' THEN
             COALESCE((SELECT SUM(child.reltuples)::bigint
                       FROM pg_inherits inh
                       JOIN pg_class child ON child.oid = inh.inhrelid
                       WHERE inh.inhparent = c.oid), 0)
           ELSE greatest(c.reltuples::bigint, 0)
         END::text
FROM pg_class c
JOIN pg_namespace n ON n.oid = c.relnamespace
WHERE c.relkind IN ('r','p')
  AND n.nspname NOT IN ('pg_catalog','information_schema')
  AND n.nspname NOT LIKE 'pg_%'
ORDER BY n.nspname, c.relname;

SELECT
  'Q2' || chr(1) || sq.table_schema || chr(1) || sq.table_name || chr(1) || sq.freshness_col
FROM (
  SELECT
    table_schema, table_name,
    (array_remove(ARRAY[
       CASE WHEN bool_or(column_name='created_at')         THEN 'created_at'         END,
       CASE WHEN bool_or(column_name='updated_at')         THEN 'updated_at'         END,
       CASE WHEN bool_or(column_name='inserted_at')        THEN 'inserted_at'        END,
       CASE WHEN bool_or(column_name='edited_at')          THEN 'edited_at'          END,
       CASE WHEN bool_or(column_name='refreshed_at')       THEN 'refreshed_at'       END,
       CASE WHEN bool_or(column_name='received_at')        THEN 'received_at'        END,
       CASE WHEN bool_or(column_name='last_action_at')     THEN 'last_action_at'     END,
       CASE WHEN bool_or(column_name='event_at')           THEN 'event_at'           END,
       CASE WHEN bool_or(column_name='generated_at')       THEN 'generated_at'       END,
       CASE WHEN bool_or(column_name='synthesized_at')     THEN 'synthesized_at'     END,
       CASE WHEN bool_or(column_name='transcribed_at')     THEN 'transcribed_at'     END,
       CASE WHEN bool_or(column_name='recorded_at')        THEN 'recorded_at'        END,
       CASE WHEN bool_or(column_name='ingested_at')        THEN 'ingested_at'        END,
       CASE WHEN bool_or(column_name='action_at')          THEN 'action_at'          END,
       CASE WHEN bool_or(column_name='action_received_at') THEN 'action_received_at' END,
       CASE WHEN bool_or(column_name='sent_at')            THEN 'sent_at'            END,
       CASE WHEN bool_or(column_name='completed_at')       THEN 'completed_at'       END,
       CASE WHEN bool_or(column_name='fired_at')           THEN 'fired_at'           END,
       CASE WHEN bool_or(column_name='run_at')             THEN 'run_at'             END,
       CASE WHEN bool_or(column_name='captured_at')        THEN 'captured_at'        END,
       CASE WHEN bool_or(column_name='posted_at')          THEN 'posted_at'          END,
       CASE WHEN bool_or(column_name='started_at')         THEN 'started_at'         END
    ], NULL))[1] AS freshness_col
  FROM information_schema.columns
  WHERE column_name IN (
    'created_at','updated_at','inserted_at','edited_at','refreshed_at','received_at',
    'last_action_at','event_at','generated_at','synthesized_at','transcribed_at',
    'recorded_at','ingested_at','action_at','action_received_at','sent_at',
    'completed_at','fired_at','run_at','captured_at','posted_at','started_at'
  )
  AND table_schema NOT IN ('pg_catalog','information_schema')
  AND table_schema NOT LIKE 'pg_%'
  GROUP BY table_schema, table_name
) sq
WHERE sq.freshness_col IS NOT NULL
ORDER BY sq.table_schema, sq.table_name;

SELECT 'Q3' || chr(1) || table_schema || chr(1) || table_name
FROM information_schema.columns
WHERE column_name = 'cost_usd'
  AND table_schema NOT IN ('pg_catalog','information_schema')
  AND table_schema NOT LIKE 'pg_%'
ORDER BY table_schema, table_name;
"

R1_RAW=$(run_sql "$R1_SQL")

# Parse R1 with python — avoids all bash string-splitting fragility
# Emits structured output: JSON-like TSV for bash to consume
eval "$(python3 -c "
import sys, json

raw = '''$R1_RAW'''
lines = raw.split('\n')

tbl_order = []   # list of 'schema.table'
tbl_bytes = {}   # key -> bytes
tbl_rows  = {}   # key -> rows
fresh_col = {}   # key -> col
cost_tbls = []   # list of 'schema.table'

for line in lines:
    line = line.strip()
    if not line:
        continue
    parts = line.split('\x01')
    if not parts:
        continue
    tag = parts[0]
    if tag == 'Q1' and len(parts) >= 5:
        schema, table, bytes_, rows = parts[1], parts[2], parts[3], parts[4]
        key = schema + '.' + table
        tbl_order.append(key)
        tbl_bytes[key] = int(bytes_) if bytes_.isdigit() else 0
        tbl_rows[key]  = int(rows)   if rows.isdigit()   else 0
    elif tag == 'Q2' and len(parts) >= 4:
        schema, table, col = parts[1], parts[2], parts[3]
        key = schema + '.' + table
        fresh_col[key] = col
    elif tag == 'Q3' and len(parts) >= 3:
        schema, table = parts[1], parts[2]
        cost_tbls.append(schema + '.' + table)

# Emit as bash-sourceable assignments using base64 to avoid quoting issues
import base64

def b64(s): return base64.b64encode(s.encode()).decode()

# TBL_ORDER: newline-separated
print('TBL_ORDER_B64=' + b64('\n'.join(tbl_order)))
# TBL_BYTES: tab-separated key=val pairs
print('TBL_BYTES_B64=' + b64('\n'.join(k+'='+str(v) for k,v in tbl_bytes.items())))
print('TBL_ROWS_B64='  + b64('\n'.join(k+'='+str(v) for k,v in tbl_rows.items())))
print('FRESH_COL_B64=' + b64('\n'.join(k+'='+v for k,v in fresh_col.items())))
print('COST_TBLS_B64=' + b64('\n'.join(cost_tbls)))
" 2>/dev/null)"

# Decode base64 into bash data structures
decode_b64() { echo "$1" | base64 -d 2>/dev/null || echo "$1" | python3 -c "import sys,base64; print(base64.b64decode(sys.stdin.read()).decode())"; }

mapfile -t TBL_ORDER   < <(decode_b64 "$TBL_ORDER_B64")
mapfile -t COST_TABLES < <(decode_b64 "$COST_TBLS_B64")

declare -A TBL_BYTES TBL_ROWS FRESHNESS_COL

while IFS='=' read -r k v; do
  [[ -z "$k" ]] && continue
  TBL_BYTES["$k"]="$v"
done < <(decode_b64 "$TBL_BYTES_B64")

while IFS='=' read -r k v; do
  [[ -z "$k" ]] && continue
  TBL_ROWS["$k"]="$v"
done < <(decode_b64 "$TBL_ROWS_B64")

while IFS='=' read -r k v; do
  [[ -z "$k" ]] && continue
  FRESHNESS_COL["$k"]="$v"
done < <(decode_b64 "$FRESH_COL_B64")

# ---------------------------------------------------------------------------
# ROUND 2: ONE consolidated MAX(freshness_col)::date UNION ALL — second SSH call
# ---------------------------------------------------------------------------
declare -A LATEST_ROW

MAX_PARTS=()
for key in "${TBL_ORDER[@]}"; do
  col="${FRESHNESS_COL[$key]:-}"
  [[ -z "$col" ]] && continue
  schema="${key%%.*}"
  tbl="${key#*.}"
  MAX_PARTS+=("SELECT '${key}'::text, MAX(${col})::date::text FROM ${schema}.\"${tbl}\"")
done

if [[ ${#MAX_PARTS[@]} -gt 0 ]]; then
  # Use python to join parts cleanly — avoids bash UNION ALL trailing-strip fragility
  UNION_SQL=$(python3 -c "
import sys
parts = sys.argv[1:]
print('\nUNION ALL\n'.join(parts) + '\nORDER BY 1')
" "${MAX_PARTS[@]}")
  FRESHNESS_RAW=$(run_sql "$UNION_SQL")
  while IFS=$'\001' read -r tblkey latest; do
    [[ -z "$tblkey" ]] && continue
    LATEST_ROW["$tblkey"]="${latest}"
  done <<< "$FRESHNESS_RAW"
fi

# ---------------------------------------------------------------------------
# ROUND 3: cost_usd rollup — third SSH call
# ---------------------------------------------------------------------------
declare -A COST_CALLS COST_USD COST_EARLIEST COST_LATEST

if [[ ${#COST_TABLES[@]} -gt 0 ]]; then
  COST_PARTS=()
  for fulltbl in "${COST_TABLES[@]}"; do
    schema="${fulltbl%%.*}"
    tbl="${fulltbl#*.}"
    ts_col="${FRESHNESS_COL[$fulltbl]:-}"
    if [[ -n "$ts_col" ]]; then
      COST_PARTS+=("SELECT '${fulltbl}'::text, COUNT(*), ROUND(COALESCE(SUM(cost_usd),0)::numeric,2), MIN(${ts_col})::date::text, MAX(${ts_col})::date::text FROM ${schema}.\"${tbl}\"")
    else
      COST_PARTS+=("SELECT '${fulltbl}'::text, COUNT(*), ROUND(COALESCE(SUM(cost_usd),0)::numeric,2), ''::text, ''::text FROM ${schema}.\"${tbl}\"")
    fi
  done
  COST_UNION=$(python3 -c "
import sys
parts = sys.argv[1:]
print('\nUNION ALL\n'.join(parts) + '\nORDER BY 3 DESC')
" "${COST_PARTS[@]}")
  COST_RAW=$(run_sql "$COST_UNION")
  while IFS=$'\001' read -r tblkey calls usd earliest latest_c; do
    [[ -z "$tblkey" ]] && continue
    COST_CALLS["$tblkey"]="${calls:-0}"
    COST_USD["$tblkey"]="${usd:-0.00}"
    COST_EARLIEST["$tblkey"]="${earliest:-—}"
    COST_LATEST["$tblkey"]="${latest_c:-—}"
  done <<< "$COST_RAW"
fi

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------
human_bytes() {
  python3 -c "
b=${1:-0}
if b>=1073741824: print(f'{b/1073741824:.1f} GB')
elif b>=1048576:  print(f'{b/1048576:.1f} MB')
elif b>=1024:     print(f'{b/1024:.1f} KB')
else:             print(f'{b} B')
"
}

human_rows() {
  python3 -c "
r=${1:-0}
if r>=1_000_000: print(f'{r/1_000_000:.1f}M')
elif r>=1_000:   print(f'{r/1_000:.1f}K')
else:            print(str(r))
"
}

verdict() {
  # args: rows latest col
  python3 -c "
import datetime, sys
rows = ${1:-0}
latest = '${2:-}'
col = '${3:-}'
today = datetime.date.today()

if not col:
    print('🔴 RED' if rows >= 100 else '')
    sys.exit(0)
if rows == 0:
    print('🔴 RED'); sys.exit(0)
if not latest or latest in ('None',''):
    print('🔴 RED'); sys.exit(0)
try:
    d = datetime.date.fromisoformat(latest)
    age = (today - d).days
    if age <= 7:    print('🟢 GREEN')
    elif age <= 30: print('🟡 YELLOW')
    else:           print('🔴 RED')
except:
    print('🔴 RED')
"
}

# ---------------------------------------------------------------------------
# Sort by latest_row DESC NULLS LAST
# ---------------------------------------------------------------------------
SORT_INPUT=""
for key in "${TBL_ORDER[@]}"; do
  latest="${LATEST_ROW[$key]:-}"
  SORT_INPUT+="${key}"$'\t'"${latest}"$'\n'
done

mapfile -t SORTED_KEYS < <(printf '%s' "$SORT_INPUT" | python3 -c "
import sys
rows = []
for line in sys.stdin:
    line = line.rstrip('\n')
    if not line: continue
    parts = line.split('\t', 1)
    key = parts[0]
    lat = parts[1].strip() if len(parts) > 1 else ''
    if lat in ('None','null',''): lat = ''
    rows.append((key, lat))
rows.sort(key=lambda x: (x[1] == '', x[1]), reverse=False)
# Stable descending by date, empty at end
rows.sort(key=lambda x: (x[1] == '', x[1] if x[1] else ''), reverse=False)
# Re-sort: non-empty desc, empty last
rows = [r for r in rows if r[1]] + [r for r in rows if not r[1]]
rows_with_date = sorted((r for r in rows if r[1]), key=lambda x: x[1], reverse=True)
rows_without   = [r for r in rows if not r[1]]
for key, _ in rows_with_date + rows_without:
    print(key)
")

# ---------------------------------------------------------------------------
# Split: big (>=100 rows) vs small config tables
# ---------------------------------------------------------------------------
BIG_TABLES=()
SMALL_COUNT=0
declare -A SMALL_SCHEMAS

for key in "${SORTED_KEYS[@]}"; do
  rows="${TBL_ROWS[$key]:-0}"
  if (( rows >= 100 )); then
    BIG_TABLES+=("$key")
  else
    SMALL_COUNT=$(( SMALL_COUNT + 1 ))
    schema="${key%%.*}"
    SMALL_SCHEMAS["$schema"]=1
  fi
done

# ---------------------------------------------------------------------------
# Output markdown
# ---------------------------------------------------------------------------
echo "## PG data inventory · ${TODAY}"
echo ""
echo "_Live DB on ops_host VPS · ${#TBL_ORDER[@]} total tables · ${#BIG_TABLES[@]} with ≥100 rows shown_"
echo ""

echo "| table | rows | size | latest\_row | freshness\_col | verdict |"
echo "|---|---|---|---|---|---|"

for key in "${BIG_TABLES[@]}"; do
  bytes="${TBL_BYTES[$key]:-0}"
  rows="${TBL_ROWS[$key]:-0}"
  latest="${LATEST_ROW[$key]:-}"
  col="${FRESHNESS_COL[$key]:-}"
  v=$(verdict "$rows" "$latest" "$col")
  hr=$(human_rows "$rows")
  hb=$(human_bytes "$bytes")
  lat_display="${latest:-—}"
  [[ "$lat_display" == "None" ]] && lat_display="—"
  echo "| \`${key}\` | ${hr} | ${hb} | ${lat_display} | ${col:-—} | ${v} |"
done

echo ""
if (( SMALL_COUNT > 0 )); then
  schema_list=$(printf '%s ' "${!SMALL_SCHEMAS[@]}")
  echo "_+ ${SMALL_COUNT} config/reference tables with < 100 rows (schemas: ${schema_list}) — expected stale, omitted._"
  echo ""
fi

# ---------------------------------------------------------------------------
# LLM cost rollup
# ---------------------------------------------------------------------------
echo "## LLM-cost rollup"
echo ""

if [[ ${#COST_TABLES[@]} -eq 0 ]]; then
  echo "_No cost\_usd columns found._"
else
  echo "| table | calls | total\_usd | earliest\_at | latest\_at |"
  echo "|---|---|---|---|---|"
  TOTAL_USD=0
  for fulltbl in "${COST_TABLES[@]}"; do
    calls="${COST_CALLS[$fulltbl]:-0}"
    usd="${COST_USD[$fulltbl]:-0.00}"
    earliest="${COST_EARLIEST[$fulltbl]:-—}"
    latest_c="${COST_LATEST[$fulltbl]:-—}"
    [[ -z "$earliest" ]] && earliest="—"
    [[ -z "$latest_c" ]] && latest_c="—"
    printf "| \`%s\` | %s | \$%s | %s | %s |\n" \
      "$fulltbl" "$calls" "$usd" "$earliest" "$latest_c"
    int_part=$(python3 -c "print(int(float('${usd}')))" 2>/dev/null || echo 0)
    TOTAL_USD=$(( TOTAL_USD + int_part ))
  done
  echo ""
  echo "_Approximate total LLM spend tracked in DB: ~\$${TOTAL_USD}_"
fi
