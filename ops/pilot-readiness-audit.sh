#!/usr/bin/env bash
# ops/pilot-readiness-audit.sh — single-command pilot-launch readiness audit.
#
# Runs ~60 PASS/WARN/FAIL checks across 10 sections covering data, services,
# pipelines, audit/DPDPA, frontend, workflow, CI, substrate, docs, and known
# carryovers. Designed as the daily standup-ready health view in the run-up
# to pilot launch.
#
# Usage:
#   bash ops/pilot-readiness-audit.sh                # one-line summary per check
#   bash ops/pilot-readiness-audit.sh --verbose      # full diagnostic detail on non-PASS
#   bash ops/pilot-readiness-audit.sh --section <name>  # only run one section
#   bash ops/pilot-readiness-audit.sh --psql "..."   # override psql invocation
#
# Exit codes:
#   0 — FAIL count = 0 (pilot-launch readiness GREEN; WARN is acceptable)
#   1 — FAIL count > 0 (blocker present; do not launch pilot)
#   2 — script error (psql unreachable, ssh failure, etc.)
#
# Read-only. Never writes to prod DB or services. Safe to schedule daily.
#
# Companion: docs/PILOT-LAUNCH-CHECKLIST.md (human-walkthrough checklist).
# Extends:  ops/data-quality-check.sh (the 152 data invariants are wrapped as
#           one section here; this script adds 10 sections covering everything
#           OUTSIDE the SQL invariants).
#
# G-guard wiring:
#   - systemd timer ops/systemd/voc-ct-pilot-readiness-audit.timer
#     (daily 09:00 IST = 03:30 UTC)
#   - launchd plist  ops/launchd/in.NorthstarOps.voc-ct.pilot-readiness-audit.plist
#     (parity for macOS dev; service body identical)

set -uo pipefail

# ─────────────────────────────────────────────────────────────────────────────
# Argument parsing
# ─────────────────────────────────────────────────────────────────────────────
VERBOSE=0
PSQL_OVERRIDE=""
SECTION_FILTER=""
SSH_HOST="${PILOT_READINESS_SSH_HOST:-ops_host}"

while [[ $# -gt 0 ]]; do
    case "$1" in
        --verbose|-v) VERBOSE=1; shift ;;
        --psql) PSQL_OVERRIDE="$2"; shift 2 ;;
        --section) SECTION_FILTER="$2"; shift 2 ;;
        --ssh-host) SSH_HOST="$2"; shift 2 ;;
        -h|--help)
            sed -n '2,30p' "$0" | sed 's/^# \{0,1\}//'
            exit 0
            ;;
        *) echo "[pilot-readiness-audit] unknown arg: $1" >&2; exit 2 ;;
    esac
done

# ─────────────────────────────────────────────────────────────────────────────
# Tally + emit helpers
# ─────────────────────────────────────────────────────────────────────────────
PASS=0
WARN=0
FAIL=0
RESULTS=()      # full one-line list
DETAILS=()      # parallel-indexed verbose detail
CURRENT_SECTION=""

emit_pass() {
    PASS=$((PASS + 1))
    local check="$1"; local msg="$2"
    RESULTS+=("[PASS] [${CURRENT_SECTION}] ${check} — ${msg}")
    DETAILS+=("")
}
emit_warn() {
    WARN=$((WARN + 1))
    local check="$1"; local msg="$2"; local detail="${3:-}"
    RESULTS+=("[WARN] [${CURRENT_SECTION}] ${check} — ${msg}")
    DETAILS+=("${detail}")
}
emit_fail() {
    FAIL=$((FAIL + 1))
    local check="$1"; local msg="$2"; local detail="${3:-}"
    RESULTS+=("[FAIL] [${CURRENT_SECTION}] ${check} — ${msg}")
    DETAILS+=("${detail}")
}

# Print current results (called at end + on Ctrl-C trap)
print_summary() {
    echo ""
    echo "─────────────────────────────────────────────────────────────────────"
    echo "Pilot-Readiness Audit Results"
    echo "─────────────────────────────────────────────────────────────────────"
    local i=0
    for r in "${RESULTS[@]}"; do
        echo "${r}"
        if [[ $VERBOSE -eq 1 && -n "${DETAILS[$i]:-}" ]]; then
            echo "       ↳ ${DETAILS[$i]}" | sed 's/\\n/\n         ↳ /g'
        fi
        i=$((i + 1))
    done
    echo "─────────────────────────────────────────────────────────────────────"
    echo "SUMMARY:  PASS=${PASS}  WARN=${WARN}  FAIL=${FAIL}"
    if [[ $FAIL -eq 0 ]]; then
        echo "STATUS:   GREEN — pilot-launch readiness met (WARN items tracked but not blocking)"
    else
        echo "STATUS:   RED   — ${FAIL} blocker(s); do not launch pilot"
    fi
    echo "─────────────────────────────────────────────────────────────────────"
}

trap 'print_summary; exit 2' INT TERM

# ─────────────────────────────────────────────────────────────────────────────
# psql resolver (mirrors ops/data-quality-check.sh logic)
# ─────────────────────────────────────────────────────────────────────────────
if [[ -n "${PSQL_OVERRIDE}" ]]; then
    PSQL="${PSQL_OVERRIDE}"
elif [[ -n "${PILOT_READINESS_PSQL_CMD:-}" ]]; then
    PSQL="${PILOT_READINESS_PSQL_CMD}"
elif [[ -n "${DATABASE_URL:-}" ]]; then
    PSQL="psql ${DATABASE_URL}"
elif command -v ssh >/dev/null 2>&1 && ssh -o BatchMode=yes -o ConnectTimeout=5 "${SSH_HOST}" 'echo ok' >/dev/null 2>&1; then
    PSQL="ssh ${SSH_HOST} docker exec voc-ct-db psql -U voc_ct_admin -d voc_control_tower"
elif command -v docker >/dev/null 2>&1 && docker ps --format '{{.Names}}' 2>/dev/null | grep -q '^voc-ct-db$'; then
    PSQL="docker exec voc-ct-db psql -U voc_ct_admin -d voc_control_tower"
else
    echo "[pilot-readiness-audit] no psql access (set PILOT_READINESS_PSQL_CMD or DATABASE_URL, or ensure ssh ${SSH_HOST} works)" >&2
    exit 2
