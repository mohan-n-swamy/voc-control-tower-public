#!/usr/bin/env bash
# ops/check-systemd-timers.sh — G-guard against the honor-system DNA where a
# systemd timer is treated as "running" because it's `enabled`, while
# LastTriggerUSec= is blank (timer has never actually fired).
#
# WHY THIS EXISTS (incident, 2026-05-12):
#   The datastreams audit found six voc-ct-specialist-360-* timers were marked
#   `active waiting` by systemctl, but `LastTriggerUSec=` was blank for all
#   of them — they had never fired. Operator (Mohan) saw them as "running"
#   via `systemctl list-timers` and only the audit caught the lie.
#
#   Declaring intent (`enabled`) ≠ mechanism. LastTriggerUSec IS the mechanism.
#
# WHAT THIS DOES:
#   For every loaded `voc-ct-*.timer` unit on this host:
#     1. Read LastTriggerUSec via `systemctl show`.
#     2. If blank → STALE (never fired).
#     3. Otherwise derive the expected interval from the timer's schedule
#        (TimersMonotonic OnUnitActiveUSec for monotonic timers, OnCalendar
#         pattern for calendar timers).
#     4. If age > interval × 1.5 → STALE.
#   Print one line per stale timer to stderr. Exit 1 if any stale, 0 otherwise.
#
# USAGE:
#   bash ops/check-systemd-timers.sh                     # production: real systemctl
#   SYSTEMCTL=./tests/ops/_fake_systemctl bash ops/check-systemd-timers.sh
#                                                       # tests: mock systemctl
#
# EXIT CODES:
#   0 — all voc-ct-*.timer units are fresh (or none exist)
#   1 — one or more timers are stale (or never fired)
#
# DEPENDENCIES: bash 4+, GNU date (for `date -d` parsing). Pure bash; no LLM.

set -uo pipefail

SYSTEMCTL="${SYSTEMCTL:-systemctl}"
NOW_EPOCH="${NOW_EPOCH:-$(date +%s)}"
DAILY_THRESHOLD_SEC=$(( 25 * 3600 ))   # 25h fallback for daily-class timers
MONTHLY_THRESHOLD_SEC=$(( 35 * 86400 )) # longest month + four-day release slack

log_stale() { echo "STALE: $*" >&2; }
log_info()  { echo "[check-systemd-timers] $*"; }

# ── 1. enumerate voc-ct-* timer units ────────────────────────────────────────
mapfile -t TIMERS < <(
    "$SYSTEMCTL" list-units --type=timer --all --no-pager --no-legend 2>/dev/null \
        | grep -oE 'voc-ct-[a-z0-9-]+\.timer' \
        | sort -u
)

if [[ ${#TIMERS[@]} -eq 0 ]]; then
    log_info "no voc-ct-*.timer units found on this host — nothing to check"
    exit 0
fi

log_info "checking ${#TIMERS[@]} voc-ct-*.timer unit(s)"

FAILED=0

# Convert a systemd timestamp like "Tue 2026-05-12 15:29:26 UTC" to epoch.
# Returns "" on parse failure or empty input.
# Portable across GNU date (Linux VPS) and BSD date (macOS dev).
ts_to_epoch() {
    local ts="$1"
    [[ -z "$ts" || "$ts" == "n/a" || "$ts" == "0" ]] && { echo ""; return; }

    # Try GNU date (works on Linux VPS — accepts free-form "Tue 2026-05-12 15:29:26 UTC")
    local out
    out=$(date -d "$ts" +%s 2>/dev/null)
    if [[ -n "$out" ]]; then
        echo "$out"; return
    fi

    # BSD/macOS fallback — strip leading weekday (3 letters + space) and
    # trailing timezone, then parse "YYYY-MM-DD HH:MM:SS" as UTC.
    local stripped
    stripped=$(echo "$ts" | sed -E 's/^[A-Za-z]{3} //' | sed -E 's/ UTC$//' | sed -E 's/ +[A-Z]{2,4}$//')
    out=$(TZ=UTC date -j -f "%Y-%m-%d %H:%M:%S" "$stripped" +%s 2>/dev/null)
    if [[ -n "$out" ]]; then
        echo "$out"; return
    fi

    echo ""
}

# Derive expected interval (sec) from a timer's schedule fields.
#   $1 = TimersMonotonic value (may contain "OnUnitActiveUSec=15min")
#   $2 = TimersCalendar value (may contain "OnCalendar=*-*-* 22:50:00 UTC"
#                              or          "OnCalendar=*-*-* *:00:00 UTC")
# Echo interval in seconds. 0 if undeterminable.
derive_interval_sec() {
    local mono="$1"
    local cal="$2"

    # monotonic timer with OnUnitActiveUSec=…
    if [[ "$mono" =~ OnUnitActiveUSec=([0-9]+)(s|sec|min|h|d|w)? ]]; then
        local num="${BASH_REMATCH[1]}"
        local unit="${BASH_REMATCH[2]:-s}"
        case "$unit" in
            s|sec) echo $(( num )); return ;;
            min)   echo $(( num * 60 )); return ;;
            h)     echo $(( num * 3600 )); return ;;
            d)     echo $(( num * 86400 )); return ;;
            w)     echo $(( num * 604800 )); return ;;
        esac
    fi

    # calendar timer — classify by OnCalendar pattern
    if [[ "$cal" == *"OnCalendar="* ]]; then
        # Strip everything before OnCalendar= and after the next ;
        local spec
        spec=$(echo "$cal" | sed -n 's/.*OnCalendar=\([^;]*\).*/\1/p' | sed 's/[[:space:]]*$//')
        # Weekly (named weekday + fixed time), e.g. Sun *-*-* 03:30:00 UTC.
        if [[ "$spec" =~ ^(Mon|Tue|Wed|Thu|Fri|Sat|Sun)[[:space:]]+\*-\*-\*[[:space:]]+[0-9]{2}:[0-9]{2}:[0-9]{2} ]]; then
            echo 604800; return
        fi
        # Monthly (fixed day-of-month + fixed time), e.g. *-*-01 03:30:00 UTC.
        if [[ "$spec" =~ ^\*-\*-[0-9]{2}[[:space:]]+[0-9]{2}:[0-9]{2}:[0-9]{2} ]]; then
            echo 2592000; return
        fi
        # Hourly (*:00:00 or *:MM:00 where MM is fixed) — but only if hour field is "*"
        if [[ "$spec" =~ \*-\*-\*[[:space:]]+\*:[0-9]{2}:[0-9]{2} ]]; then
            echo 3600; return
        fi
        # Daily (fixed HH:MM:SS)
        if [[ "$spec" =~ \*-\*-\*[[:space:]]+[0-9]{2}:[0-9]{2}:[0-9]{2} ]]; then
            echo 86400; return
        fi
    fi

    echo 0
}

