#!/usr/bin/env bash
# ops/state-of-system/vps-side.sh — VPS snapshot: systemd timers + docker containers
#
# Emits a markdown report section to stdout. Caller redirects to file.
#
# Usage:
#   bash ops/state-of-system/vps-side.sh
#   bash ops/state-of-system/vps-side.sh > /tmp/vps-snapshot.md
#
# Requires: ssh alias "ops_host" configured in ~/.ssh/config
# SSH round-trips: 2 (one for timers, one for containers)

set -euo pipefail

TODAY=$(date -u '+%Y-%m-%d')

# ─────────────────────────────────────────────────────────────────────────────
# 1. Fetch timer data (single SSH round-trip)
#    Emits TSV lines: timer|last_run|next_run|result
#    systemctl list-timers columns (space-separated, --no-pager):
#      NEXT LEFT LAST PASSED UNIT ACTIVATES
# ─────────────────────────────────────────────────────────────────────────────
TIMER_RAW=$(ssh ops_host '
set -uo pipefail

# Get list-timers output filtered to voc-ct, then per-unit Result
# list-timers output example line (tab/space delimited):
#   Mon 2026-05-18 06:30:00 UTC  2h 15min left  Sun 2026-05-17 02:30:00 UTC  1 day 3h ago  voc-ct-foo.timer  voc-ct-foo.service

# Step 1: raw list-timers lines for voc-ct timers (strip header/footer)
LIST=$(systemctl list-timers --no-pager --all 2>/dev/null | grep "voc-ct" || true)

if [[ -z "$LIST" ]]; then
    echo "__NO_TIMERS__"
    exit 0
fi

# Step 2: for each timer, get Result from the corresponding service
# Output format: TIMER_NAME|RESULT
declare -A RESULTS
while IFS= read -r line; do
    timer=$(echo "$line" | grep -oE "voc-ct-[a-z0-9-]+\.timer" || true)
    [[ -z "$timer" ]] && continue
    svc="${timer%.timer}.service"
    result=$(systemctl show -p Result --value "$svc" 2>/dev/null || echo "unknown")
    RESULTS["$timer"]="$result"
done <<< "$LIST"

# Step 3: emit TSV: timer|last_ts|next_ts|result
# Parse list-timers columns. The format has variable spacing; use awk.
# Columns after trimming: NEXT(date time tz) | left | LAST(date time tz) | passed | UNIT | ACTIVATES
# We want: NEXT cols 1-3, LAST cols 5-7 (or "n/a n/a n/a"), UNIT col 9
echo "$LIST" | awk -v OFS="|" "
{
    # Try to find the UNIT column (contains .timer)
    unit = \"\"
    for (i=1; i<=NF; i++) {
        if (\$i ~ /voc-ct-.*\.timer/) { unit = \$i; break }
    }
    if (unit == \"\") next

    # NEXT_RUN: columns before the left/right marker
    # list-timers format: NEXT_DATE NEXT_TIME NEXT_TZ  LEFT_STR  LAST_DATE LAST_TIME LAST_TZ  PASSED_STR  UNIT  ACTIVATES
    # Field positions depend on whether LAST is populated.
    # Strategy: find unit position, work backwards.
    u_pos = 0
    for (i=1; i<=NF; i++) if (\$i == unit) { u_pos = i; break }

    # ACTIVATES is after unit (may be missing)
    # Fields before unit (u_pos-1 backward):
    #   (u_pos-1) = PASSED_STR end  ... complex. Use simpler heuristic:
    # The NEXT block is always first: \$1 \$2 \$3 = date time tz
    # For LAST: look for \"n/a\" (when never run) or another date/time/tz triplet
    # We emit raw strings; Python on the caller side normalizes.

    next_date = \$1; next_time = \$2; next_tz = \$3

    # Find LAST: scan from field 5 onward looking for date pattern YYYY-MM-DD
    last_date = \"n/a\"; last_time = \"n/a\"; last_tz = \"n/a\"
    for (i=5; i<=u_pos-2; i++) {
        if (\$i ~ /^[0-9]{4}-[0-9]{2}-[0-9]{2}$/) {
            last_date = \$i
            last_time = \$(i+1)
            last_tz   = \$(i+2)
            break
        }
    }
    # Handle \"n/a\" marker in list-timers (timer never run)
    if (\$5 == \"n/a\") { last_date = \"n/a\"; last_time = \"n/a\"; last_tz = \"n/a\" }

    print unit, next_date\" \"next_time\" \"next_tz, last_date\" \"last_time\" \"last_tz
}" | while IFS="|" read -r timer next_ts last_ts; do
    result="${RESULTS[$timer]:-unknown}"
    echo "${timer}|${last_ts}|${next_ts}|${result}"
done
' 2>/dev/null)

# ─────────────────────────────────────────────────────────────────────────────
# 2. Fetch container data (single SSH round-trip)
#    Emits TSV: name|status|ports|health|started_at
# ─────────────────────────────────────────────────────────────────────────────
CONTAINER_RAW=$(ssh ops_host '
IDS=$(docker ps --filter name=voc-ct- -q 2>/dev/null || true)
ALL=$(docker ps --filter name=voc-ct- --format "{{.Names}}|{{.Status}}|{{.Ports}}" 2>/dev/null || true)

if [[ -z "$ALL" ]]; then
    echo "__NO_CONTAINERS__"
    exit 0
fi

# Inspect for health + started_at
INSPECT=""
if [[ -n "$IDS" ]]; then
    INSPECT=$(docker inspect --format "{{.Name}}|{{.State.Health.Status}}|{{.State.StartedAt}}" $IDS 2>/dev/null || true)
fi

# Build lookup: name -> health|started_at (strip leading slash from .Name)
declare -A HEALTH_MAP
declare -A STARTED_MAP
while IFS="|" read -r name health started; do
    clean="${name#/}"
    HEALTH_MAP["$clean"]="$health"
    STARTED_MAP["$clean"]="$started"
done <<< "$INSPECT"

while IFS="|" read -r name status ports; do
    health="${HEALTH_MAP[$name]:-no-healthcheck}"
    started="${STARTED_MAP[$name]:-}"
    echo "${name}|${status}|${ports}|${health}|${started}"
done <<< "$ALL"
' 2>/dev/null)

# ─────────────────────────────────────────────────────────────────────────────
# 3. Parse + render markdown via Python (awk for SSH remote; Python locally)
# ─────────────────────────────────────────────────────────────────────────────
python3 - "$TODAY" "$TIMER_RAW" "$CONTAINER_RAW" <<'PYEOF'
import sys
import re
from datetime import datetime, timezone, timedelta

today      = sys.argv[1]
timer_raw  = sys.argv[2]
cont_raw   = sys.argv[3]

# ── helpers ────────────────────────────────────────────────────────────────

def parse_utc(ts: str):
    """Parse 'YYYY-MM-DD HH:MM:SS UTC' or 'n/a ...' → datetime | None"""
    ts = ts.strip()
    if not ts or ts.startswith("n/a"):
        return None
    # Try full ISO-ish with weekday prefix e.g. "Mon 2026-05-18 06:30:00 UTC"
    ts = re.sub(r"^[A-Za-z]{3}\s+", "", ts)  # strip weekday
    ts = re.sub(r"\s+UTC$", "", ts).strip()
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d"):
        try:
            return datetime.strptime(ts, fmt).replace(tzinfo=timezone.utc)
        except ValueError:
            pass
    return None

CADENCE_BRACKETS = [
    (5*60,       "5m"),
    (15*60,      "15m"),
    (30*60,      "30m"),
    (60*60,      "1h"),
    (4*3600,     "4h"),
    (6*3600,     "6h"),
    (12*3600,    "12h"),
    (24*3600,    "24h"),
    (7*86400,    "weekly"),
]

def infer_cadence(last_dt, next_dt):
    """Infer cadence from gap; round to nearest bracket."""
    if last_dt is None or next_dt is None:
        return "unknown"
    gap = (next_dt - last_dt).total_seconds()
    if gap <= 0:
        return "unknown"
    best_label = "unknown"
    best_diff  = float("inf")
    for secs, label in CADENCE_BRACKETS:
        diff = abs(gap - secs)
        if diff < best_diff:
            best_diff = diff
            best_label = label
    return best_label

def cadence_seconds(label):
    lookup = {"5m": 300, "15m": 900, "30m": 1800, "1h": 3600,
              "4h": 14400, "6h": 21600, "12h": 43200, "24h": 86400,
              "weekly": 604800}
    return lookup.get(label, 0)

def timer_verdict(last_dt, next_dt, result, cadence_label):
    now = datetime.now(timezone.utc)
    if last_dt is None:
        return "RED"
    csec = cadence_seconds(cadence_label)
    if csec == 0:
        csec = 86400  # fallback
    age = (now - last_dt).total_seconds()
    if result in ("success", ""):  # "" means service never ran but timer ok
        if age <= csec * 1.25:
            return "GREEN"
        elif age <= csec * 2:
            return "YELLOW"
        else:
            return "RED"
    else:
        # Non-success result
        if age <= csec * 2:
            return "YELLOW"
        else:
            return "RED"

def fmt_dt(dt):
    if dt is None:
        return "n/a"
    return dt.strftime("%Y-%m-%d %H:%M")

# ── parse timers ────────────────────────────────────────────────────────────

timer_rows = []
timer_counts = {"GREEN": 0, "YELLOW": 0, "RED": 0}

if timer_raw.strip() and timer_raw.strip() != "__NO_TIMERS__":
    for line in timer_raw.strip().splitlines():
        line = line.strip()
        if not line or "|" not in line:
            continue
        parts = line.split("|")
        if len(parts) < 4:
            continue
        tname, last_ts, next_ts, result = parts[0], parts[1], parts[2], parts[3]
        result = result.strip()

        last_dt = parse_utc(last_ts)
        next_dt = parse_utc(next_ts)

        cadence = infer_cadence(last_dt, next_dt)
        verdict = timer_verdict(last_dt, next_dt, result, cadence)

        timer_rows.append({
            "timer":    tname,
            "last_run": last_dt,
            "next_run": next_dt,
            "cadence":  cadence,
            "result":   result if result else "—",
            "verdict":  verdict,
        })
        timer_counts[verdict] = timer_counts.get(verdict, 0) + 1

# Sort by next_run ascending (None → end)
timer_rows.sort(key=lambda r: (r["next_run"] is None, r["next_run"] or datetime.max.replace(tzinfo=timezone.utc)))

# ── parse containers ────────────────────────────────────────────────────────

cont_rows = []
cont_counts = {"GREEN": 0, "YELLOW": 0, "RED": 0}

now_utc = datetime.now(timezone.utc)

def parse_started(s: str):
    """Parse Docker StartedAt RFC3339 e.g. '2026-05-17T12:34:56.789Z'"""
    if not s:
        return None
    s = re.sub(r"\.\d+Z$", "Z", s).rstrip("Z")
    try:
        return datetime.fromisoformat(s).replace(tzinfo=timezone.utc)
    except Exception:
        return None

def extract_port(ports: str) -> str:
    """Pull the first host port from 'docker ps' .Ports field."""
    m = re.search(r"0\.0\.0\.0:(\d+)->", ports)
    if m:
        return m.group(1)
    return ports[:30] if ports else "—"

def fmt_uptime(started_dt):
    if started_dt is None:
        return "unknown"
    delta = now_utc - started_dt
    secs  = int(delta.total_seconds())
    if secs < 0:
        return "just started"
    if secs < 120:
        return f"{secs}s"
    if secs < 3600:
        return f"{secs//60}m"
    if secs < 86400:
        h = secs // 3600
        m = (secs % 3600) // 60
        return f"{h}h {m}m"
    d = secs // 86400
    h = (secs % 86400) // 3600
    return f"{d}d {h}h"

def container_verdict(status: str, health: str, started_dt) -> str:
    status_lo = status.lower()
    if "exit" in status_lo or "restarting" in status_lo or "dead" in status_lo:
        return "RED"
    if started_dt and (now_utc - started_dt).total_seconds() < 300:
        return "YELLOW"
    if health in ("healthy", "no-healthcheck", ""):
        return "GREEN"
    if health == "unhealthy":
        return "YELLOW"
    return "YELLOW"

if cont_raw.strip() and cont_raw.strip() != "__NO_CONTAINERS__":
    for line in cont_raw.strip().splitlines():
        line = line.strip()
        if not line or "|" not in line:
            continue
        parts = line.split("|", 4)
        if len(parts) < 5:
            # pad missing fields
            parts += [""] * (5 - len(parts))
        name, status, ports, health, started_str = parts
        started_dt = parse_started(started_str)
        verdict    = container_verdict(status, health, started_dt)

        cont_rows.append({
            "name":    name,
            "port":    extract_port(ports),
            "uptime":  fmt_uptime(started_dt),
            "health":  health if health else "—",
            "status":  status,
            "verdict": verdict,
            "started": started_dt,
        })
        cont_counts[verdict] = cont_counts.get(verdict, 0) + 1

# Sort by uptime ascending (most recently restarted = top)
cont_rows.sort(key=lambda r: (r["started"] is None, r["started"] or datetime.min.replace(tzinfo=timezone.utc)), reverse=True)

# ── emit markdown ──────────────────────────────────────────────────────────

VERDICT_ICON = {"GREEN": "✅", "YELLOW": "⚠️", "RED": "🔴"}

T_total = len(timer_rows)
T_g     = timer_counts.get("GREEN", 0)
T_y     = timer_counts.get("YELLOW", 0)
T_r     = timer_counts.get("RED", 0)

C_total = len(cont_rows)
C_g     = cont_counts.get("GREEN", 0)
C_y     = cont_counts.get("YELLOW", 0)
C_r     = cont_counts.get("RED", 0)

print(f"## VPS timers & services · {today}")
print()
print(f"Timers: {T_total} total · {T_g} green · {T_y} yellow · {T_r} red")
print(f"Services: {C_total} total · {C_g} green · {C_y} yellow · {C_r} red")
print()

# ── Section A: timers ──────────────────────────────────────────────────────
print("### A — systemd timers")
print()
if not timer_rows:
    print("_No voc-ct-\\*.timer units found on VPS._")
else:
    print("| timer | last\\_run (UTC) | next\\_run (UTC) | cadence | result | verdict |")
    print("|---|---|---|---|---|---|")
    for r in timer_rows:
        icon = VERDICT_ICON.get(r["verdict"], "?")
        print(f"| {r['timer']} | {fmt_dt(r['last_run'])} | {fmt_dt(r['next_run'])} | {r['cadence']} | {r['result']} | {icon} {r['verdict']} |")

print()

# ── Section B: containers ──────────────────────────────────────────────────
print("### B — docker containers")
print()
if not cont_rows:
    print("_No voc-ct-\\* containers found on VPS._")
else:
    print("| container | port | uptime | health | verdict |")
    print("|---|---|---|---|---|")
    for r in cont_rows:
        icon = VERDICT_ICON.get(r["verdict"], "?")
        print(f"| {r['name']} | {r['port']} | {r['uptime']} | {r['health']} | {icon} {r['verdict']} |")

PYEOF