fi

# ssh helper — used by service/timer/frontend checks that must run on the VPS.
# Falls back to local exec if SSH_HOST=local.
remote() {
    if [[ "${SSH_HOST}" == "local" ]]; then
        bash -c "$1"
    else
        ssh -o BatchMode=yes -o ConnectTimeout=10 "${SSH_HOST}" "$1"
    fi
}

# psql scalar — returns one value or "ERROR:<stderr>" on failure.
psql_scalar() {
    local sql="$1"
    local out
    # shellcheck disable=SC2086
    out="$(${PSQL} -At -c "${sql}" 2>&1)"
    if [[ $? -ne 0 || "${out}" == *ERROR:* ]]; then
        echo "ERROR:${out}"
        return
    fi
    echo "${out}"
}

# Section-filter helper.
section() {
    CURRENT_SECTION="$1"
    if [[ -n "${SECTION_FILTER}" && "${SECTION_FILTER}" != "${CURRENT_SECTION}" ]]; then
        return 1
    fi
    return 0
}

# ─────────────────────────────────────────────────────────────────────────────
# Section 1 — DATA
# ─────────────────────────────────────────────────────────────────────────────
section "data" && {
    # FieldSpecialist master row count
    out="$(psql_scalar "SELECT COUNT(*) FROM specialist.master")"
    if [[ "${out}" == ERROR:* ]]; then
        emit_fail "data.specialist_total" "psql query failed" "${out}"
    elif [[ "${out}" -ge 3000 ]]; then
        emit_pass "data.specialist_total" "${out} FieldSpecialist (≥3000 expected)"
    else
        emit_warn "data.specialist_total" "${out} FieldSpecialist (<3000 unusual)" "expected ≥3000 post-Mple sync"
    fi

    # Active FieldSpecialist count (status='active' AND is_deleted=FALSE — canonical filter)
    out="$(psql_scalar "SELECT COUNT(*) FROM specialist.master WHERE status='active' AND is_deleted=FALSE")"
    if [[ "${out}" == ERROR:* ]]; then
        emit_fail "data.specialist_active" "psql query failed" "${out}"
    elif [[ "${out}" -ge 1000 && "${out}" -le 1500 ]]; then
        emit_pass "data.specialist_active" "${out} active FieldSpecialist (1000-1500 expected band)"
    else
        emit_warn "data.specialist_active" "${out} active FieldSpecialist (outside 1000-1500 band)" "verify Mple HR sync timer healthy"
    fi

    # voc_complaints.case row count
    out="$(psql_scalar "SELECT COUNT(*) FROM voc_complaints.\"case\"")"
    if [[ "${out}" == ERROR:* ]]; then
        emit_fail "data.voc_cases_total" "psql query failed" "${out}"
    elif [[ "${out}" -ge 12000 ]]; then
        emit_pass "data.voc_cases_total" "${out} VOC cases (≥12000 expected post-backfill)"
    else
        emit_warn "data.voc_cases_total" "${out} VOC cases (<12000 unusual)" "M16 backfill landed 12,659 rows on 2026-05-14"
    fi

    # NPS callback queue depth (active states)
    out="$(psql_scalar "SELECT COUNT(*) FROM nps.callback_queue WHERE status IN ('pending','queued','ready_to_call')")"
    if [[ "${out}" == ERROR:* ]]; then
        emit_fail "data.nps_queue_depth" "psql query failed" "${out}"
    elif [[ "${out}" -lt 5000 ]]; then
        emit_pass "data.nps_queue_depth" "${out} active queue rows (manageable for pilot)"
    elif [[ "${out}" -lt 10000 ]]; then
        emit_warn "data.nps_queue_depth" "${out} active queue rows (large; pilot will burn through slowly)" "consider purge or set high-priority filter"
    else
        emit_fail "data.nps_queue_depth" "${out} active queue rows (>10K — overwhelming)" "must triage before pilot start"
    fi

    # M16 customer_id resolution rate
    out_with="$(psql_scalar "SELECT COUNT(*) FROM voc_complaints.\"case\" WHERE customer_id IS NOT NULL")"
    out_null="$(psql_scalar "SELECT COUNT(*) FROM voc_complaints.\"case\" WHERE customer_id IS NULL")"
    if [[ "${out_with}" == ERROR:* || "${out_null}" == ERROR:* ]]; then
        emit_fail "data.m16_customer_resolution" "psql query failed" "${out_with} / ${out_null}"
    else
        # Pre-2022 legacy NULL ≤ 11500 is the documented carryover (Item §10).
        if [[ "${out_null}" -le 11500 && "${out_with}" -ge 1500 ]]; then
            emit_pass "data.m16_customer_resolution" "${out_with} resolved / ${out_null} legacy-NULL (within tolerated band)"
        elif [[ "${out_with}" -lt 1500 ]]; then
            emit_fail "data.m16_customer_resolution" "only ${out_with} resolved — aggregator may be failing" "check voc_complaints_aggregator.py + Snowflake order_patient join"
        else
            emit_warn "data.m16_customer_resolution" "${out_null} NULLs (above 11500 carryover band)" "investigate aggregator INSERT path"
        fi
    fi

    # CDR backfill completion
    out_tx="$(psql_scalar "SELECT COUNT(*) FROM cdr.call_transcript")"
    out_sum="$(psql_scalar "SELECT COUNT(*) FROM cdr.call_summary_llm")"
    if [[ "${out_tx}" == ERROR:* || "${out_sum}" == ERROR:* ]]; then
        emit_fail "data.cdr_backfill" "psql query failed" "${out_tx} / ${out_sum}"
    else
        # 3727-call canonical target per resume-state
        if [[ "${out_tx}" -ge 3000 && "${out_sum}" -ge 2500 ]]; then
            emit_pass "data.cdr_backfill" "${out_tx} transcripts / ${out_sum} summaries (≥80% of 3727 target)"
        elif [[ "${out_tx}" -ge 1000 ]]; then
            emit_warn "data.cdr_backfill" "${out_tx} transcripts / ${out_sum} summaries (backfill in progress)" "voc-ct-cdr-stt-backfill2 should be running"
        else
            emit_warn "data.cdr_backfill" "${out_tx} transcripts / ${out_sum} summaries (<1000 — backfill stalled?)" "check docker logs voc-ct-cdr-stt-backfill2"
        fi
    fi

    # Photo coverage stat (acceptable carryover)
    out_present="$(psql_scalar "SELECT COUNT(*) FROM specialist.master WHERE photo_url IS NOT NULL AND photo_url <> ''")"
    out_active="$(psql_scalar "SELECT COUNT(*) FROM specialist.master WHERE status='active' AND is_deleted=FALSE")"
    if [[ "${out_present}" == ERROR:* || "${out_active}" == ERROR:* ]]; then
        emit_fail "data.photo_coverage" "psql query failed" "${out_present} / ${out_active}"
    else
        pct=$(awk -v p="${out_present}" -v t="${out_active}" 'BEGIN { if (t>0) printf "%.1f", 100*p/t; else print "0" }')
        # Coverage is genuinely low. Mark WARN unless < 5% (then FAIL — specialist-360
        # left panel will look broken). Carryover acceptable per checklist §10.
        cmp=$(awk -v p="${pct}" 'BEGIN { print (p < 5) ? "fail" : (p < 30 ? "warn" : "pass") }')
        case "${cmp}" in
            pass) emit_pass "data.photo_coverage" "${out_present}/${out_active} active FieldSpecialist have photos (${pct}%)" ;;
            warn) emit_warn "data.photo_coverage" "${pct}% photo coverage (carryover §10)" "city-by-city photo upload flow pending; pilot launches with gap" ;;
            fail) emit_fail "data.photo_coverage" "${pct}% photo coverage (<5%)" "specialist-360 page will render empty for most rows" ;;
        esac
    fi
}