# ── 2. check each timer ──────────────────────────────────────────────────────
for unit in "${TIMERS[@]}"; do
    # systemctl show — single call per unit, parse multiple fields
    show_output=$("$SYSTEMCTL" show "$unit" \
                      -p LastTriggerUSec \
                      -p TimersMonotonic \
                      -p TimersCalendar \
                      --no-pager 2>/dev/null || true)

    last_trigger=$(echo "$show_output" | sed -n 's/^LastTriggerUSec=//p')
    timers_mono=$(echo "$show_output" | sed -n 's/^TimersMonotonic=//p')
    timers_cal=$(echo "$show_output" | sed -n 's/^TimersCalendar=//p')

    if [[ -z "$last_trigger" || "$last_trigger" == "n/a" || "$last_trigger" == "0" ]]; then
        log_stale "$unit has never fired (LastTriggerUSec is blank)"
        FAILED=1
        continue
    fi

    last_epoch=$(ts_to_epoch "$last_trigger")
    if [[ -z "$last_epoch" ]]; then
        log_stale "$unit has unparseable LastTriggerUSec='$last_trigger'"
        FAILED=1
        continue
    fi

    age_sec=$(( NOW_EPOCH - last_epoch ))
    interval_sec=$(derive_interval_sec "$timers_mono" "$timers_cal")

    if [[ "$interval_sec" -eq 0 ]]; then
        # Schedule unparseable — fall back to 25h "daily" threshold so we
        # never silently swallow staleness. Better to over-warn than miss.
        threshold=$DAILY_THRESHOLD_SEC
        bucket="unknown-cadence (fallback 25h)"
    else
        threshold=$(( interval_sec * 3 / 2 ))
        # Daily-class timers (interval=86400) use the 25h flat threshold
        # rather than 36h (1.5×24h) — matches the task spec.
        if [[ "$interval_sec" -eq 2592000 ]]; then
            threshold=$MONTHLY_THRESHOLD_SEC
            bucket="monthly"
        elif [[ "$interval_sec" -eq 86400 ]]; then
            threshold=$DAILY_THRESHOLD_SEC
            bucket="daily"
        elif [[ "$interval_sec" -eq 604800 ]]; then
            bucket="weekly"
        elif [[ "$interval_sec" -ge 3600 ]]; then
            bucket="hourly+"
        else
            bucket="subhourly"
        fi
    fi

    if [[ "$age_sec" -gt "$threshold" ]]; then
        log_stale "$unit last fired ${age_sec}s ago (threshold ${threshold}s, bucket=${bucket})"
        FAILED=1
    fi
done

if [[ "$FAILED" -ne 0 ]]; then
    log_info "one or more voc-ct-*.timer units are STALE — investigate above"
    exit 1
fi

log_info "all voc-ct-*.timer units fresh"
exit 0