# ─────────────────────────────────────────────────────────────────────────────
# Section 2 — SERVICES HEALTH
# ─────────────────────────────────────────────────────────────────────────────
section "services" && {
    # Count voc-ct containers running. Tolerate:
    #   - "Up" status (any age) for transient workers without healthchecks (cdr-stt-backfill*, smoke*)
    #   - "(healthy)" status for HTTP services with healthchecks
    # Fail only on "Restarting", "Exited", "Dead", "unhealthy", "Created".
    container_state="$(remote 'docker ps --format "{{.Names}}|{{.Status}}" | grep -E "^voc-ct-"')"
    if [[ -z "${container_state}" ]]; then
        emit_fail "services.container_count" "no voc-ct-* containers running" "ssh ${SSH_HOST} docker ps may have failed"
    else
        total=$(echo "${container_state}" | wc -l | tr -d ' ')
        # Bad = explicit unhealthy / restarting / exited / dead / created (not running)
        bad="$(echo "${container_state}" | grep -E "(unhealthy|Restarting|Exited|Dead|Created)" || true)"
        bad_count=$(if [[ -n "${bad}" ]]; then echo "${bad}" | wc -l | tr -d ' '; else echo 0; fi)
        if [[ "${total}" -ge 20 && "${bad_count}" -eq 0 ]]; then
            emit_pass "services.container_count" "${total} voc-ct-* containers up (healthy + transient workers)"
        elif [[ "${bad_count}" -gt 0 ]]; then
            emit_fail "services.container_count" "${bad_count} of ${total} containers in bad state" "${bad}"
        else
            emit_warn "services.container_count" "${total} voc-ct-* containers (<20 expected band)" "check expected services list"
        fi
    fi

    # /healthz probe per service (run via VPS localhost — services bind to 127.0.0.1)
    for svc_port in \
        "freshdesk-webhook:8001" \
        "voc-orchestrator:8002" \
        "email-dispatch:8003" \
        "case-summary:8004" \
        "auth-gate:8005" \
        "specialist-360:8006" \
        "coc-catalog:8007" \
        "hub-org:8008" \
        "request-journey:8009" \
        "penalty:8010" \
        "roster:8011" \
        "nps:8012" \
        "customer-360:8013" \
        "TelephonyProvider:8014" \
        "audit:8015" \
        "freshdesk-recent:8016" \
        "social-media:8017" \
        "adhoc:8018" \
        "voc-complaints:8019" \
    ; do
        svc="${svc_port%%:*}"
        port="${svc_port##*:}"
        status="$(remote "curl -s -o /dev/null -w '%{http_code}' --max-time 5 http://127.0.0.1:${port}/healthz 2>/dev/null || echo 000")"
        if [[ "${status}" == "200" ]]; then
            emit_pass "services.healthz.${svc}" "${svc} /healthz → 200"
        else
            emit_fail "services.healthz.${svc}" "${svc} /healthz → ${status} (expected 200)" "service may be down or unreachable on :${port}"
        fi
    done

    # /metrics returns Prometheus exposition format (sample 3 services)
    for svc_port in "voc-orchestrator:8002" "voc-complaints:8019" "freshdesk-webhook:8001"; do
        svc="${svc_port%%:*}"
        port="${svc_port##*:}"
        body_head="$(remote "curl -s --max-time 5 http://127.0.0.1:${port}/metrics 2>/dev/null | head -3")"
        if echo "${body_head}" | grep -q "^# HELP"; then
            emit_pass "services.metrics.${svc}" "${svc} /metrics returns Prometheus format"
        else
            emit_fail "services.metrics.${svc}" "${svc} /metrics not Prometheus format" "got: ${body_head:0:120}"
        fi
    done

    # auth-gate Google SSO presence (302 to login on / )
    status="$(remote "{ curl -s -o /dev/null -w '%{http_code}' --max-time 5 https://app.example.org/dashboard/v2/ 2>/dev/null || echo 000; }")"
    if [[ "${status}" == "302" || "${status}" == "401" || "${status}" == "403" ]]; then
        emit_pass "services.auth_gate" "app.example.org/dashboard/v2/ returns ${status} (auth-gated)"
    elif [[ "${status}" == "200" ]]; then
        emit_fail "services.auth_gate" "app.example.org/dashboard/v2/ returns 200 unauthenticated (auth-gate broken)" "PII exposure risk"
    else
        emit_fail "services.auth_gate" "app.example.org/dashboard/v2/ returns ${status} (expected 302)" "nginx-proxy or auth-gate down"
    fi

    # nginx-proxy container
    nginx_state="$(remote 'docker ps --format "{{.Status}}" --filter name=^nginx-proxy$' 2>&1)"
    if echo "${nginx_state}" | grep -q "Up "; then
        emit_pass "services.nginx_proxy" "nginx-proxy container up: ${nginx_state}"
    else
        emit_fail "services.nginx_proxy" "nginx-proxy not running" "${nginx_state}"
    fi
}

# ─────────────────────────────────────────────────────────────────────────────
# Section 3 — PIPELINES (systemd timers)
# ─────────────────────────────────────────────────────────────────────────────
section "pipelines" && {
    # Inventory + active count
    active_timers="$(remote 'systemctl list-timers --all 2>&1 | grep voc-ct- | wc -l' | tr -d ' ')"
    if [[ "${active_timers}" -ge 40 ]]; then
        emit_pass "pipelines.timer_count" "${active_timers} voc-ct-* systemd timers registered"
    elif [[ "${active_timers}" -ge 9 ]]; then
        emit_warn "pipelines.timer_count" "${active_timers} timers (<40 — fewer than expected)" "compare ops/systemd/*.timer file count"
    else
        emit_fail "pipelines.timer_count" "${active_timers} timers (<9 critical)" "systemd timers not loaded"
    fi

    # Spot-check critical timers each fired within their expected window.
    # Rule: last_fire ≤ 3 × interval. We approximate by checking last-fire is recent.
    # Timer name → max-age-in-hours pairs.
    declare -a TIMER_CHECKS=(
        "voc-ct-pipeline-sweeper:1"
        "voc-ct-nps-callback:2"
        "voc-ct-freshdesk-voc-ingestor:1"
        "voc-ct-voc-complaints-refresh:1"
        "voc-ct-voc-summary:1"
        "voc-ct-data-quality:48"
        "voc-ct-m20-routing:1"
        "voc-ct-voc-category-classify:2"
        "voc-ct-specialist-360-mple-sync:48"
        "voc-ct-academy-daily-digest:30"
        "voc-ct-academy-digest:192"
        "voc-ct-academy-monthly-release:840"
        "voc-ct-academy-profile-link:1"
    )
    for tc in "${TIMER_CHECKS[@]}"; do
        timer="${tc%%:*}"
        max_h="${tc##*:}"
        # Parse "Sat 2026-05-16 13:44:39 UTC" out of `systemctl list-timers`
        last_line="$(remote "systemctl list-timers --all 2>&1 | grep -E '${timer}\.timer'")"
        if [[ -z "${last_line}" ]]; then
            emit_fail "pipelines.timer.${timer}" "${timer}.timer not registered" "ops/systemd/ may need re-deploy"
            continue
        fi
        # Extract "X ago" string by matching the pattern in the full line.
        # Real format: "... 3min 15s ago voc-ct-..."  or "... 1h 23min ago voc-ct-..."
        # Or "- voc-ct-..." when timer never fired (LAST field is "-")
        last_str="$(echo "${last_line}" | grep -oE '[0-9]+(h|day|days|week|weeks|min|s|month|months|year|years)( [0-9]+(h|day|days|week|weeks|min|s))? ago')"
        if [[ -z "${last_str}" ]]; then
            # Check for never-fired sentinel "-"
            if echo "${last_line}" | grep -qE ' - +voc-ct-'; then
                emit_warn "pipelines.timer.${timer}" "${timer} never fired" "may not have triggered yet (long-cycle timer)"
            else
                emit_warn "pipelines.timer.${timer}" "${timer} last-fire timestamp unparseable" "${last_line}"
            fi
            continue
        fi
        # Convert "1h 23min ago" / "4min 44s ago" / "2 days ago" to minutes
        mins="$(echo "${last_str}" | awk '{
            total=0
            for(i=1;i<=NF;i++){
                t=$i
                if(t ~ /^[0-9]+h$/){ gsub("h","",t); total+=t*60 }
                else if(t ~ /^[0-9]+min$/){ gsub("min","",t); total+=t }
                else if(t ~ /^[0-9]+s$/){ gsub("s","",t); total+=int(t/60) }
                else if(t ~ /^[0-9]+(day|days)$/){ gsub("[a-z]+","",t); total+=t*1440 }
                else if(t ~ /^[0-9]+(week|weeks)$/){ gsub("[a-z]+","",t); total+=t*10080 }
                else if(t ~ /^[0-9]+(month|months)$/){ gsub("[a-z]+","",t); total+=t*43200 }
            }
            print total+0
        }')"
        max_m=$((max_h * 60))
        if [[ "${mins}" -le "${max_m}" ]]; then
            emit_pass "pipelines.timer.${timer}" "${timer} last fired ${last_str} (≤${max_h}h)"
        elif [[ "${mins}" -le $((max_m * 3)) ]]; then
            emit_warn "pipelines.timer.${timer}" "${timer} last fired ${last_str} (>${max_h}h; within 3×)" "drift acceptable; track"
        else
            emit_fail "pipelines.timer.${timer}" "${timer} stale: last fired ${last_str} (>3×${max_h}h)" "timer may be inactive — check systemctl status"
        fi
    done

    # CDR backfill worker progress (mid-flight is OK; deadlock is not)
    backfill_log="$(remote 'docker logs voc-ct-cdr-stt-backfill2 --tail 5 2>&1 | tail -3 || true')"
    if [[ -z "${backfill_log}" ]]; then
        emit_warn "pipelines.cdr_backfill" "voc-ct-cdr-stt-backfill2 container not running (backfill complete or stopped)" "manual: docker ps -a | grep cdr-stt"
    elif echo "${backfill_log}" | grep -qi "ERROR\|FATAL\|deadlock"; then
        emit_fail "pipelines.cdr_backfill" "CDR backfill worker has errors" "${backfill_log}"
    else
        emit_pass "pipelines.cdr_backfill" "CDR backfill worker progressing (no errors in tail-5)"
    fi

    # case_summary_worker producing summaries (last 24h, workbench.case_summary)
    out="$(psql_scalar "SELECT COUNT(*) FROM workbench.case_summary WHERE edited_at > NOW() - INTERVAL '24 hours'")"
    if [[ "${out}" == ERROR:* ]]; then
        emit_warn "pipelines.case_summary_worker" "workbench.case_summary query failed" "${out}"
    elif [[ "${out}" -ge 1 ]]; then
        emit_pass "pipelines.case_summary_worker" "${out} new case summaries in last 24h"
    else
        emit_warn "pipelines.case_summary_worker" "0 new case summaries in 24h" "may be calm period; verify voc-ct-voc-summary.timer healthy"
    fi

    # pattern_detect running (last-fire timer already checked; check log freshness)
    pd_log="$(remote 'journalctl -u voc-ct-pattern-detect.service -n 1 --no-pager 2>&1 | head -3 || true')"
    if [[ -n "${pd_log}" ]]; then
        emit_pass "pipelines.pattern_detect" "pattern_detect service log accessible"
    else
        emit_warn "pipelines.pattern_detect" "pattern_detect service log empty" "may not have fired yet today"
    fi
}

# ─────────────────────────────────────────────────────────────────────────────
# Section 4 — AUDIT / DPDPA
# ─────────────────────────────────────────────────────────────────────────────
section "audit_dpdpa" && {
    # audit.pii_access growing
    out="$(psql_scalar "SELECT COUNT(*) FROM audit.pii_access WHERE accessed_at > NOW() - INTERVAL '24 hours'")"
    if [[ "${out}" == ERROR:* ]]; then
        emit_fail "audit.pii_access_24h" "audit.pii_access query failed" "${out}"
    elif [[ "${out}" -ge 100 ]]; then
        emit_pass "audit.pii_access_24h" "${out} pii_access rows in last 24h (dual-sink working)"
    elif [[ "${out}" -ge 10 ]]; then
        emit_warn "audit.pii_access_24h" "${out} pii_access rows (low; may be calm)" "verify reveals happening on /v1/voc/case/*/call-attempts"
    else
        emit_fail "audit.pii_access_24h" "${out} pii_access rows in 24h" "audit pipeline likely broken — DPDPA risk"
    fi

    # rbac.access_log growing (sibling dual-sink — added in audit synthesis)
    out="$(psql_scalar "SELECT COUNT(*) FROM rbac.access_log WHERE access_ts > NOW() - INTERVAL '24 hours'")"
    if [[ "${out}" == ERROR:* ]]; then
        emit_warn "audit.rbac_access_log" "rbac.access_log query failed (table may not exist on legacy services)" "${out}"
    elif [[ "${out}" -ge 1 ]]; then
        emit_pass "audit.rbac_access_log" "${out} rbac.access_log rows in 24h"
    else
        emit_warn "audit.rbac_access_log" "0 rbac.access_log rows in 24h" "may indicate sibling-route audit gap (P1)"
    fi

    # M15 image-paste blocked (env flag check)
    env_val="$(remote 'grep "M15_BLOCK_IMAGE_PII" /opt/voc-control-tower/.env 2>/dev/null | head -1' 2>&1)"
    if [[ -z "${env_val}" ]]; then
        # default is "1" = block, per llm_extractor.py docstring
        emit_warn "audit.m15_image_block" "M15_BLOCK_IMAGE_PII not in .env (using default=1 = block)" "explicit setting recommended for pilot"
    elif echo "${env_val}" | grep -qE "M15_BLOCK_IMAGE_PII\s*=\s*1"; then
        emit_pass "audit.m15_image_block" "M15_BLOCK_IMAGE_PII=1 (image-paste blocked)"
    elif echo "${env_val}" | grep -qE "M15_BLOCK_IMAGE_PII\s*=\s*0"; then
        emit_fail "audit.m15_image_block" "M15_BLOCK_IMAGE_PII=0 (image-paste ALLOWED — DPDPA gap)" "${env_val}"
    else
        emit_warn "audit.m15_image_block" "M15_BLOCK_IMAGE_PII value unclear" "${env_val}"
    fi

    # Existence of mask coverage lint as a substrate — count violations
    if [[ -f ops/lint-pii-mask-coverage.sh ]]; then
        viol_count="$(bash ops/lint-pii-mask-coverage.sh 2>&1 | grep -cE '^\[FAIL\]' || true)"
        if [[ "${viol_count}" -lt 5 ]]; then
            emit_pass "audit.pii_mask_lint" "lint-pii-mask-coverage.sh: ${viol_count} violations (<5 ok)"
        elif [[ "${viol_count}" -lt 100 ]]; then
            emit_warn "audit.pii_mask_lint" "lint-pii-mask-coverage.sh: ${viol_count} violations (mostly false-positives per audit §5)" "needs lint-awk amendment per pre-M22 commitment #5"
        else
            emit_fail "audit.pii_mask_lint" "${viol_count} mask-coverage violations (>100)" "investigate"
        fi
    else
        emit_warn "audit.pii_mask_lint" "ops/lint-pii-mask-coverage.sh not found" "expected G-guard from 2026-05-15 audit"
    fi

    # P0 carryover surface: routes_full / queue / search / base dual-sink
    # Verify routes_call_attempts contains both audit.pii_access AND rbac.access_log writes (sibling-DNA fix).
    if [[ -f src/services/voc_complaints_api/routes_call_attempts.py ]]; then
        if grep -q "log_access\|pii_access" src/services/voc_complaints_api/routes_call_attempts.py; then
            emit_pass "audit.routes_call_attempts_dual_sink" "routes_call_attempts has audit-write call"
        else
            emit_fail "audit.routes_call_attempts_dual_sink" "routes_call_attempts missing audit-write" "DPDPA gap on /call-attempts reads"
        fi
    else
        emit_warn "audit.routes_call_attempts_dual_sink" "src/services/voc_complaints_api/routes_call_attempts.py not found" "skipped"
    fi
}

# ─────────────────────────────────────────────────────────────────────────────
# Section 5 — FRONTEND
# ─────────────────────────────────────────────────────────────────────────────
section "frontend" && {
    # /dashboard/v2/ returns 302→auth
    status="$(remote "{ curl -s -o /dev/null -w '%{http_code}' --max-time 5 https://app.example.org/dashboard/v2/ 2>/dev/null || echo 000; }")"
    if [[ "${status}" == "302" ]]; then
        emit_pass "frontend.dashboard_v2_auth_gate" "app.example.org/dashboard/v2/ → 302 (auth-gated)"
    elif [[ "${status}" == "200" ]]; then
        emit_fail "frontend.dashboard_v2_auth_gate" "/dashboard/v2/ → 200 unauthenticated (auth-gate broken)"
    else
        emit_fail "frontend.dashboard_v2_auth_gate" "/dashboard/v2/ → ${status}" "expected 302; nginx or auth-gate down"
    fi

    # /healthz returns 200 (HTTPS top-level)
    status="$(remote "curl -s -o /dev/null -w '%{http_code}' --max-time 5 https://app.example.org/healthz 2>/dev/null || echo 000")"
    if [[ "${status}" == "200" ]]; then
        emit_pass "frontend.healthz" "app.example.org/healthz → 200"
    else
        emit_fail "frontend.healthz" "app.example.org/healthz → ${status}" "nginx not responding"
    fi

    # /specialist-360/ left-panel renders (302→auth, since SSO-gated)
    status="$(remote "{ curl -s -o /dev/null -w '%{http_code}' --max-time 5 https://app.example.org/specialist-360/ 2>/dev/null || echo 000; }")"
    if [[ "${status}" == "302" || "${status}" == "200" ]]; then
        emit_pass "frontend.specialist_360_route" "app.example.org/specialist-360/ → ${status}"
    else
        emit_warn "frontend.specialist_360_route" "/specialist-360/ → ${status}" "verify nginx upstream"
    fi

    # Photo coverage warning for specialist-360 surface
    photos_pct="$(psql_scalar "SELECT ROUND(100.0 * COUNT(*) FILTER (WHERE photo_url IS NOT NULL AND photo_url <> '') / GREATEST(COUNT(*) FILTER (WHERE status='active' AND is_deleted=FALSE), 1), 1) FROM specialist.master")"
    if [[ "${photos_pct}" == ERROR:* ]]; then
        emit_warn "frontend.specialist_360_photo_pct" "photo coverage query failed" "${photos_pct}"
    else
        # Just informational pulled into Section 5 for the frontend view
        cmp=$(awk -v p="${photos_pct}" 'BEGIN { print (p < 15) ? "warn" : "pass" }')
        case "${cmp}" in
            pass) emit_pass "frontend.specialist_360_photo_pct" "${photos_pct}% active FieldSpecialist have photos" ;;
            warn) emit_warn "frontend.specialist_360_photo_pct" "${photos_pct}% photo coverage" "left-panel placeholder visible for 85%+ of rows" ;;
        esac
    fi
}

# ─────────────────────────────────────────────────────────────────────────────
# Section 6 — WORKFLOW
# ─────────────────────────────────────────────────────────────────────────────
section "workflow" && {
    # /finalize-verdict endpoint responds (401 expected without auth header — proves it's wired)
    status="$(remote "curl -s -o /dev/null -w '%{http_code}' --max-time 5 -X POST http://127.0.0.1:8019/v1/voc/case/18780/finalize-verdict 2>/dev/null || echo 000")"
    if [[ "${status}" == "401" || "${status}" == "403" || "${status}" == "422" ]]; then
        emit_pass "workflow.finalize_verdict" "/finalize-verdict → ${status} (auth/validation gate working)"
    elif [[ "${status}" == "404" ]]; then
        emit_fail "workflow.finalize_verdict" "/finalize-verdict → 404 (route missing)" "voc-complaints-api may not have shipped this endpoint"
    elif [[ "${status}" == "500" ]]; then
        emit_fail "workflow.finalize_verdict" "/finalize-verdict → 500 (handler broken)"
    else
        emit_warn "workflow.finalize_verdict" "/finalize-verdict → ${status} (unexpected)" "expected 401/403/422"
    fi

    # sheet_write_queue accepts pending_capa rows (schema check)
    out="$(psql_scalar "SELECT COUNT(*) FROM voc_complaints.sheet_write_queue WHERE target_tab='pending_capa'")"
    if [[ "${out}" == ERROR:* ]]; then
        emit_fail "workflow.sheet_queue_pending_capa" "sheet_write_queue.target_tab='pending_capa' query failed" "${out}"
    else
        # Existence of CHECK constraint already proves schema; row count informational
        constraint_ok="$(psql_scalar "SELECT COUNT(*) FROM information_schema.check_constraints WHERE constraint_name='sheet_write_queue_target_tab_check'")"
        if [[ "${constraint_ok}" -ge 1 ]]; then
            emit_pass "workflow.sheet_queue_pending_capa" "sheet_write_queue accepts pending_capa (${out} rows present)"
        else
            emit_fail "workflow.sheet_queue_pending_capa" "sheet_write_queue CHECK constraint missing" "schema mig 102 may not have applied"
        fi
    fi

    # flush-sheet-queue worker timer present
    timer_line="$(remote "systemctl list-timers --all 2>&1 | grep -E 'voc-ct-voc-complaints-sheet-flush\.timer'")"
    if [[ -n "${timer_line}" ]]; then
        emit_pass "workflow.sheet_flush_worker" "voc-ct-voc-complaints-sheet-flush.timer registered"
    else
        emit_fail "workflow.sheet_flush_worker" "voc-ct-voc-complaints-sheet-flush.timer NOT in list-timers" "worker not scheduled — pending_capa rows will queue indefinitely"
    fi

    # Backlog size for sheet_write_queue (worker drains it)
    out="$(psql_scalar "SELECT COUNT(*) FROM voc_complaints.sheet_write_queue WHERE appended_at IS NULL")"
    if [[ "${out}" == ERROR:* ]]; then
        emit_warn "workflow.sheet_queue_backlog" "query failed" "${out}"
    elif [[ "${out}" -le 100 ]]; then
        emit_pass "workflow.sheet_queue_backlog" "${out} sheet_write_queue rows pending (≤100 healthy)"
    elif [[ "${out}" -le 500 ]]; then
        emit_warn "workflow.sheet_queue_backlog" "${out} pending (>100; worker may be slow)" "check voc-ct-voc-complaints-sheet-flush.timer last fire"
    else
        emit_fail "workflow.sheet_queue_backlog" "${out} pending (>500; worker stalled)" "investigate worker errors"
    fi
}

# ─────────────────────────────────────────────────────────────────────────────
# Section 7 — CI
# ─────────────────────────────────────────────────────────────────────────────
section "ci" && {
    # data-quality-check.sh runs and reports manageable failure count
    if [[ -x ops/data-quality-check.sh ]]; then
        dq_summary="$(bash ops/data-quality-check.sh --warn-only 2>&1 | tail -5)"
        dq_total="$(echo "${dq_summary}" | grep -E 'invariants run' | grep -oE '[0-9]+' || echo 0)"
        dq_fail="$(echo "${dq_summary}" | grep -E 'invariants fail' | grep -oE '[0-9]+' || echo 0)"
        if [[ "${dq_total}" -ge 100 && "${dq_fail}" -le 5 ]]; then
            emit_pass "ci.data_quality" "data-quality-check.sh: ${dq_fail}/${dq_total} fail (≤5 carryovers)"
        elif [[ "${dq_fail}" -le 10 ]]; then
            emit_warn "ci.data_quality" "data-quality-check.sh: ${dq_fail}/${dq_total} fail (5-10)" "investigate FAILs in detail"
        else
            emit_fail "ci.data_quality" "data-quality-check.sh: ${dq_fail}/${dq_total} fail (>10)" "data invariants regressed"
        fi
    else
        emit_fail "ci.data_quality" "ops/data-quality-check.sh missing or not executable"
    fi

    # CI green check via gh CLI (best-effort; ok if gh not available locally)
    if command -v gh >/dev/null 2>&1; then
        last_ci="$(gh run list --branch main --limit 1 --json conclusion --jq '.[0].conclusion' 2>&1 || echo "unknown")"
        case "${last_ci}" in
            success) emit_pass "ci.github_actions" "last main-branch CI run: success" ;;
            failure) emit_fail "ci.github_actions" "last main-branch CI run: failure" "gh run list --branch main --limit 1 for details" ;;
            ""|null|unknown) emit_warn "ci.github_actions" "last CI run status unknown (gh CLI may not be authenticated)" "${last_ci}" ;;
            *) emit_warn "ci.github_actions" "last main CI run: ${last_ci}" ;;
        esac
    else
        emit_warn "ci.github_actions" "gh CLI not installed locally" "verify via https://github.com/.../actions"
    fi
}

# ─────────────────────────────────────────────────────────────────────────────
# Section 8 — SUBSTRATE
# ─────────────────────────────────────────────────────────────────────────────
section "substrate" && {
    # Migration ledger has 076-102 entries (M16 + audit + recent gate)
    expected_migs=("076_voc_complaints_init" "078_voc_complaints_case_tat_v" "088_m20_stakeholder_routing" "098_voc_freshdesk_recent_customer_360_column_grant" "099_voc_orchestrator_customer_360_column_grant" "102_pending_capa_sheet_handoff")
    missing=()
    for mig in "${expected_migs[@]}"; do
        out="$(psql_scalar "SELECT 1 FROM migrations.applied WHERE name='${mig}'")"
        if [[ "${out}" != "1" ]]; then
            missing+=("${mig}")
        fi
    done
    if [[ "${#missing[@]}" -eq 0 ]]; then
        emit_pass "substrate.migration_ledger" "all canonical migs 076..102 present in migrations.applied"
    else
        emit_fail "substrate.migration_ledger" "missing migrations: ${missing[*]}" "run bash ops/migrate.sh"
    fi

    # ops/lint-pg-conn-substrate.sh passes (Wave B Round 2 canon)
    if [[ -x ops/lint-pg-conn-substrate.sh ]]; then
        if bash ops/lint-pg-conn-substrate.sh >/dev/null 2>&1; then
            emit_pass "substrate.pg_conn_lint" "ops/lint-pg-conn-substrate.sh passes"
        else
            viol="$(bash ops/lint-pg-conn-substrate.sh 2>&1 | grep -cE '^[A-Z]+|violation' || true)"
            emit_warn "substrate.pg_conn_lint" "ops/lint-pg-conn-substrate.sh fails (${viol} lines)" "expected — 27 bespoke helpers carryover per audit §P1.9"
        fi
    else
        emit_warn "substrate.pg_conn_lint" "ops/lint-pg-conn-substrate.sh not executable" "expected G-guard"
    fi

    # No bespoke psycopg2.connect outside src/lib/
    bespoke_count="$(grep -rn "psycopg2\.connect\|psycopg\.connect" src/ 2>/dev/null | grep -v "src/lib/" | grep -v "src/shared/db.py" | wc -l | tr -d ' ')"
    if [[ "${bespoke_count}" -eq 0 ]]; then
        emit_pass "substrate.pg_conn_centralized" "no bespoke psycopg.connect outside src/lib + src/shared/db.py"
    elif [[ "${bespoke_count}" -le 30 ]]; then
        emit_warn "substrate.pg_conn_centralized" "${bespoke_count} bespoke psycopg.connect call sites (carryover P1.9)" "sync_db.py extraction pending"
    else
        emit_fail "substrate.pg_conn_centralized" "${bespoke_count} bespoke connect calls (substantial regression)" "Wave B Round 2 canon violated"
    fi

    # phone_e164 shared lib present (substrate move 2026-05-16)
    if [[ -f src/lib/phone_e164.py ]]; then
        emit_pass "substrate.phone_e164_lib" "src/lib/phone_e164.py shared lib present (first cross-process lib)"
    else
        emit_fail "substrate.phone_e164_lib" "src/lib/phone_e164.py missing" "substrate canon violated"
    fi
}

# ─────────────────────────────────────────────────────────────────────────────
# Section 9 — DOCUMENTATION
# ─────────────────────────────────────────────────────────────────────────────
section "documentation" && {
    # PILOT-LAUNCH-CHECKLIST.md present
    if [[ -f docs/PILOT-LAUNCH-CHECKLIST.md ]]; then
        emit_pass "docs.pilot_checklist" "docs/PILOT-LAUNCH-CHECKLIST.md present"
    else
        emit_fail "docs.pilot_checklist" "docs/PILOT-LAUNCH-CHECKLIST.md MISSING" "expected the human-walkthrough checklist"
    fi

    # Deploy procedure documented
    if [[ -f ops/deploy.sh ]]; then
        emit_pass "docs.deploy_runbook" "ops/deploy.sh present (deploy procedure)"
    else
        emit_fail "docs.deploy_runbook" "ops/deploy.sh missing"
    fi

    # Migration procedure
    if [[ -f ops/migrate.sh ]]; then
        emit_pass "docs.migrate_runbook" "ops/migrate.sh present (migration procedure)"
    else
        emit_fail "docs.migrate_runbook" "ops/migrate.sh missing"
    fi

    # Smoke/verify procedure
    if [[ -f ops/verify.sh ]]; then
        emit_pass "docs.verify_runbook" "ops/verify.sh present (post-deploy smoke)"
    else
        emit_fail "docs.verify_runbook" "ops/verify.sh missing"
    fi

    # Recent audit synthesis
    if ls docs/audits/voc-control-tower-audit-*.md >/dev/null 2>&1; then
        latest="$(ls -t docs/audits/voc-control-tower-audit-*.md | head -1)"
        emit_pass "docs.audit_synthesis" "latest audit synthesis: ${latest}"
    else
        emit_warn "docs.audit_synthesis" "no docs/audits/voc-control-tower-audit-*.md found" "8-axis-audit should produce these"
    fi

    # Rollback procedure: down-migrations present for recent migs?
    down_mig_count="$(ls db/migrations/*.down.sql 2>/dev/null | wc -l | tr -d ' ')"
    if [[ "${down_mig_count}" -ge 30 ]]; then
        emit_pass "docs.rollback_down_migs" "${down_mig_count} *.down.sql files present (rollback path available)"
    elif [[ "${down_mig_count}" -ge 10 ]]; then
        emit_warn "docs.rollback_down_migs" "${down_mig_count} down-migrations (gaps in rollback coverage)" "add for un-covered recent migs"
    else
        emit_fail "docs.rollback_down_migs" "${down_mig_count} down-migrations (<10)" "rollback path mostly missing"
    fi

    # Photo proxy / fallback documented somewhere
    if grep -rln "photo_url\|photo_proxy\|photo.*fallback" docs/ 2>/dev/null | head -1 >/dev/null; then
        emit_pass "docs.photo_runbook" "photo handling referenced in docs/"
    else
        emit_warn "docs.photo_runbook" "no photo proxy/fallback notes in docs/" "city-by-city photo upload flow needs runbook before pilot"
    fi
}

# ─────────────────────────────────────────────────────────────────────────────
# Section 10 — KNOWN CARRYOVERS (acceptable to launch with — log only)
# ─────────────────────────────────────────────────────────────────────────────
section "carryovers" && {
    # 297 emp_id=0 legacy
    out="$(psql_scalar "SELECT COUNT(*) FROM specialist.master WHERE emp_id = '0' OR emp_id IS NULL")"
    if [[ "${out}" == ERROR:* ]]; then
        emit_warn "carryovers.emp_id_zero" "emp_id query failed" "${out}"
    elif [[ "${out}" -le 320 ]]; then
        # WARN-not-FAIL by design — documented carryover (Mohan, owner: pilot acceptable)
        emit_warn "carryovers.emp_id_zero" "${out} specialist with emp_id=0/NULL (legacy carryover ≤320)" "owner: HR/Mple cleanup post-pilot"
    else
        emit_fail "carryovers.emp_id_zero" "${out} emp_id=0 (regression from baseline 297)" "Mple sync may be backfilling with null emp_id"
    fi

    # 11,133 legacy NULL customer_id (pre-2022)
    out="$(psql_scalar "SELECT COUNT(*) FROM voc_complaints.\"case\" WHERE customer_id IS NULL")"
    if [[ "${out}" == ERROR:* ]]; then
        emit_warn "carryovers.legacy_null_customer" "query failed" "${out}"
    elif [[ "${out}" -le 11500 ]]; then
        emit_warn "carryovers.legacy_null_customer" "${out} legacy NULL customer_id (within tolerated band ≤11500)" "owner: business decision pending — pre-2022 customer-360 unavailable"
    else
        emit_fail "carryovers.legacy_null_customer" "${out} NULL customer_id (above 11500 — regression)" "M16 aggregator may not be populating customer_id at INSERT"
    fi

    # P0 carryovers from audit synthesis
    # P0-1: raw mobile in crm_client.py debug log
    if grep -qn "mobile_number\|customer_phone" src/lib/crm_client.py 2>/dev/null; then
        debug_log_count="$(grep -cE "logger\.(debug|error|info).*mobile_number" src/lib/crm_client.py 2>/dev/null || echo 0)"
        if [[ "${debug_log_count}" -eq 0 ]]; then
            emit_pass "carryovers.crm_client_pii_log" "src/lib/crm_client.py — no raw mobile in logger calls (P0-1 closed)"
        else
            emit_warn "carryovers.crm_client_pii_log" "src/lib/crm_client.py — ${debug_log_count} potential raw-mobile log calls (P0-1 carryover)" "fix with last-4 helper; owner: pre-M22 cleanup sprint"
        fi
    else
        emit_warn "carryovers.crm_client_pii_log" "src/lib/crm_client.py not found or no mobile refs" "skipped"
    fi

    # P0-3: voc_aggregator TRUNCATE privilege on case
    out="$(psql_scalar "SELECT COUNT(*) FROM information_schema.table_privileges WHERE grantee='voc_aggregator' AND table_schema='voc_complaints' AND table_name='case' AND privilege_type IN ('TRUNCATE','DELETE')")"
    if [[ "${out}" == ERROR:* ]]; then
        emit_warn "carryovers.aggregator_destructive_grants" "query failed" "${out}"
    elif [[ "${out}" -eq 0 ]]; then
        emit_pass "carryovers.aggregator_destructive_grants" "voc_aggregator has NO TRUNCATE/DELETE on case (P0-3 closed)"
    else
        emit_warn "carryovers.aggregator_destructive_grants" "voc_aggregator holds ${out} destructive privs on case (P0-3 carryover)" "owner: schema-level split writer/eraser roles — pre-M22 sprint"
    fi
}

# ─────────────────────────────────────────────────────────────────────────────
# Wrap up
# ─────────────────────────────────────────────────────────────────────────────
print_summary

if [[ ${FAIL} -gt 0 ]]; then
    exit 1
fi
exit 0
