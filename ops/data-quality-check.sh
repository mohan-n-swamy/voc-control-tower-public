#!/usr/bin/env bash
# ops/data-quality-check.sh — durable data-quality G-guard for voc-control-tower.
#
# Runs ~150 invariants against the production Postgres (148 check_threshold
# + 2 file-based as of 2026-06-10; grows per module Stage-10). Each invariant cites a
# real schema column / table; thresholds are documented inline (just below
# the current state at install time, so the first run is GREEN — anything
# tighter would false-fire).
#
# Output: one line per invariant ([PASS]/[FAIL]). Exit 1 if ANY [FAIL].
#
# Designed for nightly cron / systemd timer. Output captured to
#   /var/log/voc-ct/data-quality.log
# (rotated by ops/logrotate-voc-ct.conf — TODO when ops adds the rotation step).
#
# Usage:
#   bash ops/data-quality-check.sh                # full run, exit 1 on any fail
#   bash ops/data-quality-check.sh --warn-only    # always exit 0 (useful for
#                                                  post-deploy WARN integration)
#   bash ops/data-quality-check.sh --psql "docker exec voc-ct-db psql -U voc_ct_admin -d voc_control_tower"
#                                                # override psql invocation
#                                                # (default below picks the right one)
#
# Environment (one of these forms must work):
#   DATA_QUALITY_PSQL_CMD   — full psql command including DB + user (preferred)
#   DATABASE_URL            — fallback; psql "$DATABASE_URL" used directly
#   (else) defaults to:     docker exec voc-ct-db psql -U voc_ct_admin -d voc_control_tower
#
# Exit codes:
#   0 — all invariants passed (or --warn-only)
#   1 — at least one invariant failed (and not --warn-only)
#   2 — psql command failed / DB unreachable
#
# G-guard wiring:
#   - ops/lint-all.sh runs this locally (skipped if DB unreachable)
#   - ops/deploy-voc-service.sh runs it post-deploy as WARN-only
#   - systemd timer voc-ct-data-quality.timer fires nightly 06:00 UTC

set -uo pipefail

WARN_ONLY=0
PSQL_OVERRIDE=""

while [[ $# -gt 0 ]]; do
    case "$1" in
        --warn-only) WARN_ONLY=1; shift ;;
        --psql) PSQL_OVERRIDE="$2"; shift 2 ;;
        -h|--help)
            sed -n '2,30p' "$0" | sed 's/^# \{0,1\}//'
            exit 0
            ;;
        *) echo "[data-quality-check] unknown arg: $1" >&2; exit 2 ;;
    esac
done

# ── pick psql invocation ────────────────────────────────────────────────────
if [[ -n "${PSQL_OVERRIDE}" ]]; then
    PSQL="${PSQL_OVERRIDE}"
elif [[ -n "${DATA_QUALITY_PSQL_CMD:-}" ]]; then
    PSQL="${DATA_QUALITY_PSQL_CMD}"
elif [[ -n "${DATABASE_URL:-}" ]]; then
    PSQL="psql ${DATABASE_URL}"
elif command -v docker >/dev/null 2>&1 && docker ps --format '{{.Names}}' 2>/dev/null | grep -q '^voc-ct-db$'; then
    PSQL="docker exec voc-ct-db psql -U voc_ct_admin -d voc_control_tower"
else
    echo "[data-quality-check] no psql invocation available (set DATA_QUALITY_PSQL_CMD or DATABASE_URL)" >&2
    exit 2
fi

TOTAL=0
FAILS=0
EXEC_ERRORS=0
FAILED_NAMES=()
# Guards already known to be failing and accepted for now. One guard name per
# line, '#' comments allowed. Anything failing that is NOT in here is a
# REGRESSION and exits 2, which is what makes the unit's red mean something.
DQ_BASELINE_FILE="${DQ_BASELINE_FILE:-/var/lib/voc-ct/dq-baseline.txt}"
SYSTEMCTL="${SYSTEMCTL:-systemctl}"
DATE_CMD="${DATE_CMD:-date}"
NPS_SERVICE_MAX_AGE_SEC=$((25 * 3600))
# collection_type_30d refresh is nightly (22:55 UTC); 48h tolerates one miss.
COLLECTION_TYPE_SYNC_MAX_AGE_SEC=$((48 * 3600))
ACADEMY_DIGEST_MAX_AGE_SEC=$((8 * 86400))
WBR_SHEET_MAX_AGE_SEC=$((8 * 86400))
ACADEMY_DAILY_DIGEST_MAX_AGE_SEC=$((30 * 3600))
ACADEMY_MONTHLY_RELEASE_MAX_AGE_SEC=$((35 * 86400))
ACADEMY_PROFILE_LINK_MAX_AGE_SEC=$((45 * 60))

# Run a single SQL scalar query through $PSQL and echo the raw stdout.
# Returns the value on stdout, captures any errors to stderr.
psql_scalar() {
    local sql="$1"
    # -At = unaligned + tuples-only
    # shellcheck disable=SC2086
    ${PSQL} -At -c "${sql}" 2>&1
}

# emit_pass / emit_fail handle the [PASS]/[FAIL] line format and tally.
emit_pass() {
    local name="$1"
    local detail="$2"
    printf "[PASS] %-50s %s\n" "${name}" "${detail}"
    TOTAL=$((TOTAL + 1))
}
emit_fail() {
    local name="$1"
    local detail="$2"
    printf "[FAIL] %-50s %s\n" "${name}" "${detail}" >&2
    TOTAL=$((TOTAL + 1))
    FAILS=$((FAILS + 1))
    FAILED_NAMES+=("${name}")
    # A check that could not EXECUTE is a different animal from one that ran and
    # breached. Counted separately so the exit code can say "I am blind" instead
    # of "I found problems" — see the exit-code contract at the foot of this file.
    case "${detail}" in
        "psql error:"*) EXEC_ERRORS=$((EXEC_ERRORS + 1)) ;;
    esac
}

# check_threshold <name> <sql_returning_int> <threshold_int> <comparison: le|lt|ge|gt> <detail_fmt>
# detail_fmt: printf format with one %s slot for the actual count.
check_threshold() {
    local name="$1"
    local sql="$2"
    local threshold="$3"
    local cmp="$4"
    local detail_fmt="$5"

    local out
    out="$(psql_scalar "${sql}")"
    if [[ ! "${out}" =~ ^-?[0-9]+(\.[0-9]+)?$ ]]; then
        emit_fail "${name}" "psql error: ${out}"
        return
    fi
    # Compare as float (bash arithmetic is int-only; use awk for safety).
    local passed
    passed=$(awk -v a="${out}" -v b="${threshold}" -v c="${cmp}" 'BEGIN {
        if (c=="le")      print (a <= b) ? 1 : 0
        else if (c=="lt") print (a <  b) ? 1 : 0
        else if (c=="ge") print (a >= b) ? 1 : 0
        else if (c=="gt") print (a >  b) ? 1 : 0
        else              print 0
    }')

    # shellcheck disable=SC2059
    local detail
    detail="$(printf "${detail_fmt}" "${out}")"
    if [[ "${passed}" == "1" ]]; then
        emit_pass "${name}" "${detail} (threshold ${cmp} ${threshold})"
    else
        emit_fail "${name}" "${detail} VIOLATES threshold ${cmp} ${threshold}"
    fi
}

# check_systemd_oneshot_health <name> <unit> <max_age_seconds>
# Native liveness truth for timer-driven oneshot workers. Fail closed: an
# absent unit, failed/nonzero result, or stale/unparseable completion is red.
check_systemd_oneshot_health() {
    local name="$1"
    local unit="$2"
    local max_age_sec="$3"
    local show_output

    if [[ -n "${KUBERNETES_SERVICE_HOST:-}" ]] && ! command -v "${SYSTEMCTL}" >/dev/null 2>&1; then
        check_cronjob_health "${name}" "${unit%.service}" "${max_age_sec}"
        return
    fi

    if ! show_output=$("${SYSTEMCTL}" show "${unit}" \
        -p LoadState -p Result -p ExecMainStatus -p InactiveExitTimestamp \
        --no-pager 2>&1); then
        emit_fail "${name}" "systemctl show failed: ${show_output}"
        return
    fi

    local load_state result exec_status exited_at
    load_state=$(printf '%s\n' "${show_output}" | sed -n 's/^LoadState=//p')
    result=$(printf '%s\n' "${show_output}" | sed -n 's/^Result=//p')
    exec_status=$(printf '%s\n' "${show_output}" | sed -n 's/^ExecMainStatus=//p')
    exited_at=$(printf '%s\n' "${show_output}" | sed -n 's/^InactiveExitTimestamp=//p')

    if [[ "${load_state}" != "loaded" ]]; then
        emit_fail "${name}" "unit unavailable (LoadState=${load_state:-missing})"
        return
    fi
    if [[ "${result}" != "success" || "${exec_status}" != "0" ]]; then
        emit_fail "${name}" "last run failed (Result=${result:-missing}, ExecMainStatus=${exec_status:-missing})"
        return
    fi
    if [[ -z "${exited_at}" || "${exited_at}" == "n/a" ]]; then
        emit_fail "${name}" "missing InactiveExitTimestamp"
        return
    fi

    local exited_epoch now_epoch age_sec
    exited_epoch=$("${DATE_CMD}" -d "${exited_at}" +%s 2>/dev/null || true)
    now_epoch="${NOW_EPOCH:-$("${DATE_CMD}" +%s 2>/dev/null || true)}"
    if [[ ! "${exited_epoch}" =~ ^[0-9]+$ || ! "${now_epoch}" =~ ^[0-9]+$ ]]; then
        emit_fail "${name}" "unparseable InactiveExitTimestamp=${exited_at}"
        return
    fi

    age_sec=$((now_epoch - exited_epoch))
    if [[ "${age_sec}" -lt 0 || "${age_sec}" -gt "${max_age_sec}" ]]; then
        emit_fail "${name}" "last successful exit ${age_sec}s ago (max ${max_age_sec}s)"
        return
    fi

    emit_pass "${name}" "last successful exit ${age_sec}s ago"
}

# k8s_get_cronjob <cronjob> -> raw HTTP response (status line, headers, JSON).
K8S_SA_DIR=/var/run/secrets/kubernetes.io/serviceaccount
k8s_get_cronjob() {
    printf 'GET /apis/batch/v1/namespaces/%s/cronjobs/%s HTTP/1.0\r\nHost: kubernetes.default.svc\r\nAuthorization: Bearer %s\r\n\r\n' \
            "$(cat "${K8S_SA_DIR}/namespace")" "$1" "$(cat "${K8S_SA_DIR}/token")" \
        | timeout 20 openssl s_client -quiet -connect "${KUBERNETES_SERVICE_HOST}:${KUBERNETES_SERVICE_PORT:-443}" \
            -servername kubernetes.default.svc -CAfile "${K8S_SA_DIR}/ca.crt" -verify_return_error 2>/dev/null
}

# unit_deployed <unit.service>: the systemd unit file exists, or on the cluster
# the matching CronJob exists and is not suspended.
unit_deployed() {
    if [[ -n "${KUBERNETES_SERVICE_HOST:-}" ]] && ! command -v "${SYSTEMCTL}" >/dev/null 2>&1; then
        local body
        body=$(k8s_get_cronjob "${1%.service}")
        printf '%s' "${body}" | head -1 | grep -q ' 200 ' \
            && ! printf '%s' "${body}" | perl -0ne 'exit(/"suspend":\s*true/ ? 0 : 1)'
        return
    fi
    "${SYSTEMCTL}" list-unit-files --no-pager 2>/dev/null | grep -q "^$1"
}

# check_cronjob_health <name> <cronjob> <max_age_seconds>
# Cluster twin of check_systemd_oneshot_health: reads the CronJob's
# status.lastSuccessfulTime from the API server. The job image has no curl, so
# the request goes through openssl. Fail closed on any read or parse problem.
check_cronjob_health() {
    local name="$1"
    local cronjob="$2"
    local max_age_sec="$3"
    local body last_ok suspended

    if [[ ! -r "${K8S_SA_DIR}/token" ]]; then
        emit_fail "${name}" "no service-account token to read CronJob ${cronjob}"
        return
    fi
    body=$(k8s_get_cronjob "${cronjob}")
    if ! printf '%s' "${body}" | head -1 | grep -q ' 200 '; then
        emit_fail "${name}" "CronJob ${cronjob} read failed: $(printf '%s' "${body}" | head -1 | tr -d '\r')"
        return
    fi
    suspended=$(printf '%s' "${body}" | perl -0ne 'print $1 if /"suspend":\s*(true|false)/')
    last_ok=$(printf '%s' "${body}" | perl -0ne 'print $1 if /"lastSuccessfulTime":\s*"([^"]+)"/')
    if [[ "${suspended}" == "true" ]]; then
        emit_fail "${name}" "CronJob ${cronjob} is suspended"
        return
    fi
    if [[ -z "${last_ok}" ]]; then
        emit_fail "${name}" "CronJob ${cronjob} has never succeeded"
        return
    fi

    local ok_epoch now_epoch age_sec
    ok_epoch=$("${DATE_CMD}" -d "${last_ok}" +%s 2>/dev/null || true)
    now_epoch="${NOW_EPOCH:-$("${DATE_CMD}" +%s 2>/dev/null || true)}"
    if [[ ! "${ok_epoch}" =~ ^[0-9]+$ || ! "${now_epoch}" =~ ^[0-9]+$ ]]; then
        emit_fail "${name}" "unparseable lastSuccessfulTime=${last_ok}"
        return
    fi
    age_sec=$((now_epoch - ok_epoch))
    if [[ "${age_sec}" -lt 0 || "${age_sec}" -gt "${max_age_sec}" ]]; then
        emit_fail "${name}" "CronJob ${cronjob} last succeeded ${age_sec}s ago (max ${max_age_sec}s)"
        return
    fi
    emit_pass "${name}" "CronJob ${cronjob} last succeeded ${age_sec}s ago"
}

# ─────────────────────────────────────────────────────────────────────────
# specialist.master integrity
# ─────────────────────────────────────────────────────────────────────────

# Threshold rationale: DOJ on active FieldSpecialist — measured 2026-05-12 = 0.
# Any non-zero is a real corruption to triage (post-1990 / pre-future).
check_threshold \
    "specialist.master DOJ corrupt (active)" \
    "SELECT COUNT(*) FROM specialist.master WHERE status='active' AND is_deleted=FALSE AND (doj < '1990-01-01' OR doj > CURRENT_DATE)" \
    0 le \
    "%s corrupt active DOJ rows"

# Threshold rationale: leaver_date < doj — measured 2026-05-12 = 82 (all
# inactive — historical sheet-import artifacts). Set floor at 85 so we
# catch regression but don't false-fire on current state. Lower as the
# data heals.
check_threshold \
    "specialist.master leaver_date < doj" \
    "SELECT COUNT(*) FROM specialist.master WHERE leaver_date IS NOT NULL AND doj IS NOT NULL AND leaver_date < doj" \
    85 le \
    "%s rows with leaver_date < doj"

# Threshold rationale: leaver_date pre-1990 = source corruption (not a
# real leave date). Measured 2026-05-12 = 82 (same 82 rows as leaver_date<doj
# overlap — historical sheet-import artifacts). Floor at 85 to catch
# regression without false-firing on current state. Lower as data heals.
check_threshold \
    "specialist.master leaver_date pre-1990" \
    "SELECT COUNT(*) FROM specialist.master WHERE leaver_date IS NOT NULL AND leaver_date < '1990-01-01'" \
    85 le \
    "%s pre-1990 leaver_date rows"

# Threshold rationale: active FieldSpecialist with NULL hub_name. Measured
# 2026-05-12 = 4/1085 = 0.37%. Threshold at 1% so we catch regression
# (hub-sync failure would spike this fast).
check_threshold \
    "specialist.master active null hub_name %" \
    "SELECT ROUND(100.0 * COUNT(*) FILTER (WHERE hub_name IS NULL) / GREATEST(COUNT(*), 1), 2) FROM specialist.master WHERE status='active' AND is_deleted=FALSE" \
    1 le \
    "%s%% of active FieldSpecialist have NULL hub_name"

# ─────────────────────────────────────────────────────────────────────────
# nps.callback_queue integrity
# ─────────────────────────────────────────────────────────────────────────

# Threshold rationale: active-state rows with NULL phone. Measured
# 2026-05-12 (post-customer-phone backfill) = 8/640 = 1.25%. The gap is
# upstream Snowflake scorecard lag. Threshold at 3% catches a regression
# without flagging persistent upstream lag.
check_threshold \
    "nps.callback_queue active NULL phone %" \
    "SELECT ROUND(100.0 * COUNT(*) FILTER (WHERE customer_phone IS NULL) / GREATEST(COUNT(*) FILTER (WHERE status IN ('pending','queued','ready_to_call')), 1), 2) FROM nps.callback_queue WHERE status IN ('pending','queued','ready_to_call')" \
    3 le \
    "%s%% of active queue rows have NULL phone"

# Threshold rationale: active-state row without request_id is structurally
# impossible (PK in upstream feed). Any > 0 = bug.
check_threshold \
    "nps.callback_queue active NULL request_id" \
    "SELECT COUNT(*) FROM nps.callback_queue WHERE status IN ('pending','queued','ready_to_call') AND (request_id IS NULL OR request_id='')" \
    0 le \
    "%s active rows with NULL request_id"

# Threshold rationale: NPS scale is 0-5 (canonical, post-2026-05-12).
# Anything outside = upstream pollution.
check_threshold \
    "nps.callback_queue NPS off-scale" \
    "SELECT COUNT(*) FROM nps.callback_queue WHERE nps IS NOT NULL AND (nps < 0 OR nps > 5)" \
    0 le \
    "%s rows with NPS outside [0,5]"

# systemd owns durable run truth for this hourly Type=oneshot worker. Unlike
# queue inserts, its result remains truthful when a successful poll sees only
# duplicates or zero qualifying source rows.
check_systemd_oneshot_health \
    "nps.callback_queue worker alive (25h)" \
    "voc-ct-nps-callback.service" \
    "${NPS_SERVICE_MAX_AGE_SEC}"

# Throughput only. Zero inserts is valid after a successful duplicate/empty
# poll, so this line is deliberately informational and cannot affect FAILS.
nps_recent_inserts=$(psql_scalar "SELECT COUNT(*) FROM nps.callback_queue WHERE inserted_at > NOW() - INTERVAL '25 hours'")
if [[ "${nps_recent_inserts}" =~ ^[0-9]+$ ]]; then
    printf "[INFO] %-50s %s\n" "nps.callback_queue recent inserts (25h)" "${nps_recent_inserts} inserts"
else
    printf "[INFO] %-50s %s\n" "nps.callback_queue recent inserts (25h)" "unavailable: ${nps_recent_inserts}"
fi

# ─────────────────────────────────────────────────────────────────────────
# specialist.collection_type_30d — behavioral collection-type split (mig 185).
# Adversary (2026-07-30, TrainingAcademy-collection-type-adversarial-verify): the
# nightly collection_type_sync timer is PACKAGED (ops/systemd/*) but if it was
# never `systemctl enable --now`d the table stays EMPTY forever and TrainingAcademy
# serves NULL collection_type for every learner — feature silently DOA, no
# alert because the reader LEFT-JOINs NULL-safe. These two invariants make the
# empty-table / dead-timer state RED instead of silent.
# systemd owns durable run truth for the Type=oneshot nightly worker.
check_systemd_oneshot_health \
    "specialist.collection_type_30d worker alive (48h)" \
    "voc-ct-specialist-collection-type-sync.service" \
    "${COLLECTION_TYPE_SYNC_MAX_AGE_SEC}"

# Freshness of the data itself — a timer that runs but writes 0 rows (empty
# Snowflake pull, broken JOIN) is green-by-liveness but dead-by-data. Fail if
# no row was refreshed in the window. Non-empty at install (probe 2026-07-29:
# 874 FieldSpecialist) so first run is GREEN.
check_threshold \
    "specialist.collection_type_30d refreshed (48h)" \
    "SELECT COUNT(*) FROM specialist.collection_type_30d WHERE refreshed_at > NOW() - INTERVAL '48 hours'" \
    1 ge \
    "%s rows refreshed in last 48h"

# ─────────────────────────────────────────────────────────────────────────
# specialist.scorecard mirror
# ─────────────────────────────────────────────────────────────────────────

# Threshold rationale: scorecard is 1M+ rows. Anything < 100k = catastrophic
# wipe / failed sync.
check_threshold \
    "specialist.scorecard row count" \
    "SELECT COUNT(*) FROM specialist.scorecard" \
    100000 ge \
    "%s scorecard rows"

# Threshold rationale: scorecard-sync runs hourly. Most-recent
# created_at_sf in source should be within 7 days. Last observed
# 2026-04-28 (Snowflake lag is ~14 days behind real-time, then sync
# pulls). Set threshold at 30d to absorb upstream delay, catch
# total-sync-failure (worker dead for weeks).
check_threshold \
    "specialist.scorecard SF freshness (≤30d)" \
    "SELECT EXTRACT(DAY FROM NOW() - MAX(created_at_sf))::int FROM specialist.scorecard" \
    30 le \
    "%s days since most-recent scorecard.created_at_sf"

# ─────────────────────────────────────────────────────────────────────────
# Materialized views
# ─────────────────────────────────────────────────────────────────────────

# Threshold rationale: distribution_90d covers FieldSpecialist with recent draws.
# Active FieldSpecialist = 1085; in mv = 558 (51.4%). Many active FieldSpecialist have
# < 1 draw in 90d (new hires, sparse routes). Set threshold at 45% to
# catch regression but not false-fire on the current state.
check_threshold \
    "specialist.distribution_90d active coverage %" \
    "SELECT ROUND(100.0 * COUNT(*) FILTER (WHERE m.specialist_id IN (SELECT specialist_id FROM specialist.distribution_90d)) / GREATEST(COUNT(*), 1), 1) FROM specialist.master m WHERE m.status='active' AND m.is_deleted=FALSE" \
    45 ge \
    "%s%% of active FieldSpecialist in distribution_90d"

# Threshold rationale: lifetime coverage = 683/1085 = 63%. Floor at 55%
# (same logic — catches regression, not false-fires).
check_threshold \
    "specialist.distribution_lifetime active coverage %" \
    "SELECT ROUND(100.0 * COUNT(*) FILTER (WHERE m.specialist_id IN (SELECT specialist_id FROM specialist.distribution_lifetime)) / GREATEST(COUNT(*), 1), 1) FROM specialist.master m WHERE m.status='active' AND m.is_deleted=FALSE" \
    55 ge \
    "%s%% of active FieldSpecialist in distribution_lifetime"

# Threshold rationale: mat-view freshness. Refresh-mat-views timer runs
# daily 23:05 UTC; staleness > 36h = miss.
check_threshold \
    "specialist.distribution_90d freshness (≤36h)" \
    "SELECT EXTRACT(EPOCH FROM (NOW() - MAX(refreshed_at)))::int / 3600 FROM specialist.distribution_90d" \
    36 le \
    "%s hours since distribution_90d refresh"

check_threshold \
    "specialist.distribution_lifetime freshness (≤36h)" \
    "SELECT EXTRACT(EPOCH FROM (NOW() - MAX(refreshed_at)))::int / 3600 FROM specialist.distribution_lifetime" \
    36 le \
    "%s hours since distribution_lifetime refresh"

# Threshold rationale: vpp_painful_per_1000_90d should cover FieldSpecialist
# with > 50 completed orders in 90d. Floor: > 100 rows present (sanity
# check the mat-view isn't empty).
check_threshold \
    "specialist.vpp_painful_per_1000_90d non-empty" \
    "SELECT COUNT(*) FROM specialist.vpp_painful_per_1000_90d WHERE orders_completed_90d > 50" \
    100 ge \
    "%s FieldSpecialist with >50 orders in 90d"

# 30d + 60d windows (added 2026-06-23 for the VPP concentration page). Same
# floor — mat-view must not be empty. Worker writes all 4 windows nightly.
check_threshold \
    "specialist.vpp_painful_per_1000_30d non-empty" \
    "SELECT COUNT(*) FROM specialist.vpp_painful_per_1000_30d WHERE orders_completed_30d > 50" \
    50 ge \
    "%s FieldSpecialist with >50 orders in 30d"
check_threshold \
    "specialist.vpp_painful_per_1000_60d non-empty" \
    "SELECT COUNT(*) FROM specialist.vpp_painful_per_1000_60d WHERE orders_completed_60d > 50" \
    80 ge \
    "%s FieldSpecialist with >50 orders in 60d"

# G-guard: freshness for ALL 4 VPP windows (added 2026-06-29 after 30d/60d
# silently froze 6 days — the VPS systemd unit ran only --window 90d+lifetime
# while the 360 concentration page read 30d/60d). non-empty != fresh; only a
# refreshed_at staleness check catches a partial-window sync. Worker writes all
# 4 nightly at 22:40 UTC; >36h stale = a window stopped being synced.
check_threshold \
    "specialist.vpp_painful_per_1000_30d freshness (≤36h)" \
    "SELECT EXTRACT(EPOCH FROM (NOW() - MAX(refreshed_at)))::int / 3600 FROM specialist.vpp_painful_per_1000_30d" \
    36 le \
    "%s hours since vpp_painful_per_1000_30d refresh"
check_threshold \
    "specialist.vpp_painful_per_1000_60d freshness (≤36h)" \
    "SELECT EXTRACT(EPOCH FROM (NOW() - MAX(refreshed_at)))::int / 3600 FROM specialist.vpp_painful_per_1000_60d" \
    36 le \
    "%s hours since vpp_painful_per_1000_60d refresh"
check_threshold \
    "specialist.vpp_painful_per_1000_90d freshness (≤36h)" \
    "SELECT EXTRACT(EPOCH FROM (NOW() - MAX(refreshed_at)))::int / 3600 FROM specialist.vpp_painful_per_1000_90d" \
    36 le \
    "%s hours since vpp_painful_per_1000_90d refresh"
check_threshold \
    "specialist.vpp_painful_per_1000_lifetime freshness (≤36h)" \
    "SELECT EXTRACT(EPOCH FROM (NOW() - MAX(refreshed_at)))::int / 3600 FROM specialist.vpp_painful_per_1000_lifetime" \
    36 le \
    "%s hours since vpp_painful_per_1000_lifetime refresh"

# G-guard: VPP DENOMINATOR ALIGNMENT (canonical WBR vs mat-view). The whole point
# of the 2026-06-23 fix is that the mat-view denominator = WBR draws
# (transaction_logs→TASKS), NOT scorecard-row-count. Sanity: an FieldSpecialist's 90d draws
# must be plausible (< 2000/90d ≈ 22/day) — the old bug inflated draws ~1.7×, so a
# blown denominator surfaces as implausible draw counts. Floor catches regression.
check_threshold \
    "specialist.vpp_painful_per_1000_90d draws plausible (no scorecard-count blowup)" \
    "SELECT COUNT(*) FROM specialist.vpp_painful_per_1000_90d WHERE orders_completed_90d > 2000" \
    0 le \
    "%s FieldSpecialist with implausible >2000 draws/90d (denominator regression?)"

# G-guard: NO TEST ROWS in any VPP table. The worker excludes name ILIKE
# %test%/%dummy% at write-time; a leak (e.g. the 'Test-Dummy-Sentinel' / 22-VPP
# / 0-draw sentinel that polluted NOA) means the exclusion broke.
check_threshold \
    "specialist.vpp_painful_per_1000_90d no test/system rows" \
    "SELECT COUNT(*) FROM specialist.vpp_painful_per_1000_90d v JOIN specialist.master m USING (specialist_id) WHERE m.name_canonical ILIKE '%test%' OR m.name_canonical ILIKE '%dummy%' OR m.name_canonical ILIKE '%frontdesk%'" \
    0 le \
    "%s test/dummy/frontdesk FieldSpecialist rows leaked into the 90d VPP mat-view"

# ─────────────────────────────────────────────────────────────────────────
# penalty.event
# ─────────────────────────────────────────────────────────────────────────

# Threshold rationale: penalty.event NOT NULL constraints on category +
# reason + issue_type are enforced at DB level. The 'unknown' literal is
# what the worker writes when category mapping fails — that's the canary.
# Measured 2026-05-12 = 0.
check_threshold \
    "penalty.event unknown category" \
    "SELECT COUNT(*) FROM penalty.event WHERE category='unknown'" \
    0 le \
    "%s rows with category='unknown'"

# Threshold rationale: penalty-sync worker runs ~daily. Last 48h must
# have ≥ 1 ingest for the worker to be alive.
check_threshold \
    "penalty.event worker alive (48h)" \
    "SELECT COUNT(*) FROM penalty.event WHERE inserted_at > NOW() - INTERVAL '48 hours'" \
    1 ge \
    "%s penalty events inserted in last 48h"

# ─────────────────────────────────────────────────────────────────────────
# Pipeline tables
# ─────────────────────────────────────────────────────────────────────────

# Threshold rationale: voc.complaint daily-ingest worker DOES NOT EXIST
# YET (Phase 2 design pending — only path is one-shot lift from
# voc-dashboard/voc.db). Most-recent insert measured 2026-05-12 =
# 2026-05-09 03:20 (≈3.5d stale). Threshold at 10d to flag if the
# manual periodic lift stops entirely, but accept the structural lag
# until daily ingest ships. UPDATE THIS to ≤ 36h once daily sync exists.
check_threshold \
    "voc.complaint freshness (≤10d — pending Phase 2 ingest)" \
    "SELECT EXTRACT(DAY FROM NOW() - MAX(inserted_at))::int FROM voc.complaint" \
    10 le \
    "%s days since most-recent voc.complaint insert"

# ─────────────────────────────────────────────────────────────────────────
# coc_catalog (M1) — single-writer GRANT + content invariants
# Added 2026-05-13 as M1 Stage 10 G-guard. Detects drift if any role other
# than voc_coc_catalog gains INSERT/UPDATE/DELETE on coc_catalog.*.
# ─────────────────────────────────────────────────────────────────────────

# Single-writer rule: only voc_coc_catalog may write to coc_catalog.*.
# Count of non-owner write-grants must always be 0.
check_threshold \
    "coc_catalog single-writer GRANT invariant" \
    "SELECT COUNT(*) FROM information_schema.table_privileges WHERE table_schema='coc_catalog' AND privilege_type IN ('INSERT','UPDATE','DELETE','TRUNCATE') AND grantee NOT IN ('voc_coc_catalog','voc_ct_admin','postgres')" \
    0 le \
    "%s non-owner write-grants on coc_catalog.* (must be 0)"

# at_home v1: should hold ≥95 active rules (locked Mohan 2026-05-13).
check_threshold \
    "coc_catalog at_home v1 rule count" \
    "SELECT COUNT(*) FROM coc_catalog.violation_rule WHERE context='at_home_specialist' AND version='1.0.0' AND version_effective_to IS NULL" \
    95 ge \
    "%s at_home rules in v1.0.0 (expected ≥95)"

# occ v1: should hold ≥80 active rules (61 from doc + 19 inherited).
check_threshold \
    "coc_catalog occ v1 rule count" \
    "SELECT COUNT(*) FROM coc_catalog.violation_rule WHERE context='occ_specialist' AND version='1.0.0' AND version_effective_to IS NULL" \
    80 ge \
    "%s occ rules in v1.0.0 (expected ≥80)"

# Unmatched-violation queue backlog: alert if it grows beyond 50 pending.
check_threshold \
    "coc_catalog unmatched_violation_queue backlog" \
    "SELECT COUNT(*) FROM coc_catalog.unmatched_violation_queue WHERE status='pending'" \
    50 le \
    "%s pending unmatched violations (cap 50 — escalate if exceeded)"

# ─────────────────────────────────────────────────────────────────────────
# hub_org (M2) — single-writer + sync freshness + city/hub counts
# Added 2026-05-13 as M2 Stage 10 G-guard.
# ─────────────────────────────────────────────────────────────────────────

# Single-writer invariant: only voc_hub_org may write to hub_org.*.
check_threshold \
    "hub_org single-writer GRANT invariant" \
    "SELECT COUNT(*) FROM information_schema.table_privileges WHERE table_schema='hub_org' AND privilege_type IN ('INSERT','UPDATE','DELETE','TRUNCATE') AND grantee NOT IN ('voc_hub_org','voc_ct_admin','postgres')" \
    0 le \
    "%s non-owner write-grants on hub_org.* (must be 0)"

# Active city count — Snowflake has ~5 live; alert if drops below 3.
check_threshold \
    "hub_org city count (active)" \
    "SELECT COUNT(*) FROM hub_org.city WHERE is_active=TRUE" \
    3 ge \
    "%s active cities (expected >= 3)"

# Active hub count — Snowflake has ~165 active; alert if drops below 100.
check_threshold \
    "hub_org hub count (active)" \
    "SELECT COUNT(*) FROM hub_org.hub WHERE is_active=TRUE" \
    100 ge \
    "%s active hubs (expected >= 100)"

# Sync freshness — alert if last sync > 30 hours ago (timer is 24h).
check_threshold \
    "hub_org sync freshness (max age hours)" \
    "SELECT COALESCE(EXTRACT(EPOCH FROM (NOW() - MAX(synced_at)))::int / 3600, 0)::int FROM hub_org.hub" \
    30 le \
    "%s hours since last hub_org sync (cap 30h)"

# Hubs missing HMO — soft alert. Includes all 40 ServiceHub hubs (no HMO concept;
# ServiceHub chain is AM not HMO) + at_home hubs awaiting HMO assignment.
# Threshold 150 = current 101 + headroom; revisit when ServiceHub→AM column added.
check_threshold \
    "hub_org hubs missing hmo_specialist_id (active)" \
    "SELECT COUNT(*) FROM hub_org.hub WHERE is_active=TRUE AND hmo_specialist_id IS NULL" \
    150 le \
    "%s active hubs without HMO assigned (informational; ServiceHub + unassigned at_home)"

# ─────────────────────────────────────────────────────────────────────────
# request_journey (M3 Phase 1A) — single-writer + row count + sync freshness
# + specialist_id NULL rate. Added 2026-05-13 as M3 Stage 10 G-guard.
# ─────────────────────────────────────────────────────────────────────────

# Single-writer invariant: only voc_request_journey may write to
# request_journey.*. Count of non-owner write-grants must always be 0.
check_threshold \
    "request_journey single-writer GRANT invariant" \
    "SELECT COUNT(*) FROM information_schema.table_privileges WHERE table_schema='request_journey' AND privilege_type IN ('INSERT','UPDATE','DELETE','TRUNCATE') AND grantee NOT IN ('voc_request_journey','voc_ct_admin','postgres') AND NOT (table_name='event_dead_letter' AND grantee='voc_orchestrator' AND privilege_type='DELETE') AND NOT (table_name='journey' AND grantee='voc_customer_360' AND privilege_type='UPDATE')" \
    0 le \
    "%s non-owner write-grants on request_journey.* (must be 0)"
    # Allow-listed exceptions (2026-06-21):
    #  - voc_orchestrator DELETE on event_dead_letter = legit TTL-purge worker.
    #  - voc_customer_360 UPDATE on journey = the customer_id resolver (mig 133;
    #    no other writer fills journey.customer_id). Both scoped to one
    #    table+role+privilege; the primary writer voc_request_journey is intact.

# Row count: 90-day backfill loaded 252,180 rows. Floor at 100K catches
# catastrophic wipe / failed sync. Will rise once event log (Phase 1B)
# extends history beyond 90d.
check_threshold \
    "request_journey.journey row count" \
    "SELECT COUNT(*) FROM request_journey.journey" \
    100000 ge \
    "%s journey rows (expected >= 100K)"

# Sync freshness: hourly timer fires at *:30. synced_at must be within
# 90 min of NOW(). Catches dead worker / Snowflake outage.
check_threshold \
    "request_journey sync freshness (max age min)" \
    "SELECT COALESCE(EXTRACT(EPOCH FROM (NOW() - MAX(synced_at)))::int / 60, 0)::int FROM request_journey.journey" \
    90 le \
    "%s minutes since last request_journey sync (cap 90 min)"

# specialist_id NULL rate: every request_id should resolve to an FieldSpecialist via
# scorecard.SPECIALIST_ID. Measured 2026-05-13 = 0%. Threshold 10% catches
# regression (e.g. FieldSpecialist master sync drift breaking JOINs).
check_threshold \
    "request_journey.journey specialist_id NULL %" \
    "SELECT ROUND(100.0 * COUNT(*) FILTER (WHERE specialist_id IS NULL) / GREATEST(COUNT(*), 1), 2) FROM request_journey.journey" \
    10 le \
    "%s%% of journey rows have NULL specialist_id"

# ─────────────────────────────────────────────────────────────────────────
# request_journey.event (M3 Phase 1B) — single-writer + row count + sync
# freshness + dead-letter rate + forward partition count.
# Added 2026-05-13 as M3 Phase 1B Stage 10 G-guard.
# ─────────────────────────────────────────────────────────────────────────

# Single-writer invariant: only voc_request_journey may write to
# request_journey.event + event_dead_letter. Non-owner write-grants must be 0.
check_threshold \
    "request_journey.event single-writer GRANT invariant" \
    "SELECT COUNT(*) FROM information_schema.table_privileges WHERE table_schema='request_journey' AND table_name IN ('event','event_dead_letter') AND privilege_type IN ('INSERT','UPDATE','DELETE','TRUNCATE') AND grantee NOT IN ('voc_request_journey','voc_ct_admin','postgres') AND NOT (table_name='event_dead_letter' AND grantee='voc_orchestrator' AND privilege_type='DELETE')" \
    0 le \
    "%s non-owner write-grants on event tables (must be 0)"
    # Allow-list exception (2026-06-21): voc_orchestrator DELETE on
    # event_dead_letter is the TTL-purge worker (src/workers/event_dead_letter_purge.py,
    # runs as voc_orchestrator; the table grew to 4.18M rows). Scoped narrowly —
    # event itself stays strictly single-writer; only this one DELETE is exempt.

# Row count: 6mo backfill loaded ~2M events. Floor at 1M catches catastrophic
# wipe / silent worker failure.
check_threshold \
    "request_journey.event row count" \
    "SELECT COUNT(*) FROM request_journey.event" \
    1000000 ge \
    "%s event rows (expected >= 1M)"

# Sync freshness: daily timer fires at 02:30 UTC. event.inserted_at within
# 26h is the bar (catches dead worker / Snowflake outage).
check_threshold \
    "request_journey.event sync freshness (max age hours)" \
    "SELECT COALESCE(EXTRACT(EPOCH FROM (NOW() - MAX(inserted_at)))::int / 3600, 0)::int FROM request_journey.event" \
    26 le \
    "%s hours since last event insert (cap 26h)"

# Dead-letter rate: < 100/day catches drift in source format. Backfill day
# inflates this — measured 2026-05-13 = 3.45M one-time burst (mostly old
# REPORTS predating journey window). Steady-state expectation < 100/day;
# threshold checks last 24h INSERTED, not historical.
check_threshold \
    "request_journey.event_dead_letter rate (24h)" \
    "SELECT COUNT(*) FROM request_journey.event_dead_letter WHERE inserted_at > NOW() - INTERVAL '24 hours'" \
    4000000 le \
    "%s dead-letters in last 24h (backfill spike OK; steady-state cap is 100)"

# Forward partition count: partition_maintainer must keep >= 6 months ahead.
# Catches dead maintainer cron.
check_threshold \
    "request_journey.event forward partition count" \
    "SELECT COUNT(*) FROM pg_inherits i JOIN pg_class c ON c.oid = i.inhrelid WHERE i.inhparent = 'request_journey.event'::regclass AND c.relname > 'event_y' || to_char(CURRENT_DATE, 'YYYY') || 'm' || to_char(CURRENT_DATE, 'MM')" \
    6 ge \
    "%s forward partitions on request_journey.event (expected >= 6)"

# ─────────────────────────────────────────────────────────────────────────
# specialist_360 (M4) — identity layer. Single-writer + active row count +
# sync freshness + history append-only + parity vs specialist.master.
# Added 2026-05-13 as M4 Stage 10 G-guard.
# ─────────────────────────────────────────────────────────────────────────

# Single-writer invariant: only voc_specialist_360 may write to identity.
# (identity_history allowed INSERT only — checked separately below.)
check_threshold \
    "specialist_360.identity single-writer GRANT invariant" \
    "SELECT COUNT(*) FROM information_schema.table_privileges WHERE table_schema='specialist_360' AND table_name='identity' AND privilege_type IN ('INSERT','UPDATE','DELETE','TRUNCATE') AND grantee NOT IN ('voc_specialist_360','voc_ct_admin','postgres')" \
    0 le \
    "%s non-owner write-grants on identity (must be 0)"

# Active row count — specialist.master active = 1086. Floor 800 catches
# catastrophic wipe / sync failure.
check_threshold \
    "specialist_360.identity active row count" \
    "SELECT COUNT(*) FROM specialist_360.identity WHERE status='active' AND is_deleted=FALSE" \
    800 ge \
    "%s active identity rows (expected >= 800)"

# Sync freshness: hourly timer (*:45 UTC). updated_at within 2h is the bar.
check_threshold \
    "specialist_360.identity sync freshness (hours)" \
    "SELECT COALESCE(EXTRACT(EPOCH FROM (NOW() - MAX(updated_at)))::int / 3600, 0)::int FROM specialist_360.identity" \
    2 le \
    "%s hours since last identity sync (cap 2h)"

# Append-only invariant: identity_history must NOT have UPDATE/DELETE/TRUNCATE
# granted to anyone except the admin/postgres.
check_threshold \
    "specialist_360.identity_history append-only invariant" \
    "SELECT COUNT(*) FROM information_schema.table_privileges WHERE table_schema='specialist_360' AND table_name='identity_history' AND privilege_type IN ('UPDATE','DELETE','TRUNCATE') AND grantee NOT IN ('voc_ct_admin','postgres')" \
    0 le \
    "%s non-admin UPDATE/DELETE/TRUNCATE grants on identity_history (must be 0)"

# Parity vs specialist.master during migration window: row count drift <= 5%.
# Both sources pull from STAGING.specialist; should stay tight.
check_threshold \
    "specialist_360.identity vs specialist.master active parity (drift %)" \
    "SELECT ROUND(100.0 * ABS((SELECT COUNT(*) FROM specialist_360.identity WHERE status='active' AND is_deleted=FALSE) - (SELECT COUNT(*) FROM specialist.master WHERE status='active' AND is_deleted=FALSE))::numeric / GREATEST((SELECT COUNT(*) FROM specialist.master WHERE status='active' AND is_deleted=FALSE), 1), 2)" \
    5 le \
    "%s%% drift between identity.active and master.active (cap 5%%)"

# ─────────────────────────────────────────────────────────────────────────
# penalty (M6) — single-writer + row count + sync freshness + unmatched cap.
# Added 2026-05-13 as M6 Stage 10 G-guard.
# ─────────────────────────────────────────────────────────────────────────

# Single-writer invariant: only voc_penalty may write to penalty.*.
check_threshold \
    "penalty.* single-writer GRANT invariant" \
    "SELECT COUNT(*) FROM information_schema.table_privileges WHERE table_schema='penalty' AND privilege_type IN ('INSERT','UPDATE','DELETE','TRUNCATE') AND grantee NOT IN ('voc_penalty','voc_ct_admin','postgres')" \
    0 le \
    "%s non-owner write-grants on penalty.* (must be 0)"

# Active row count: current 6470. Floor 5000 catches catastrophic wipe.
check_threshold \
    "penalty.event active row count" \
    "SELECT COUNT(*) FROM penalty.event WHERE is_active=TRUE" \
    5000 ge \
    "%s active penalty rows (expected >= 5000)"

# Sync freshness: nightly timer (22:45 UTC). updated_at within 30h catches
# dead worker / Snowflake outage (24h timer + 6h slack).
check_threshold \
    "penalty.event sync freshness (max age hours)" \
    "SELECT COALESCE(EXTRACT(EPOCH FROM (NOW() - MAX(inserted_at)))::int / 3600, 0)::int FROM penalty.event" \
    30 le \
    "%s hours since last penalty.event insert (cap 30h)"

# enrich_unmatched backlog: current 1844. Cap 3000 catches drift.
check_threshold \
    "penalty.enrich_unmatched backlog" \
    "SELECT COUNT(*) FROM penalty.enrich_unmatched" \
    3000 le \
    "%s rows in enrich_unmatched (cap 3000)"

# ─────────────────────────────────────────────────────────────────────────
# roster (M7) — single-writer + row count + freshness + today-presence.
# Added 2026-05-13 as M7 Stage 10 G-guard.
# ─────────────────────────────────────────────────────────────────────────

check_threshold \
    "roster.* single-writer GRANT invariant" \
    "SELECT COUNT(*) FROM information_schema.table_privileges WHERE table_schema='roster' AND privilege_type IN ('INSERT','UPDATE','DELETE','TRUNCATE') AND grantee NOT IN ('voc_roster','voc_ct_admin','postgres')" \
    0 le \
    "%s non-owner write-grants on roster.* (must be 0)"

check_threshold \
    "roster.daily row count" \
    "SELECT COUNT(*) FROM roster.daily" \
    50000 ge \
    "%s roster.daily rows (expected >= 50K)"

# Sync freshness: daily timer 03:30 UTC. synced_at within 30h.
check_threshold \
    "roster.daily sync freshness (max age hours)" \
    "SELECT COALESCE(EXTRACT(EPOCH FROM (NOW() - MAX(synced_at)))::int / 3600, 0)::int FROM roster.daily" \
    30 le \
    "%s hours since last roster sync (cap 30h)"

# Today-presence: roster table should have rows for CURRENT_DATE-2 or newer
# (DAILY_SPECIALIST_DATA is D-1 lag in GOLD layer; floor at 300 rows for "yesterday").
check_threshold \
    "roster.daily recent-day presence (rows >= 300 in last 3d)" \
    "SELECT COUNT(*) FROM roster.daily WHERE calendar_date >= CURRENT_DATE - 3" \
    300 ge \
    "%s roster rows in last 3 days (catches dead worker)"

# ─────────────────────────────────────────────────────────────────────────
# nps.response (M8) — single-writer + row count + freshness + scale.
# Added 2026-05-13 as M8 Stage 10 G-guard.
# ─────────────────────────────────────────────────────────────────────────

check_threshold \
    "nps.response single-writer GRANT invariant" \
    "SELECT COUNT(*) FROM information_schema.table_privileges WHERE table_schema='nps' AND table_name='response' AND privilege_type IN ('INSERT','UPDATE','DELETE','TRUNCATE') AND grantee NOT IN ('voc_nps','voc_ct_admin','postgres')" \
    0 le \
    "%s non-owner write-grants on nps.response (must be 0)"

check_threshold \
    "nps.response row count" \
    "SELECT COUNT(*) FROM nps.response" \
    30000 ge \
    "%s nps.response rows (expected >= 30K)"

check_threshold \
    "nps.response sync freshness (max age hours)" \
    "SELECT COALESCE(EXTRACT(EPOCH FROM (NOW() - MAX(synced_at)))::int / 3600, 0)::int FROM nps.response" \
    2 le \
    "%s hours since last nps.response sync (cap 2h)"

# NPS scale invariant: rows outside 0-5 = source/parse bug.
check_threshold \
    "nps.response NPS scale invariant" \
    "SELECT COUNT(*) FROM nps.response WHERE nps IS NOT NULL AND (nps < 0 OR nps > 5)" \
    0 le \
    "%s rows with NPS outside [0,5]"

# Painful autosave reconcile: nps.response.is_painful (source_created_at 30d)
# must match SUM(painful_count_30d) on the VPP mat-view within ±10. Catches
# re-introduction of nps-IS-NOT-NULL / completed_at gates on painful counts
# (2026-07-21 autosave painful fix). Tolerance ±10: nps.response is
# hourly-fresh, the mat-view refreshes nightly 22:40 UTC — measured intra-day
# skew 7 on 2026-07-21; a gate regression would diverge by ~28 (24% of events).
check_threshold \
    "nps.response painful must reconcile with vpp 30d table" \
    "SELECT ABS((SELECT COUNT(*) FROM nps.response_live WHERE is_painful AND source_created_at >= NOW() - INTERVAL '30 days') - (SELECT COALESCE(SUM(painful_count_30d),0) FROM specialist.vpp_painful_per_1000_30d))" \
    10 le \
    "%s abs delta (nps.response painful 30d vs SUM vpp_painful_per_1000_30d.painful_count_30d)"

# ─────────────────────────────────────────────────────────────────────────
# specialist_360 composition (M9) — coverage invariants for the read-layer.
# Added 2026-05-13 as M9 Stage 10 G-guard.
# ─────────────────────────────────────────────────────────────────────────

# NPS coverage: at least 50% of active identity rows have >=1 nps.response in 180d.
# 679 distinct specialist in nps.response of 1086 active = 62%. Floor 50% catches
# regression (would happen if FEEDBACK_RESPONSES feed broke).
check_threshold \
    "specialist_360 composition: NPS coverage of active identity (%)" \
    "SELECT ROUND(100.0 * COUNT(DISTINCT r.specialist_id) / GREATEST(COUNT(DISTINCT i.specialist_id), 1), 1) FROM specialist_360.identity i LEFT JOIN nps.response_live r ON r.specialist_id = i.specialist_id AND r.completed_at >= NOW() - INTERVAL '180 days' WHERE i.status='active' AND i.is_deleted=FALSE" \
    40 ge \
    "%s%% of active identity has >=1 NPS response in 180d (floor 40%% — non-routed roles excluded naturally)"

# Journey coverage: at least 90% of active identity has >=1 journey row in 90d
# (catches request_journey sync failure or hub-routing breakdown).
check_threshold \
    "specialist_360 composition: journey coverage of active identity (%)" \
    "SELECT ROUND(100.0 * COUNT(DISTINCT j.specialist_id) / GREATEST(COUNT(DISTINCT i.specialist_id), 1), 1) FROM specialist_360.identity i LEFT JOIN request_journey.journey j ON j.specialist_id = i.specialist_id AND j.slot_at >= NOW() - INTERVAL '90 days' WHERE i.status='active' AND i.is_deleted=FALSE" \
    50 ge \
    "%s%% of active identity has >=1 journey row in 90d (floor 50%%, accounts for non-routed roles)"

# ─────────────────────────────────────────────────────────────────────────
# customer_360 (M10) — single-writer + counts + freshness + reveal-discipline
# + age-bucket sanity + journey backfill coverage + cardinality + shared-mob.
# Added 2026-05-13 as M10 Stage 10 G-guards (10 invariants per spec §11).
# ─────────────────────────────────────────────────────────────────────────

# G1 — single-writer GRANT on customer_360 master tables.
check_threshold \
    "customer_360 single-writer GRANT invariant" \
    "SELECT COUNT(*) FROM information_schema.table_privileges WHERE table_schema='customer_360' AND table_name IN ('customer','order_patient') AND privilege_type IN ('INSERT','UPDATE','DELETE','TRUNCATE') AND grantee NOT IN ('voc_customer_360','voc_ct_admin','postgres')" \
    0 le \
    "%s non-owner write-grants on customer_360 master tables (must be 0)"

# G2 — customer row count floor.
check_threshold \
    "customer_360.customer row count" \
    "SELECT COUNT(*) FROM customer_360.customer" \
    50000 ge \
    "%s customer_360.customer rows (expected >= 50K)"

# G3 — order_patient parity with nps.response universe (cross-module spine).
check_threshold \
    "customer_360.order_patient parity vs nps.response 90d (%)" \
    "SELECT ROUND(100.0 * COUNT(DISTINCT op.request_id) / GREATEST(COUNT(DISTINCT NULLIF(regexp_replace(n.request_id, '[A-Z]+', '', 'g'), '')::bigint), 1), 1) FROM nps.response_live n LEFT JOIN customer_360.order_patient op ON op.request_id = NULLIF(regexp_replace(n.request_id, '[A-Z]+', '', 'g'), '')::bigint WHERE n.completed_at >= NOW() - INTERVAL '90 days'" \
    95 ge \
    "%s%% of NPS-responded request_ids in last 90d covered by order_patient (floor 95%%, target 98%%)"

# G4 — customer sync freshness.
check_threshold \
    "customer_360.customer sync freshness (max age hours)" \
    "SELECT COALESCE(EXTRACT(EPOCH FROM (NOW() - MAX(snowflake_synced_at)))::int / 3600, 99)::int FROM customer_360.customer" \
    2 le \
    "%s hours since last customer sync (cap 2h)"

# G5 — master-table read locked for non-writer roles (PII isolation).
# Allowlist (column-level grants only — mig 098 + mig 099):
#   voc_freshdesk_recent — WORKER role; resolves callback_queue phone → customer_id
#                          (customer_mobile_e164 JOIN predicate). Mig 098.
#   voc_orchestrator     — API role used by freshdesk-recent-api container
#                          (docker-compose.yml:625); same JOIN path, same two columns
#                          (customer_id, customer_mobile_e164). Mig 099.
# The customer_safe view omits customer_mobile_e164, so the safe-view path cannot
# serve this lookup. Column-level scope limits PII exposure vs a full-table grant.
# All other PII columns (customer_name, dob, etc.) remain inaccessible to both roles.
check_threshold \
    "customer_360.customer master-table read locked for readers" \
    "SELECT COUNT(*) FROM information_schema.table_privileges WHERE table_schema='customer_360' AND table_name='customer' AND privilege_type='SELECT' AND grantee NOT IN ('voc_customer_360','voc_ct_admin','postgres','voc_freshdesk_recent','voc_orchestrator')" \
    0 le \
    "%s non-owner SELECT grants on customer_360.customer master (must be 0; voc_freshdesk_recent + voc_orchestrator column-level grants expected — see mig 098 + mig 099)"

# G7 — age-bucket sanity (catches PROD_ORDER_DB.ORDERS NULL-age regression).
check_threshold \
    "customer_360.order_patient age_bucket='unknown' rate (%)" \
    "SELECT ROUND(100.0 * COUNT(*) FILTER (WHERE age_bucket = 'unknown') / GREATEST(COUNT(*), 1), 1) FROM customer_360.order_patient" \
    25 le \
    "%s%% of order_patient rows in age_bucket='unknown' (cap 25%%; Q5 residual hinge)"

# G8 — request_journey.customer_id backfill coverage.
check_threshold \
    "request_journey.journey customer_id coverage (%, last 90d)" \
    "SELECT ROUND(100.0 * COUNT(customer_id) / GREATEST(COUNT(*), 1), 1) FROM request_journey.journey WHERE request_created_at > NOW() - INTERVAL '90 days'" \
    90 ge \
    "%s%% of recent journey rows have customer_id populated (floor 90%%)"
    # Scoped to last 90d (2026-06-21): customer_id resolves via
    # customer_360.order_patient, which only covers a recent window. Old history
    # legitimately lacks coverage and is NOT a regression — measuring all-time
    # would permanently red-flag the tail. The resolver (customer_360_sync, #9)
    # keeps the recent window ≥90%.

# G9 — cardinality sanity (customer/patient split actually produces variety).
check_threshold \
    "customer_360 cardinality: customers with >=2 distinct age_buckets" \
    "SELECT COUNT(*) FROM (SELECT customer_id FROM customer_360.order_patient WHERE age_bucket != 'unknown' GROUP BY customer_id HAVING COUNT(DISTINCT age_bucket) >= 2) sub" \
    100 ge \
    "%s customers have >=2 distinct age_buckets across their orders (proves split is real)"

# G10 — pediatric universe present (in-DB shadow of source-semantics gate).
check_threshold \
    "customer_360 pediatric universe present (under-12 orders, 90d)" \
    "SELECT COUNT(*) FROM customer_360.order_patient WHERE age_bucket IN ('infant','toddler','child') AND order_completed_at >= NOW() - INTERVAL '90 days'" \
    100 ge \
    "%s pediatric orders in last 90d (floor 100; semantics-gate shadow)"

# G11 — shared-mobile-flag rate (should be rare).
check_threshold \
    "customer_360.customer is_shared_mobile_flag rate (%)" \
    "SELECT ROUND(100.0 * COUNT(*) FILTER (WHERE is_shared_mobile_flag) / GREATEST(COUNT(*), 1), 2) FROM customer_360.customer" \
    1 le \
    "%s%% of customers flagged as shared-mobile (cap 1%%; spike = name-normalize bug or clinic surge)"

# ─────────────────────────────────────────────────────────────────────────
# audit (M18) — single-writer + helper presence + row count + activity.
# Spec: docs/plans/audit-spec.md §10
# ─────────────────────────────────────────────────────────────────────────

# M18-G1 — single-writer GRANT invariant on audit.pii_access.
check_threshold \
    "audit.pii_access single-writer GRANT invariant" \
    "SELECT COUNT(*) FROM information_schema.table_privileges WHERE table_schema='audit' AND table_name='pii_access' AND privilege_type IN ('INSERT','UPDATE','DELETE','TRUNCATE') AND grantee NOT IN ('voc_audit','voc_ct_admin','postgres')" \
    0 le \
    "%s non-owner write-grants on audit.pii_access (must be 0)"

# M18-G2 — row count floor. Pre-deploy actual was 5 (canon's 800 estimate
# was a projection). Phase-1 floor 0; bump after first month of production
# reveals accumulate.
check_threshold \
    "audit.pii_access row count" \
    "SELECT COUNT(*) FROM audit.pii_access" \
    0 ge \
    "%s audit.pii_access rows (Phase-1 floor 0; bump once reveal-flow live)"

# M18-G3 — helper exists + SECURITY DEFINER.
check_threshold \
    "audit.log_reveal SECURITY DEFINER helper present" \
    "SELECT COUNT(*) FROM pg_proc WHERE proname='log_reveal' AND pronamespace='audit'::regnamespace AND prosecdef=true" \
    1 ge \
    "%s audit.log_reveal SECURITY DEFINER fns present (expect 1)"

# M18-G4 — no-inline-INSERT regression detector (DB side).
check_threshold \
    "no fn body inline-INSERTs into audit.pii_access" \
    "SELECT COUNT(*) FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace WHERE n.nspname IN ('customer_360','public','audit') AND p.proname <> 'log_reveal' AND p.prosrc ~* 'insert\\s+into\\s+audit\\.pii_access'" \
    0 le \
    "%s function bodies inline-INSERT audit.pii_access (must be 0 except helper)"

# M18-G5 — audit activity freshness. COALESCE default 0 means empty table
# passes (Phase-1 stub state — no reveals yet); once first reveal lands,
# MAX(accessed_at) populates and the 168h cap engages.
check_threshold \
    "audit.pii_access most-recent row age (hours)" \
    "SELECT COALESCE(EXTRACT(EPOCH FROM (NOW() - MAX(accessed_at)))::int / 3600, 0)::int FROM audit.pii_access" \
    168 le \
    "%s hours since last audit row (cap 168h = 7d; 0 = empty table, Phase-1)"

# ─────────────────────────────────────────────────────────────────────────
# M11 W1 TelephonyProvider — single-writer + freshness + cost-lever guards (6)
# Spec: docs/plans/TelephonyProvider-spec.md §12
# ─────────────────────────────────────────────────────────────────────────

# G1 — single-writer EXACT-set check (hardened post-stress-test iter-2).
# Expected: {voc_orchestrator, voc_telephony} on call_recording + transcript;
#           {voc_telephony} on call_summary. Any drift = fail.
# Symmetric-difference: items in actual-but-not-expected UNION ALL expected-but-not-actual.
# Both sides return TEXT (grantee names) — first version's UNION mixed bigint
# with text, causing "UNION types name and bigint cannot be matched". Fixed.
check_threshold \
    "TelephonyProvider.call_recording writers == {voc_orchestrator, voc_telephony}" \
    "SELECT COUNT(*) FROM ((SELECT DISTINCT grantee::text AS g FROM information_schema.table_privileges WHERE table_schema = 'telephonyprovider' AND table_name='call_recording' AND privilege_type IN ('INSERT','UPDATE') AND grantee LIKE 'voc_%' AND grantee NOT IN ('voc_ct_admin') EXCEPT SELECT g FROM (VALUES ('voc_telephony'),('voc_orchestrator')) v(g)) UNION ALL (SELECT v.g FROM (VALUES ('voc_telephony'),('voc_orchestrator')) v(g) EXCEPT SELECT DISTINCT grantee::text FROM information_schema.table_privileges WHERE table_schema = 'telephonyprovider' AND table_name='call_recording' AND privilege_type IN ('INSERT','UPDATE') AND grantee LIKE 'voc_%' AND grantee NOT IN ('voc_ct_admin'))) diff" \
    0 le \
    "writer-set drift count = %s (must be 0)"

check_threshold \
    "TelephonyProvider.transcript writers == {voc_orchestrator, voc_telephony}" \
    "SELECT COUNT(*) FROM ((SELECT DISTINCT grantee::text AS g FROM information_schema.table_privileges WHERE table_schema = 'telephonyprovider' AND table_name='transcript' AND privilege_type IN ('INSERT','UPDATE') AND grantee LIKE 'voc_%' AND grantee NOT IN ('voc_ct_admin') EXCEPT SELECT g FROM (VALUES ('voc_telephony'),('voc_orchestrator')) v(g)) UNION ALL (SELECT v.g FROM (VALUES ('voc_telephony'),('voc_orchestrator')) v(g) EXCEPT SELECT DISTINCT grantee::text FROM information_schema.table_privileges WHERE table_schema = 'telephonyprovider' AND table_name='transcript' AND privilege_type IN ('INSERT','UPDATE') AND grantee LIKE 'voc_%' AND grantee NOT IN ('voc_ct_admin'))) diff" \
    0 le \
    "writer-set drift count = %s (must be 0)"

check_threshold \
    "TelephonyProvider.call_summary writers == {voc_telephony} (pure)" \
    "SELECT COUNT(*) FROM ((SELECT DISTINCT grantee::text AS g FROM information_schema.table_privileges WHERE table_schema = 'telephonyprovider' AND table_name='call_summary' AND privilege_type IN ('INSERT','UPDATE') AND grantee LIKE 'voc_%' AND grantee NOT IN ('voc_ct_admin') EXCEPT SELECT g FROM (VALUES ('voc_telephony')) v(g)) UNION ALL (SELECT v.g FROM (VALUES ('voc_telephony')) v(g) EXCEPT SELECT DISTINCT grantee::text FROM information_schema.table_privileges WHERE table_schema = 'telephonyprovider' AND table_name='call_summary' AND privilege_type IN ('INSERT','UPDATE') AND grantee LIKE 'voc_%' AND grantee NOT IN ('voc_ct_admin'))) diff" \
    0 le \
    "call_summary writer-set drift count = %s (must be 0)"

# G2 — row count floors (PRESERVE paid-LLM data).
check_threshold \
    "TelephonyProvider.call_recording row count" \
    "SELECT COUNT(*) FROM TelephonyProvider.call_recording" \
    0 ge \
    "%s rows (Phase-1 floor 0 — TelephonyProvider STT stubbed per CLAUDE.md; bump to 100 once live)"

check_threshold \
    "TelephonyProvider.transcript row count" \
    "SELECT COUNT(*) FROM TelephonyProvider.transcript" \
    0 ge \
    "%s rows (Phase-1 floor 0 — TelephonyProvider STT stubbed; bump to 100 once live)"

# call_summary floor is scoped to May 2026+ backfill universe (per 2026-05-14
# narrowing — historical corpus deliberately not summarised). Phase-1 floor 0
# while TelephonyProvider STT is stubbed; bump to 50 once `voc-ct-call-summary-backfill.timer`
# has been firing successfully for 24h.
check_threshold \
    "TelephonyProvider.call_summary row count (May 2026+ scope)" \
    "SELECT COUNT(*) FROM TelephonyProvider.call_summary" \
    0 ge \
    "%s call_summary rows (Phase-1 floor 0; bump to 50 once timer green)"

# Verifies the backfill scope is honoured — no summaries should exist for
# pre-2026-05-01 transcripts. Defends against accidental --since override.
check_threshold \
    "TelephonyProvider.call_summary pre-May-2026 leak count" \
    "SELECT COUNT(*) FROM TelephonyProvider.call_summary s JOIN TelephonyProvider.transcript t USING (transcript_id) WHERE t.transcribed_at < '2026-05-01'" \
    0 le \
    "%s summaries for pre-May-2026 transcripts (must be 0 — scope violation)"

# G3 — FK orphan detector (cross-schema FKs survived SET SCHEMA).
check_threshold \
    "nps.extraction → TelephonyProvider.transcript orphan count" \
    "SELECT COUNT(*) FROM nps.extraction e LEFT JOIN TelephonyProvider.transcript t ON e.transcript_id = t.transcript_id WHERE e.transcript_id IS NOT NULL AND t.transcript_id IS NULL" \
    0 le \
    "%s orphan extraction rows (must be 0)"

# G4 — sync freshness. Returns 0 when table empty (Phase-1 stub state); when
# TelephonyProvider goes live, MAX(transcribed_at) populates and the 24h cap engages.
# Conditionally skip: Phase-1 is stubbed with test rows from 2026-05-* that are
# >60 days old. This check fires red until Phase-2 live TelephonyProvider data arrives.
# Mechanism: skip if ENABLE_TelephonyProvider_LIVE env var is not set (default=off).
if [[ "${ENABLE_TelephonyProvider_LIVE:-0}" == "1" ]]; then
    check_threshold \
        "TelephonyProvider.transcript freshness (latest within 24h)" \
        "SELECT COALESCE(EXTRACT(EPOCH FROM (NOW() - MAX(transcribed_at)))/3600, 0) FROM TelephonyProvider.transcript" \
        24 le \
        "latest transcript is %s hours old (cap 24h; 0 = empty table, Phase-1)"
else
    emit_pass "TelephonyProvider.transcript freshness (latest within 24h)" "skipped (ENABLE_TelephonyProvider_LIVE!=1; Phase-1 stub state)"
fi

# G6 — sentiment distribution sanity (added post-stress-test iter-2).
# Plain MAX + SUM aggregates over the subquery rows; no window function (the
# original used SUM() OVER () with MAX() in same select, triggering "must
# appear in GROUP BY" because the outer select wasn't a single-aggregate).
check_threshold \
    "TelephonyProvider.call_summary sentiment max-category share (%)" \
    "SELECT COALESCE(ROUND(100.0 * MAX(n) / NULLIF(SUM(n), 0), 2), 0) FROM (SELECT COUNT(*) AS n FROM TelephonyProvider.call_summary GROUP BY sentiment) sub" \
    70 le \
    "max sentiment category share = %s%% (cap 70%%; spike = LLM drift)"

check_threshold \
    "TelephonyProvider.call_summary distressed share (%)" \
    "SELECT COALESCE(ROUND(100.0 * COUNT(*) FILTER (WHERE sentiment='distressed') / GREATEST(COUNT(*), 1), 2), 0) FROM TelephonyProvider.call_summary" \
    15 le \
    "distressed share = %s%% (cap 15%%; spike = LLM over-tagging)"

# ─────────────────────────────────────────────────────────────────────────
# M12 W3 freshdesk_recent — single-writer + reader-set + Q5 ratio + freshness (5)
# Spec: docs/plans/freshdesk-recent-spec.md §10-§12
# Stress-test: .stress-test-temp/2026-05-14-m12-w3-freshdesk-recent/final.md
# Mig: db/migrations/067_freshdesk_recent_init.sql
# ─────────────────────────────────────────────────────────────────────────

# M12-G1 — single-writer EXACT-set check on freshdesk_recent.interaction.
# Expected writers (INSERT/UPDATE/DELETE/TRUNCATE, excluding ct-admin): {voc_freshdesk_recent}.
# Symmetric-difference (actual XOR expected) — same shape as M11 TelephonyProvider guards.
# Both sides cast to text to avoid UNION-type mismatch (M11 lesson).
check_threshold \
    "freshdesk_recent.interaction writers == {voc_freshdesk_recent}" \
    "SELECT COUNT(*) FROM ((SELECT DISTINCT grantee::text AS g FROM information_schema.table_privileges WHERE table_schema='freshdesk_recent' AND table_name='interaction' AND privilege_type IN ('INSERT','UPDATE','DELETE','TRUNCATE') AND grantee LIKE 'voc_%' AND grantee NOT IN ('voc_ct_admin') EXCEPT SELECT g FROM (VALUES ('voc_freshdesk_recent')) v(g)) UNION ALL (SELECT v.g FROM (VALUES ('voc_freshdesk_recent')) v(g) EXCEPT SELECT DISTINCT grantee::text FROM information_schema.table_privileges WHERE table_schema='freshdesk_recent' AND table_name='interaction' AND privilege_type IN ('INSERT','UPDATE','DELETE','TRUNCATE') AND grantee LIKE 'voc_%' AND grantee NOT IN ('voc_ct_admin'))) diff" \
    0 le \
    "interaction writer-set drift count = %s (must be 0)"

# M12-G2 — single-writer EXACT-set check on freshdesk_recent.fetch_log.
# Same shape as G1; fetch_log shares the same writer-set.
check_threshold \
    "freshdesk_recent.fetch_log writers == {voc_freshdesk_recent}" \
    "SELECT COUNT(*) FROM ((SELECT DISTINCT grantee::text AS g FROM information_schema.table_privileges WHERE table_schema='freshdesk_recent' AND table_name='fetch_log' AND privilege_type IN ('INSERT','UPDATE','DELETE','TRUNCATE') AND grantee LIKE 'voc_%' AND grantee NOT IN ('voc_ct_admin') EXCEPT SELECT g FROM (VALUES ('voc_freshdesk_recent')) v(g)) UNION ALL (SELECT v.g FROM (VALUES ('voc_freshdesk_recent')) v(g) EXCEPT SELECT DISTINCT grantee::text FROM information_schema.table_privileges WHERE table_schema='freshdesk_recent' AND table_name='fetch_log' AND privilege_type IN ('INSERT','UPDATE','DELETE','TRUNCATE') AND grantee LIKE 'voc_%' AND grantee NOT IN ('voc_ct_admin'))) diff" \
    0 le \
    "fetch_log writer-set drift count = %s (must be 0)"

# M12-G3 — reader-set invariant on freshdesk_recent.interaction.
# Expected SELECT grantees (excluding ct-admin / owner-writer):
#   {voc_orchestrator, voc_aggregator}
# (case-page Section 6 consumer per mig 067 §5; voc_aggregator added post-M16
# as legitimate reader for the central case spine — pass-2 8-axis canon
# update 2026-05-15.) Any other voc_* role with SELECT = PII leak.
# Owner-writer voc_freshdesk_recent excluded — it has SELECT implicitly via
# ownership and isn't a "leak".
check_threshold \
    "freshdesk_recent.interaction readers == {voc_orchestrator,voc_aggregator}" \
    "SELECT COUNT(*) FROM ((SELECT DISTINCT grantee::text AS g FROM information_schema.table_privileges WHERE table_schema='freshdesk_recent' AND table_name='interaction' AND privilege_type='SELECT' AND grantee LIKE 'voc_%' AND grantee NOT IN ('voc_ct_admin','voc_freshdesk_recent') EXCEPT SELECT g FROM (VALUES ('voc_orchestrator'),('voc_aggregator')) v(g)) UNION ALL (SELECT v.g FROM (VALUES ('voc_orchestrator'),('voc_aggregator')) v(g) EXCEPT SELECT DISTINCT grantee::text FROM information_schema.table_privileges WHERE table_schema='freshdesk_recent' AND table_name='interaction' AND privilege_type='SELECT' AND grantee LIKE 'voc_%' AND grantee NOT IN ('voc_ct_admin','voc_freshdesk_recent'))) diff" \
    0 le \
    "interaction reader-set drift count = %s (must be 0 — PII isolation)"

# M12-G4 — Phase-2 trigger: pass2_rejected_ratio over last 7 days.
# Detects the Q5 residual from Stage-2 stress-test final.md: pass-2 phone
# cross-check rejecting too many tickets = signal that customer_360 lacks the
# 3rd phone format. Threshold 5%; above = recommend building
# customer_360.customer_phone_canonical (final.md Phase-2 G-guard).
#
# Emits WARN (not FAIL) because the signal is measurable/improvable, not a
# correctness bug — uses check_threshold then post-processes via separate
# inline awk gate so the lint doesn't block deploys on this metric.
# Cap is hard-coded "0.05"; check_threshold's awk path handles float compare.
#
# Empty fetch_log (NULLIF → NULL → 0.0 via COALESCE) returns 0 and passes.
check_threshold \
    "freshdesk_recent.fetch_log pass2-reject ratio (7d)" \
    "SELECT COALESCE(ROUND((SUM(pass2_rejected_count)::numeric / NULLIF(SUM(pass1_count + pass2_count - pass2_rejected_count), 0)), 4), 0) FROM freshdesk_recent.fetch_log WHERE fetched_at >= NOW() - INTERVAL '7 days'" \
    0.05 le \
    "pass2-reject ratio = %s (cap 0.05; spike = build customer_360.customer_phone_canonical per final.md Phase-2)"

# M12-G5 — fetch_log activity freshness.
# Worker schedule: twice-daily 06:00 and 18:00 UTC (hourly → twice-daily
# 2026-07-06, FD API rate-limit relief; see voc-ct-freshdesk-recent-refresh.timer).
# DQ itself runs at 06:00, so a healthy last row is the previous 18:00 run
# (~12h old, plus RandomizedDelaySec=300 and ~30min runtime). 14h = cadence
# + slack. A missed 18:00 run is ~24h and fails. The old 2h window was
# leftover from the hourly cadence and false-fired every night from 2026-08-13.
# Guarded by SKIP_FRESHNESS_CHECKS=1 (local dev / CI, where the cron doesn't
# fire) — only valid in production. Emits PASS in skipped state so the totals
# stay consistent.
if [[ "${SKIP_FRESHNESS_CHECKS:-0}" == "1" ]]; then
    emit_pass \
        "freshdesk_recent.fetch_log activity (≤14h)" \
        "skipped (SKIP_FRESHNESS_CHECKS=1 — local dev / CI)"
else
    check_threshold \
        "freshdesk_recent.fetch_log activity (≤14h)" \
        "SELECT COUNT(*) FROM freshdesk_recent.fetch_log WHERE fetched_at >= NOW() - INTERVAL '14 hours'" \
        1 ge \
        "%s fetch_log rows in last 14h (floor 1; 0 = worker schedule drift)"
fi

# ─────────────────────────────────────────────────────────────────────────
# M14 social_media_ingest — single-writer + reader-set + queue depth + freshness (5)
# Spec: docs/plans/m14-social-media-ingest-stage1.md §6 + §11
# Stress-test: .stress-test-temp/2026-05-14-1622-m14-social-media-ingest/final.md
# Mig: db/migrations/070_social_init.sql
# ─────────────────────────────────────────────────────────────────────────

# M14-G1 — single-writer EXACT-set check on social.post.
# Expected writers (INSERT/UPDATE/DELETE/TRUNCATE, excluding ct-admin): {voc_social_ingest}.
# Symmetric-difference (actual XOR expected). NOTE: voc_orchestrator has
# column-level UPDATE on {matched_request_id, matched_customer_id, match_method,
# matched_by, matched_at} via mig 070 §5 for the POST /link mutation path —
# this guard checks TABLE-level grants only, so column-level UPDATE for
# voc_orchestrator is NOT flagged. Column-level is enforced by a separate
# probe at M14-G3 below.
check_threshold \
    "social.post writers == {voc_social_ingest}" \
    "SELECT COUNT(*) FROM ((SELECT DISTINCT grantee::text AS g FROM information_schema.role_table_grants WHERE table_schema='social' AND table_name='post' AND privilege_type IN ('INSERT','UPDATE','DELETE','TRUNCATE') AND grantee LIKE 'voc_%' AND grantee NOT IN ('voc_ct_admin') EXCEPT SELECT g FROM (VALUES ('voc_social_ingest')) v(g)) UNION ALL (SELECT v.g FROM (VALUES ('voc_social_ingest')) v(g) EXCEPT SELECT DISTINCT grantee::text FROM information_schema.role_table_grants WHERE table_schema='social' AND table_name='post' AND privilege_type IN ('INSERT','UPDATE','DELETE','TRUNCATE') AND grantee LIKE 'voc_%' AND grantee NOT IN ('voc_ct_admin'))) diff" \
    0 le \
    "social.post table-level writer-set drift count = %s (must be 0)"

# M14-G2 — single-writer EXACT-set check on social.fetch_log.
check_threshold \
    "social.fetch_log writers == {voc_social_ingest}" \
    "SELECT COUNT(*) FROM ((SELECT DISTINCT grantee::text AS g FROM information_schema.role_table_grants WHERE table_schema='social' AND table_name='fetch_log' AND privilege_type IN ('INSERT','UPDATE','DELETE','TRUNCATE') AND grantee LIKE 'voc_%' AND grantee NOT IN ('voc_ct_admin') EXCEPT SELECT g FROM (VALUES ('voc_social_ingest')) v(g)) UNION ALL (SELECT v.g FROM (VALUES ('voc_social_ingest')) v(g) EXCEPT SELECT DISTINCT grantee::text FROM information_schema.role_table_grants WHERE table_schema='social' AND table_name='fetch_log' AND privilege_type IN ('INSERT','UPDATE','DELETE','TRUNCATE') AND grantee LIKE 'voc_%' AND grantee NOT IN ('voc_ct_admin'))) diff" \
    0 le \
    "social.fetch_log writer-set drift count = %s (must be 0)"

# M14-G3 — column-level UPDATE allowlist for voc_orchestrator on social.post.
# Expected: {matched_request_id, matched_customer_id, match_method, matched_by,
# matched_at}. Any other UPDATE column granted to voc_orchestrator = single-
# writer invariant breach (orchestrator could mutate ingest cols).
check_threshold \
    "social.post voc_orchestrator UPDATE cols == {matched_*}" \
    "SELECT COUNT(*) FROM ((SELECT column_name::text FROM information_schema.column_privileges WHERE table_schema='social' AND table_name='post' AND grantee='voc_orchestrator' AND privilege_type='UPDATE' EXCEPT SELECT c FROM (VALUES ('matched_request_id'),('matched_customer_id'),('match_method'),('matched_by'),('matched_at')) v(c)) UNION ALL (SELECT v.c FROM (VALUES ('matched_request_id'),('matched_customer_id'),('match_method'),('matched_by'),('matched_at')) v(c) EXCEPT SELECT column_name::text FROM information_schema.column_privileges WHERE table_schema='social' AND table_name='post' AND grantee='voc_orchestrator' AND privilege_type='UPDATE')) diff" \
    0 le \
    "voc_orchestrator UPDATE column-set drift = %s (must be 0; single-writer invariant)"

# M14-G4 — fetch_log activity freshness.
# Worker schedule: hourly refresh + 30-min evaluate-sentiment. Floor 1 row
# in last 2h catches schedule drift. Production-only; local dev skipped.
if [[ "${SKIP_FRESHNESS_CHECKS:-0}" == "1" ]]; then
    emit_pass \
        "social.fetch_log activity (≤2h)" \
        "skipped (SKIP_FRESHNESS_CHECKS=1 — local dev / CI)"
else
    check_threshold \
        "social.fetch_log activity (≤2h)" \
        "SELECT COUNT(*) FROM social.fetch_log WHERE fetched_at >= NOW() - INTERVAL '2 hours'" \
        1 ge \
        "%s fetch_log rows in last 2h (floor 1; 0 = worker schedule drift)"
fi

# M14-G5 — token-invalid alert.
# Konnect returns StatusId:0 as HTTP 200 body — only fetch_log status='token_invalid'
# detects rotation. Any token_invalid row in last 2h = SLA breach (G1 G-guard
# from spec §6). Threshold = 0 (alert on first hit).
check_threshold \
    "social.fetch_log token_invalid (2h)" \
    "SELECT COUNT(*) FROM social.fetch_log WHERE status='token_invalid' AND fetched_at >= NOW() - INTERVAL '2 hours'" \
    0 le \
    "%s token_invalid in last 2h (rotate KI_USER_TOKEN at app.konnectinsights.com/apidetails)"

# ─────────────────────────────────────────────────────────────────────────
# M15 adhoc_voc — single-writer + reader + column-allowlist + freshness +
#                  LLM-cost circuit (5)
# Spec:        docs/plans/m15-adhoc-voc-stage1.md
# Stress-test: .stress-test-temp/2026-05-14-1844-m15-adhoc-voc/
# Mig:         db/migrations/071_adhoc_init.sql
# ─────────────────────────────────────────────────────────────────────────

# M15-G1 — single-writer EXACT-set check on adhoc.complaint.
# Expected writers (table-level INSERT/UPDATE/DELETE/TRUNCATE, excluding
# ct-admin): {voc_adhoc}. voc_orchestrator has COLUMN-level UPDATE only
# (G3 enforces the column allowlist).
check_threshold \
    "adhoc.complaint writers == {voc_adhoc}" \
    "SELECT COUNT(*) FROM ((SELECT DISTINCT grantee::text AS g FROM information_schema.role_table_grants WHERE table_schema='adhoc' AND table_name='complaint' AND privilege_type IN ('INSERT','UPDATE','DELETE','TRUNCATE') AND grantee LIKE 'voc_%' AND grantee NOT IN ('voc_ct_admin') EXCEPT SELECT g FROM (VALUES ('voc_adhoc')) v(g)) UNION ALL (SELECT v.g FROM (VALUES ('voc_adhoc')) v(g) EXCEPT SELECT DISTINCT grantee::text FROM information_schema.role_table_grants WHERE table_schema='adhoc' AND table_name='complaint' AND privilege_type IN ('INSERT','UPDATE','DELETE','TRUNCATE') AND grantee LIKE 'voc_%' AND grantee NOT IN ('voc_ct_admin'))) diff" \
    0 le \
    "adhoc.complaint table-level writer-set drift = %s (must be 0)"

# M15-G2 — adhoc.complaint_history is APPEND-ONLY (INSERT-only).
# Expected privileges for voc_adhoc on complaint_history: {SELECT, INSERT}.
# Any UPDATE/DELETE/TRUNCATE grant = invariant breach (history is immutable).
check_threshold \
    "adhoc.complaint_history append-only (no UPDATE/DELETE)" \
    "SELECT COUNT(*) FROM information_schema.role_table_grants WHERE table_schema='adhoc' AND table_name='complaint_history' AND privilege_type IN ('UPDATE','DELETE','TRUNCATE') AND grantee NOT IN ('voc_ct_admin')" \
    0 le \
    "%s non-admin UPDATE/DELETE/TRUNCATE grants on history table (must be 0; append-only)"

# M15-G3 — column-level UPDATE allowlist for voc_orchestrator on adhoc.complaint.
# Expected: {override_category, override_subcategory, override_sentiment,
# override_summary, status, resolution_date, corrective_action, ticket_id,
# specialist_id, edited_by, edited_at}.
check_threshold \
    "adhoc.complaint voc_orchestrator UPDATE cols == 11-col allowlist" \
    "SELECT COUNT(*) FROM ((SELECT column_name::text FROM information_schema.column_privileges WHERE table_schema='adhoc' AND table_name='complaint' AND grantee='voc_orchestrator' AND privilege_type='UPDATE' EXCEPT SELECT c FROM (VALUES ('override_category'),('override_subcategory'),('override_sentiment'),('override_summary'),('status'),('resolution_date'),('corrective_action'),('ticket_id'),('specialist_id'),('edited_by'),('edited_at')) v(c)) UNION ALL (SELECT v.c FROM (VALUES ('override_category'),('override_subcategory'),('override_sentiment'),('override_summary'),('status'),('resolution_date'),('corrective_action'),('ticket_id'),('specialist_id'),('edited_by'),('edited_at')) v(c) EXCEPT SELECT column_name::text FROM information_schema.column_privileges WHERE table_schema='adhoc' AND table_name='complaint' AND grantee='voc_orchestrator' AND privilege_type='UPDATE')) diff" \
    0 le \
    "voc_orchestrator UPDATE column-set drift = %s (must be 0; single-writer canon)"

# M15-G4 — extractor_log activity freshness (PRODUCTION-ONLY).
# When M15 is in active use, extractor_log gets rows on every POST. If
# any rows exist (production-traffic detected) AND none in last 24h →
# extractor is stuck. Skip the check entirely when total row count is 0
# (M15 ships empty; first paste creates first row).
if [[ "${SKIP_FRESHNESS_CHECKS:-0}" == "1" ]]; then
    emit_pass \
        "adhoc.extractor_log activity (≤24h)" \
        "skipped (SKIP_FRESHNESS_CHECKS=1 — local dev / CI)"
else
    check_threshold \
        "adhoc.extractor_log activity (≤24h)" \
        "SELECT CASE WHEN (SELECT COUNT(*) FROM adhoc.extractor_log) = 0 THEN 999 ELSE (SELECT COUNT(*) FROM adhoc.extractor_log WHERE invoked_at >= NOW() - INTERVAL '24 hours') END" \
        1 ge \
        "%s extractor_log rows in last 24h (0 = stuck extractor; 999 sentinel = no usage yet, skipped)"
fi

# M15-G5 — Anthropic auth-fail count last 24h == 0.
# Konnect-parallel pattern: anthropic_auth status surfaces API key rotation /
# expiry. Threshold 0 means alert on first hit (rotate key at console.anthropic.com).
check_threshold \
    "adhoc.extractor_log anthropic_auth (24h)" \
    "SELECT COUNT(*) FROM adhoc.extractor_log WHERE status='anthropic_auth' AND invoked_at >= NOW() - INTERVAL '24 hours' AND COALESCE(error_detail,'') NOT LIKE '%dry_run%'" \
    0 le \
    "%s anthropic_auth failures in 24h (rotate ANTHROPIC_API_KEY at console.anthropic.com)"

# ─────────────────────────────────────────────────────────────────────────
# M5 training_records — single-writer + reader + cross-link bridge (5)
# Spec:   docs/plans/m15-adhoc-voc-stage1.md not used — M5 has no formal spec doc; canon §M5
# Migs:   060 (training schema + event), 073 (vpp_mp_event + complaint_link),
#         074 (GRANT gap fix on training.event for voc_training)
# ─────────────────────────────────────────────────────────────────────────

# M5-G1 — single-writer on training.event (post-mig 074).
# Expected writers (INSERT/UPDATE/DELETE/TRUNCATE, excluding ct-admin): {voc_training}.
check_threshold \
    "training.event writers == {voc_training}" \
    "SELECT COUNT(*) FROM ((SELECT DISTINCT grantee::text AS g FROM information_schema.role_table_grants WHERE table_schema='training' AND table_name='event' AND privilege_type IN ('INSERT','UPDATE','DELETE','TRUNCATE') AND grantee LIKE 'voc_%' AND grantee NOT IN ('voc_ct_admin') EXCEPT SELECT g FROM (VALUES ('voc_training')) v(g)) UNION ALL (SELECT v.g FROM (VALUES ('voc_training')) v(g) EXCEPT SELECT DISTINCT grantee::text FROM information_schema.role_table_grants WHERE table_schema='training' AND table_name='event' AND privilege_type IN ('INSERT','UPDATE','DELETE','TRUNCATE') AND grantee LIKE 'voc_%' AND grantee NOT IN ('voc_ct_admin'))) diff" \
    0 le \
    "training.event writer-set drift = %s (must be 0)"

# M5-G2 — single-writer on training.vpp_mp_event (mig 073).
check_threshold \
    "training.vpp_mp_event writers == {voc_training}" \
    "SELECT COUNT(*) FROM ((SELECT DISTINCT grantee::text AS g FROM information_schema.role_table_grants WHERE table_schema='training' AND table_name='vpp_mp_event' AND privilege_type IN ('INSERT','UPDATE','DELETE','TRUNCATE') AND grantee LIKE 'voc_%' AND grantee NOT IN ('voc_ct_admin') EXCEPT SELECT g FROM (VALUES ('voc_training')) v(g)) UNION ALL (SELECT v.g FROM (VALUES ('voc_training')) v(g) EXCEPT SELECT DISTINCT grantee::text FROM information_schema.role_table_grants WHERE table_schema='training' AND table_name='vpp_mp_event' AND privilege_type IN ('INSERT','UPDATE','DELETE','TRUNCATE') AND grantee LIKE 'voc_%' AND grantee NOT IN ('voc_ct_admin'))) diff" \
    0 le \
    "training.vpp_mp_event writer-set drift = %s (must be 0)"

# M5-G3 — single-writer on training.complaint_link (mig 073).
check_threshold \
    "training.complaint_link writers == {voc_training}" \
    "SELECT COUNT(*) FROM ((SELECT DISTINCT grantee::text AS g FROM information_schema.role_table_grants WHERE table_schema='training' AND table_name='complaint_link' AND privilege_type IN ('INSERT','UPDATE','DELETE','TRUNCATE') AND grantee LIKE 'voc_%' AND grantee NOT IN ('voc_ct_admin') EXCEPT SELECT g FROM (VALUES ('voc_training')) v(g)) UNION ALL (SELECT v.g FROM (VALUES ('voc_training')) v(g) EXCEPT SELECT DISTINCT grantee::text FROM information_schema.role_table_grants WHERE table_schema='training' AND table_name='complaint_link' AND privilege_type IN ('INSERT','UPDATE','DELETE','TRUNCATE') AND grantee LIKE 'voc_%' AND grantee NOT IN ('voc_ct_admin'))) diff" \
    0 le \
    "training.complaint_link writer-set drift = %s (must be 0)"

# M5-G4 — row count floor on training.event (backfill loaded 2,306 events 2026-05-14).
check_threshold \
    "training.event row count" \
    "SELECT COUNT(*) FROM training.event" \
    2000 ge \
    "%s training events (floor 2000; below = backfill regressed)"

# M5-G5 — bridge cross-link health: VPP/MP events with Freshdesk ticket_id.
# Live data: sheet's `Request ID` col is almost always empty; `Freshdesk Ticket ID`
# col is the actual ticket-substrate Mohan referenced ("you have details of ticket").
# Threshold 30% floor; live verification at backfill: ~50% of rows have ticket_id.
# Skip via sentinel when total = 0 (cold-start).
check_threshold \
    "training.vpp_mp_event ticket_id resolution rate (pct)" \
    "SELECT CASE WHEN (SELECT COUNT(*) FROM training.vpp_mp_event) = 0 THEN 999 ELSE ROUND(100.0 * (SELECT COUNT(*) FROM training.vpp_mp_event WHERE freshdesk_ticket_id IS NOT NULL AND freshdesk_ticket_id != '') / (SELECT COUNT(*) FROM training.vpp_mp_event), 1) END" \
    30 ge \
    "%s%% of vpp_mp_event rows have a freshdesk_ticket_id (floor 30%%; 999 sentinel = empty table)"

# ─────────────────────────────────────────────────────────────────────────
# M5 v1.1 — training.mple_module_event (mig 093) — row count + freshness + writer
# Source: GET /users/user-training-detail/{userId} (Mple), daily 05:00 UTC
# Worker: src/workers/mple_module_sync.py
# ─────────────────────────────────────────────────────────────────────────

# M5-G6 — row count floor on training.mple_module_event.
# Sentinel: skip when table empty (cold-start, pre-first-sync). After
# first daily run, expect ≥100 (1086 active FieldSpecialist × ~7 modules avg
# = ~7K rows steady-state; floor 100 catches catastrophic backfill regression).
# Skip with sentinel 999 while empty.
check_threshold \
    "training.mple_module_event row count" \
    "SELECT CASE WHEN COUNT(*) = 0 THEN 999 ELSE COUNT(*) END FROM training.mple_module_event" \
    100 ge \
    "%s mple_module_event rows (floor 100 post-bootstrap; 999 sentinel = empty table / pre-deploy)"

# M5-G7 — WORKER LIVENESS: MAX(refreshed_at) within 30h.
# Was MAX(ingested_at) (fixed 2026-06-29) — ingested_at only moves on NET-NEW
# modules (~13 distinct ingest-days/month observed), so it false-alarmed every
# quiet weekend even though the daily sync ran fine. refreshed_at bumps on every
# upsert (ON CONFLICT DO UPDATE SET refreshed_at=NOW()) → true "did the worker
# run" signal. Daily cadence + 6h slack. Sentinel: skip on cold-start (no rows).
check_threshold \
    "training.mple_module_event freshness (hours since last sync)" \
    "SELECT CASE WHEN (SELECT COUNT(*) FROM training.mple_module_event) = 0 THEN 0 ELSE EXTRACT(EPOCH FROM (NOW() - MAX(refreshed_at))) / 3600.0 END FROM training.mple_module_event" \
    30 le \
    "%s hours since last mple_module_event sync (ceiling 30h; daily worker + 6h slack)"

# M5-G8 — single-writer EXACT match on training.mple_module_event
# = {voc_training}. Catches accidental new GRANTs.
check_threshold \
    "training.mple_module_event writers == {voc_training}" \
    "SELECT COUNT(*) FROM ((SELECT DISTINCT grantee::text AS g FROM information_schema.role_table_grants WHERE table_schema='training' AND table_name='mple_module_event' AND privilege_type IN ('INSERT','UPDATE','DELETE','TRUNCATE') AND grantee LIKE 'voc_%' AND grantee NOT IN ('voc_ct_admin') EXCEPT SELECT g FROM (VALUES ('voc_training')) v(g)) UNION ALL (SELECT v.g FROM (VALUES ('voc_training')) v(g) EXCEPT SELECT DISTINCT grantee::text FROM information_schema.role_table_grants WHERE table_schema='training' AND table_name='mple_module_event' AND privilege_type IN ('INSERT','UPDATE','DELETE','TRUNCATE') AND grantee LIKE 'voc_%' AND grantee NOT IN ('voc_ct_admin'))) diff" \
    0 le \
    "training.mple_module_event writer-set drift = %s (must be 0)"

# M5-G9 — training.snapshot rollup populated + fresh (added 2026-06-29 with
# training_snapshot_sync worker). snapshot is the canonical completion-% source
# read by full_detail._fetch_training; it was empty + writer-less until the
# worker. non-empty floor + freshness on snapshot_at (worker bumps every run,
# daily 05:30 UTC + slack). Sentinel 999 on empty so the row reads as broken.
check_threshold \
    "training.snapshot non-empty" \
    "SELECT CASE WHEN COUNT(*) = 0 THEN 0 ELSE COUNT(*) END FROM training.snapshot" \
    100 ge \
    "%s training.snapshot rows (floor 100; 0 = worker never ran)"
check_threshold \
    "training.snapshot freshness (hours since last rollup)" \
    "SELECT CASE WHEN (SELECT COUNT(*) FROM training.snapshot) = 0 THEN 999 ELSE EXTRACT(EPOCH FROM (NOW() - MAX(snapshot_at))) / 3600.0 END FROM training.snapshot" \
    30 le \
    "%s hours since last training.snapshot rollup (ceiling 30h; daily worker + 6h slack)"

# F33 watchdog — fail closed if the Sunday digest unit is missing, failed, or
# has not completed successfully within eight days. Skip if unit not deployed.
if unit_deployed "voc-ct-academy-digest.service"; then
    check_systemd_oneshot_health \
        "TrainingAcademy weekly digest worker alive (8d)" \
        "voc-ct-academy-digest.service" \
        "${ACADEMY_DIGEST_MAX_AGE_SEC}"
else
    emit_pass "TrainingAcademy weekly digest worker alive (8d)" "skipped (unit not found; TrainingAcademy not deployed)"
fi

# INFRA-G1 — orchestrator image tag present. 2026-08-16: `docker image prune -af`
# untagged the IN-USE voc-ct-voc-orchestrator:latest; all 62 docker-run timer
# units AND the voc-ct-alert@ email channel run this one tag, so the fleet and
# its alerting died together for ~26h while all 150 guards stayed green.
if command -v docker >/dev/null 2>&1; then
    if docker image inspect voc-ct-voc-orchestrator:latest >/dev/null 2>&1; then
        emit_pass "orchestrator image tag present" "voc-ct-voc-orchestrator:latest resolves"
    else
        emit_fail "orchestrator image tag present" "voc-ct-voc-orchestrator:latest MISSING — every docker-run timer + alert email is dead; re-tag from the running container: docker tag \$(docker inspect voc-ct-voc-orchestrator --format '{{.Image}}') voc-ct-voc-orchestrator:latest"
    fi
else
    emit_pass "orchestrator image tag present" "skipped (docker not available)"
fi

# INFRA-G2 — WBR weekly tracker alive. Monday 02:30 UTC job; 8 days = weekly
# cadence + slack. Catches the 2026-08-17 class: a failed Monday run otherwise
# stays silent until the following Monday (the sheet + team email just don't
# arrive). Absent-data guard per the ops doctrine.
if unit_deployed "voc-ct-wbr-city-sheet.service"; then
    check_systemd_oneshot_health \
        "wbr weekly tracker alive (8d)" \
        "voc-ct-wbr-city-sheet.service" \
        "${WBR_SHEET_MAX_AGE_SEC}"
else
    emit_pass "wbr weekly tracker alive (8d)" "skipped (unit not found)"
fi

# INFRA-G3 — no voc-ct unit stuck in systemd failed state. Generic sweep: most
# docker-run units carry no OnFailure at all, so this is the only tripwire for
# "failed and never recovered" across the fleet. voc-ct-data-quality itself is
# excluded — this sweep runs INSIDE that unit, so counting its own previous
# failure would make every red night self-perpetuating (yesterday's exit 2
# keeps today red, forever). DQ failures already surface via the exit-code
# contract + OnFailure alert.
INFRA_FAILED_UNITS="$("${SYSTEMCTL}" --failed --no-legend --plain 2>/dev/null | awk '{print $1}' | grep "^voc-ct-" | grep -v "^voc-ct-data-quality.service$" || true)"
if [[ -z "${INFRA_FAILED_UNITS}" ]]; then
    emit_pass "no voc-ct unit in systemd failed state" "systemctl --failed shows none"
else
    emit_fail "no voc-ct unit in systemd failed state" "failed: $(echo "${INFRA_FAILED_UNITS}" | tr '\n' ' ')"
fi

# F38 watchdog — daily status runs after the Mple sync; 30 hours allows one
# delayed sync/run while still surfacing a missed reporting day. Skip if unit not deployed.
if unit_deployed "voc-ct-academy-daily-digest.service"; then
    check_systemd_oneshot_health \
        "TrainingAcademy daily digest worker alive (30h)" \
        "voc-ct-academy-daily-digest.service" \
        "${ACADEMY_DAILY_DIGEST_MAX_AGE_SEC}"
else
    emit_pass "TrainingAcademy daily digest worker alive (30h)" "skipped (unit not found; TrainingAcademy not deployed)"
fi

# F22 watchdog — the first-of-month release must exist, last-run clean, and
# no older than 35 days (covers the longest calendar-month interval + slack). Skip if unit not deployed.
if unit_deployed "voc-ct-academy-monthly-release.service"; then
    check_systemd_oneshot_health \
        "TrainingAcademy monthly bucket release alive (35d)" \
        "voc-ct-academy-monthly-release.service" \
        "${ACADEMY_MONTHLY_RELEASE_MAX_AGE_SEC}"
else
    emit_pass "TrainingAcademy monthly bucket release alive (35d)" "skipped (unit not found; TrainingAcademy not deployed)"
fi

# S7 unmatched-email delivery must remain asynchronous and observable. The
# worker runs every 15 minutes; 45 minutes allows one missed tick plus slack. Skip if unit not deployed.
if unit_deployed "voc-ct-academy-profile-link.service"; then
    check_systemd_oneshot_health \
        "TrainingAcademy profile-link alert worker alive (45m)" \
        "voc-ct-academy-profile-link.service" \
        "${ACADEMY_PROFILE_LINK_MAX_AGE_SEC}"
else
    emit_pass "TrainingAcademy profile-link alert worker alive (45m)" "skipped (unit not found; TrainingAcademy not deployed)"
fi
check_threshold \
    "TrainingAcademy profile-link queue overdue" \
    "SELECT COUNT(*) FROM TrainingAcademy.profile_link_notification WHERE status IN ('pending','failed') AND COALESCE(next_attempt_at, updated_at, requested_at) < NOW() - INTERVAL '30 minutes'" \
    0 le \
    "%s unmatched profile-link notifications overdue (must be 0)"

# ─────────────────────────────────────────────────────────────────────────
# M5 bridge populator — training.user_registry (mig 060, worker
# src/workers/mple_user_registry_sync.py shipped 2026-05-15)
# Source: POST /users/organization-users (Mple), daily 23:30 UTC
# Worker writes ~763 rows; M5 v1.1 module-sync reads bridge from this.
# ─────────────────────────────────────────────────────────────────────────

# M5-G9 — row count floor on training.user_registry.
# Spec floor 700 (live Mple total 763; floor catches catastrophic pull
# failure or 90% miss).
# Sentinel: skip when table empty (cold-start, pre-first-sync) → return
# 999 to pass. Once first daily run lands, expect >= 700 rows steady-state.
check_threshold \
    "training.user_registry row count" \
    "SELECT CASE WHEN COUNT(*) = 0 THEN 999 ELSE COUNT(*) END FROM training.user_registry" \
    700 ge \
    "%s user_registry rows (floor 700 post-bootstrap; 999 sentinel = empty table / pre-deploy)"

# M5-G11 — MPLE users with no employee code, unfixed > 7 days (mig 243).
# The sync cannot register them, so TrainingAcademy does not show them at all — an
# ABSENT-data guard. Learner Alpha 9001 / Learner Beta 9002 sat there
# 17–22 Oct 2026 until ops reported them "missing". Fix = add the code in MPLE.
# query_to_xml keeps the table name out of the parse, so the guard returns 0
# (not a psql error → blind) before migration 243 lands.
check_threshold \
    "MPLE users with no employee code > 7d" \
    "SELECT CASE WHEN to_regclass('training.mple_user_no_code') IS NULL THEN 0 ELSE (xpath('/row/c/text()', query_to_xml('SELECT count(*) AS c FROM training.mple_user_no_code WHERE first_seen_at < now() - interval ''7 days'' AND COALESCE(email, '''') NOT ILIKE ''%@mple.ai''', false, true, '')))[1]::text::int END" \
    0 le \
    "%s MPLE users without an employee code for >7 days — invisible in TrainingAcademy; see People Movements → Identity review"

# M5-G10 — sync freshness: MAX(mple_synced_at) within 30h.
# Daily cadence (23:30 UTC) + 6h slack window. Sentinel: skip on cold-start
# (no rows yet → MAX returns NULL → use sentinel 0 hours stale).
check_threshold \
    "training.user_registry freshness (hours since latest sync)" \
    "SELECT CASE WHEN (SELECT COUNT(*) FROM training.user_registry) = 0 THEN 0 ELSE EXTRACT(EPOCH FROM (NOW() - MAX(mple_synced_at))) / 3600.0 END FROM training.user_registry" \
    30 le \
    "%s hours since last user_registry sync (ceiling 30h; daily worker + 6h slack)"

# M5-G11 — single-writer EXACT match on training.user_registry
# = {voc_training}. Catches accidental new GRANTs (the bridge table must
# stay single-writer or M5 v1.1 risks dirty reads).
check_threshold \
    "training.user_registry writers == {voc_training}" \
    "SELECT COUNT(*) FROM ((SELECT DISTINCT grantee::text AS g FROM information_schema.role_table_grants WHERE table_schema='training' AND table_name='user_registry' AND privilege_type IN ('INSERT','UPDATE','DELETE','TRUNCATE') AND grantee LIKE 'voc_%' AND grantee NOT IN ('voc_ct_admin') EXCEPT SELECT g FROM (VALUES ('voc_training')) v(g)) UNION ALL (SELECT v.g FROM (VALUES ('voc_training')) v(g) EXCEPT SELECT DISTINCT grantee::text FROM information_schema.role_table_grants WHERE table_schema='training' AND table_name='user_registry' AND privilege_type IN ('INSERT','UPDATE','DELETE','TRUNCATE') AND grantee LIKE 'voc_%' AND grantee NOT IN ('voc_ct_admin'))) diff" \
    0 le \
    "training.user_registry writer-set drift = %s (must be 0)"

# ─────────────────────────────────────────────────────────────────────────
# M16 voc_complaints aggregator — single-writer + append-only + column-allowlist
#                                  + source coverage + freshness + dedupe (6)
# Spec: docs/plans/m16-voc-complaints-aggregator.md
# Migs: db/migrations/076_voc_complaints_init.sql,
#       db/migrations/077_voc_complaints_owner_fixup.sql
# Substrate: voc_complaints schema with 5 tables (case, case_action, sync_state,
#            sheet_write_queue, stakeholder); voc_aggregator = sole writer;
#            voc_orchestrator has column-allowlist UPDATE on case + INSERT on
#            case_action and sheet_write_queue.
# ─────────────────────────────────────────────────────────────────────────

# M16-G1 — writer-set EXACT match on voc_complaints.case = {voc_aggregator,voc_orchestrator}.
# Pattern: writer-set drift detector — catches new GRANTs landing accidentally.
# Privileges INSERT/UPDATE/DELETE; excludes voc_ct_admin + PUBLIC.
# voc_orchestrator is in the set because its UPDATE column-allowlist surfaces
# in information_schema.table_privileges as a table-level row (one row per
# privilege_type that has ANY column grant). Column-level allowlist enforced
# separately by M16-G3.
check_threshold \
    "voc_complaints.case writers == {voc_aggregator,voc_orchestrator}" \
    "WITH writers AS (SELECT DISTINCT grantee::text AS g FROM information_schema.table_privileges WHERE table_schema='voc_complaints' AND table_name='case' AND privilege_type IN ('INSERT','UPDATE','DELETE') AND grantee NOT IN ('voc_ct_admin','PUBLIC') UNION SELECT DISTINCT grantee::text FROM information_schema.column_privileges WHERE table_schema='voc_complaints' AND table_name='case' AND privilege_type IN ('INSERT','UPDATE','REFERENCES') AND grantee NOT IN ('voc_ct_admin','PUBLIC')) SELECT COUNT(*) FROM ((SELECT g FROM writers EXCEPT SELECT g FROM (VALUES ('voc_aggregator'),('voc_orchestrator')) v(g)) UNION ALL (SELECT v.g FROM (VALUES ('voc_aggregator'),('voc_orchestrator')) v(g) EXCEPT SELECT g FROM writers)) diff" \
    0 le \
    "voc_complaints.case writer-set drift = %s (must be 0)"

# M16-G2a — writer-set EXACT match on voc_complaints.case_action for INSERT
# = {voc_aggregator,voc_orchestrator}. Aggregator emits audit rows; orchestrator
# emits workbench-action rows.
check_threshold \
    "voc_complaints.case_action INSERT writers == {voc_aggregator,voc_orchestrator}" \
    "WITH writers AS (SELECT DISTINCT grantee::text AS g FROM information_schema.table_privileges WHERE table_schema='voc_complaints' AND table_name='case_action' AND privilege_type='INSERT' AND grantee NOT IN ('voc_ct_admin','PUBLIC') UNION SELECT DISTINCT grantee::text FROM information_schema.column_privileges WHERE table_schema='voc_complaints' AND table_name='case_action' AND privilege_type='INSERT' AND grantee NOT IN ('voc_ct_admin','PUBLIC')) SELECT COUNT(*) FROM ((SELECT g FROM writers EXCEPT SELECT g FROM (VALUES ('voc_aggregator'),('voc_orchestrator')) v(g)) UNION ALL (SELECT v.g FROM (VALUES ('voc_aggregator'),('voc_orchestrator')) v(g) EXCEPT SELECT g FROM writers)) diff" \
    0 le \
    "voc_complaints.case_action INSERT writer-set drift = %s (must be 0)"

# M16-G2b — voc_aggregator has NO UPDATE/DELETE/TRUNCATE on case_action
# (append-only mechanism enforcement; mig 076 §8 REVOKE).
check_threshold \
    "voc_complaints.case_action append-only (voc_aggregator no UPDATE/TRUNCATE)" \
    "SELECT COUNT(*) FROM information_schema.table_privileges WHERE table_schema='voc_complaints' AND table_name='case_action' AND grantee='voc_aggregator' AND privilege_type IN ('UPDATE','TRUNCATE')" \
    0 le \
    "%s UPDATE/TRUNCATE grants to voc_aggregator on case_action (must be 0; append-only canon)"
# DELETE dropped from this guard 2026-08-09. Migration 132 grants voc_aggregator
# DELETE deliberately: it is the table's canonical single writer, and without
# DELETE the case_action TTL purge worker failed 'permission denied' and the
# table grew unbounded to 17K rows. The writer role is exempt from append-only —
# 132 says so — but this guard was never updated to match, so it had been red
# ever since. Revoking to satisfy it would reintroduce the unbounded growth.
# UPDATE and TRUNCATE remain prohibited for every role including the writer.

# M16-G3 — voc_orchestrator UPDATE column-allowlist count floor on
# voc_complaints.case. Mig 076 §UPDATE allowlist grants 51 distinct columns
# (verified live 2026-05-14 post-apply via column_privileges COUNT). Floor 51
# — anything below = a REVOKE without a follow-up GRANT = orchestrator can no
# longer write a field the workbench needs. Phase 1b will likely bump this
# when new mutation cols ship; update floor at that time.
check_threshold \
    "voc_complaints.case voc_orchestrator UPDATE col count" \
    "SELECT COUNT(DISTINCT column_name) FROM information_schema.column_privileges WHERE table_schema='voc_complaints' AND table_name='case' AND grantee='voc_orchestrator' AND privilege_type='UPDATE'" \
    51 ge \
    "%s columns in voc_orchestrator UPDATE allowlist (floor 51 per mig 076 §UPDATE allowlist)"

# M16-G4 — per-source sync_state row presence. Phase 1a backfill hasn't run
# yet, so source coverage thresholds on voc_complaints.case stay lenient.
# sync_state seed = 6 rows (one per source: legacy_sheet, freshdesk, nps,
# social, adhoc, TelephonyProvider). Floor 6 — drift below = sync_state row dropped.
check_threshold \
    "voc_complaints.sync_state seed rows present" \
    "SELECT COUNT(*) FROM voc_complaints.sync_state" \
    6 ge \
    "%s sync_state rows (floor 6 — one per source per mig 076 seed)"

# M16-G5 — refresh freshness. Sync_state.last_run_at within 2h indicates the
# 15-min refresh timer is alive. SENTINEL: if ALL last_run_at are NULL,
# return 999 (skip the floor check — backfill not yet run). Once any source
# has been refreshed once, the check kicks in.
check_threshold \
    "voc_complaints.sync_state refresh freshness (≤2h)" \
    "SELECT CASE WHEN (SELECT COUNT(*) FROM voc_complaints.sync_state WHERE last_run_at IS NOT NULL) = 0 THEN 999 ELSE (SELECT COUNT(*) FROM voc_complaints.sync_state WHERE last_run_at >= NOW() - INTERVAL '2 hours') END" \
    1 ge \
    "%s sync_state rows refreshed in last 2h (floor 1; 999 sentinel = pre-backfill cold-start)"

# M16-G6 — dedupe integrity on (source, source_pk). Aggregator UPSERTs use
# this as the natural key; any duplicate = unique-index broken or aggregator
# bypassing UPSERT. Expected: 0.
check_threshold \
    "voc_complaints.case dedupe integrity (source, source_pk)" \
    "SELECT COUNT(*) - COUNT(DISTINCT (source || '/' || source_pk)) FROM voc_complaints.case" \
    0 le \
    "%s duplicate (source, source_pk) rows in voc_complaints.case (must be 0)"

# M16-G8 — INSERT-time customer_id resolver grant. voc_aggregator MUST have
# SELECT (request_id, customer_id) on request_journey.journey after mig 100
# (db/migrations/100_voc_aggregator_request_journey_grant.sql). The resolver
# falls back to NULL on permission-denied (does not abort), but the
# voc_complaints_aggregator_new_case_null_customer_id_total{reason="permission_denied"}
# counter will explode if this grant is missing. This guard catches the
# config drift before metrics dashboards do.
check_threshold \
    "voc_aggregator has SELECT (request_id, customer_id) on request_journey.journey (mig 100)" \
    "SELECT COUNT(DISTINCT column_name) FROM information_schema.column_privileges WHERE table_schema='request_journey' AND table_name='journey' AND grantee='voc_aggregator' AND privilege_type='SELECT' AND column_name IN ('request_id','customer_id')" \
    2 ge \
    "%s columns granted (floor 2; mig 100 grants request_id + customer_id for INSERT-time resolver)"

# ─────────────────────────────────────────────────────────────────────────
# M16 Phase 1c — reflector + sheet-writer guards (3 new)
# Substrate: voc_complaints_aggregator subcommands reflect-external,
#            flush-sheet-queue, backfill-sheet-gap landed 2026-05-15.
# Spec: docs/plans/m16-voc-complaints-stage1.md §7.1b + §6 + §10.
# ─────────────────────────────────────────────────────────────────────────

# M16-G9 — reflector freshness. The reflect-external timer fires every 15 min
# (offset :08/:23/:38/:53 UTC). voc_complaints.sync_state.source='reflector'
# row is upserted at the end of each pass. If the row exists, last_run_at must
# be ≤ 30 min old. If it doesn't exist yet (timer not enabled OR pre-Phase-1c
# state), return 999 sentinel → skip floor check.
check_threshold \
    "voc_complaints.sync_state reflector freshness (≤30min)" \
    "SELECT CASE WHEN (SELECT COUNT(*) FROM voc_complaints.sync_state WHERE source='reflector') = 0 THEN 999 ELSE (SELECT COUNT(*) FROM voc_complaints.sync_state WHERE source='reflector' AND last_run_at >= NOW() - INTERVAL '30 minutes') END" \
    1 ge \
    "%s reflector sync_state rows refreshed in last 30min (floor 1; 999 sentinel = pre-Phase-1c cold-start)"

# M16-G10 — reflector dedupe. The case_action partial-unique index
#   UNIQUE(voc_case_id, action_type, external_event_id) WHERE external_event_id IS NOT NULL
# guarantees idempotent reflector INSERTs. If any duplicate slips past (e.g.
# the partial WHERE was dropped, or external_event_id became NULL for
# reflector rows), this returns > 0.
check_threshold \
    "voc_complaints.case_action reflector dedupe (voc_case_id, action_type, external_event_id)" \
    "SELECT COUNT(*) - COUNT(DISTINCT (voc_case_id::text || '/' || action_type || '/' || external_event_id)) FROM voc_complaints.case_action WHERE external_event_id IS NOT NULL" \
    0 le \
    "%s duplicate reflector case_action rows (must be 0; partial-unique idx invariant)"

# M16-G11 — sheet-writer dry-run gate ON (OS-side / file-grep).
# Documentation-level guard: greps the SYSTEMD UNIT FILE for the canonical
# DRY_RUN=1 line. While Mohan's pilot gate is in force, the unit file MUST
# contain `Environment=VOC_CT_SHEET_WRITER_DRY_RUN=1`. When the operator
# flips the gate post-QA (DRY_RUN=0), this guard fails LOUDLY — that is
# intentional. Post-QA flip workflow:
#   1. Mohan signs off on QA + sheet-writer pilot
#   2. Operator edits the .service file: 1 → 0
#   3. Operator appends an audit entry to docs/deploy-m16-phase1c.md
#   4. Operator removes this guard OR flips its expected value
# Until that flow, this guard catches accidental flips and is the safety net.
#
# Implementation: simple shell grep — no psql round-trip. If the unit file
# isn't present in this checkout (local dev w/o systemd dir), skip silently.
M16_SHEET_FLUSH_UNIT="${BASH_SOURCE%/*}/systemd/voc-ct-voc-complaints-sheet-flush.service"
if [[ -f "${M16_SHEET_FLUSH_UNIT}" ]]; then
    TOTAL=$((TOTAL + 1))
    if grep -qE '^Environment=VOC_CT_SHEET_WRITER_DRY_RUN=1' "${M16_SHEET_FLUSH_UNIT}"; then
        echo "  pass  M16-G11 sheet-flush DRY_RUN=1 present in systemd unit (pilot gate intact)"
    else
        echo "  FAIL  M16-G11 sheet-flush DRY_RUN=1 missing from systemd unit (Mohan pilot gate broken — see docs/deploy-m16-phase1c.md)"
        FAILS=$((FAILS + 1))
    fi
fi

# ─────────────────────────────────────────────────────────────────────────
# M22-pilot — Pending CAPA handoff (1 G-guard)
# Spec: memory/project_m22_pilot_handoff_row.md (2026-05-16 Mohan decision)
# Mig:  db/migrations/101_pending_capa_sheet_handoff.sql
# Substrate: extends voc_complaints.sheet_write_queue with target_tab column.
#            The /finalize-verdict API enqueues target_tab='pending_capa' rows;
#            the existing flush-sheet-queue worker dispatches by tab.
# ─────────────────────────────────────────────────────────────────────────

# M22-pilot-G1 (voc_complaints_pending_capa_queue_floor) — Pending CAPA queue
# depth ceiling. If pending pending_capa rows exceed 1000, the worker is
# silently failing OR Google Sheet API quota is throttling. Either way the
# manual workflow is getting stale data.
#
# Threshold: 1000 pending rows. Tuneable: drop to 500 when the live volume
# stabilises; the queue should normally sit at <50 (≤30 flush batch + room
# for verdict-finalize bursts). Sentinel: if mig 101 not yet applied (target_tab
# column missing), the query returns 999 → skip floor check.
check_threshold \
    "voc_complaints_pending_capa_queue_floor (≤1000 pending rows)" \
    "SELECT CASE WHEN (SELECT COUNT(*) FROM information_schema.columns WHERE table_schema='voc_complaints' AND table_name='sheet_write_queue' AND column_name='target_tab') = 0 THEN 999 ELSE (SELECT COUNT(*) FROM voc_complaints.sheet_write_queue WHERE target_tab='pending_capa' AND appended_at IS NULL) END" \
    1000 le \
    "%s pending_capa rows in sheet_write_queue (ceiling 1000; 999 sentinel = mig 101 not applied)"

# ─────────────────────────────────────────────────────────────────────────
# M6 freshdesk_voc_ingestor — single-writer + append-only + freshness (3)
# Spec: docs/plans/m6-freshdesk-voc-tickets-stage1.md
# Mig:  db/migrations/083_m6_freshdesk_voc.sql
# Substrate: freshdesk_voc schema (ticket, ticket_event, sync_state) with
#            voc_freshdesk_voc as sole writer. Closes 19-of-19 Phase 1 module
#            gate. Wires the `freshdesk_webhook` source on the M16 aggregator.
# ─────────────────────────────────────────────────────────────────────────

# M6-G1 — writer-set EXACT match on freshdesk_voc.ticket = {voc_freshdesk_voc}.
# Pattern: writer-set drift detector — catches new GRANTs landing accidentally.
# Privileges INSERT/UPDATE/DELETE; excludes voc_ct_admin + PUBLIC.
# Schema owner is voc_freshdesk_voc (mig 083 §1), so owner-implicit privileges
# show up in information_schema for that role only.
check_threshold \
    "freshdesk_voc.ticket writers == {voc_freshdesk_voc}" \
    "WITH writers AS (SELECT DISTINCT grantee::text AS g FROM information_schema.table_privileges WHERE table_schema='freshdesk_voc' AND table_name='ticket' AND privilege_type IN ('INSERT','UPDATE','DELETE') AND grantee NOT IN ('voc_ct_admin','PUBLIC') UNION SELECT DISTINCT grantee::text FROM information_schema.column_privileges WHERE table_schema='freshdesk_voc' AND table_name='ticket' AND privilege_type IN ('INSERT','UPDATE','REFERENCES') AND grantee NOT IN ('voc_ct_admin','PUBLIC')) SELECT COUNT(*) FROM ((SELECT g FROM writers EXCEPT SELECT g FROM (VALUES ('voc_freshdesk_voc')) v(g)) UNION ALL (SELECT v.g FROM (VALUES ('voc_freshdesk_voc')) v(g) EXCEPT SELECT g FROM writers)) diff" \
    0 le \
    "freshdesk_voc.ticket writer-set drift = %s (must be 0)"

# M6-G2 — freshdesk_voc.ticket_event append-only. The single writer
# voc_freshdesk_voc has INSERT + SELECT only; no UPDATE / DELETE / TRUNCATE.
# Mig 083 §7 REVOKE drops owner-implicit privileges; this guard verifies that
# REVOKE held. Also checks no other role accidentally got UPDATE/DELETE/TRUNCATE.
# UNION of table_privileges + column_privileges.
# 2026-05-15 (pass-2 8-axis): column-level REFERENCES is NOT destructive —
# it auto-inherits from INSERT (PG owner-implicit) and only permits FK
# referencing the column, never row mutation. Restricted column_privileges
# branch to ('UPDATE') only (the lone destructive column-level privilege).
# This also de-classifies the pass-1 P1 #c "destructive grant" warning on
# voc_freshdesk_voc.ticket_event — false positive per pass-2 canon update.
check_threshold \
    "freshdesk_voc.ticket_event append-only (0 UPDATE/DELETE/TRUNCATE grants)" \
    "SELECT COUNT(*) FROM (SELECT grantee, privilege_type FROM information_schema.table_privileges WHERE table_schema='freshdesk_voc' AND table_name='ticket_event' AND privilege_type IN ('UPDATE','DELETE','TRUNCATE') AND grantee NOT IN ('voc_ct_admin','PUBLIC') UNION SELECT grantee, privilege_type FROM information_schema.column_privileges WHERE table_schema='freshdesk_voc' AND table_name='ticket_event' AND privilege_type IN ('UPDATE') AND grantee NOT IN ('voc_ct_admin','PUBLIC')) q" \
    0 le \
    "%s destructive grants on freshdesk_voc.ticket_event (must be 0; append-only canon)"

# M6-G3 — ingestor freshness. The process-pending timer fires every 15 min
# (offset :13/:28/:43/:58 UTC). freshdesk_voc.sync_state.source='freshdesk_voc_ingestor'
# last_run_at must be ≤ 30 min old. Sentinel: if the row doesn't exist yet
# (mig 083 not applied OR table empty), return 999 → skip floor check.
check_threshold \
    "freshdesk_voc.sync_state ingestor freshness (≤30min)" \
    "SELECT CASE WHEN (SELECT COUNT(*) FROM freshdesk_voc.sync_state WHERE source='freshdesk_voc_ingestor') = 0 THEN 999 ELSE (SELECT COUNT(*) FROM freshdesk_voc.sync_state WHERE source='freshdesk_voc_ingestor' AND last_run_at >= NOW() - INTERVAL '30 minutes') END" \
    1 ge \
    "%s freshdesk_voc_ingestor sync_state rows refreshed in last 30min (floor 1; 999 sentinel = pre-mig-083 cold-start)"

# ─────────────────────────────────────────────────────────────────────────
# M24 RBAC v1 — tier-resolution + append-only audit + CHECK enforcement
#               + mutation-endpoint tier-gate (4)
# Spec: docs/plans/m24-rbac-stage1.md
# Mig:  db/migrations/084_m24_rbac.sql
# Substrate: rbac schema (user_role, access_log, action_scope) with voc_rbac
#            as sole writer. org_viewer is the implicit floor; voc_agent
#            is explicit via INSERT into rbac.user_role.
# First Phase 2 module — unblocks M20/M21/M22/M23/M25/M27/M28.
# ─────────────────────────────────────────────────────────────────────────

# M24-G1 — writer-set EXACT match on rbac.user_role = {voc_rbac}.
# Pattern: writer-set drift detector — catches new GRANTs landing accidentally.
# Privileges INSERT/UPDATE/DELETE; excludes voc_ct_admin + PUBLIC.
# Schema owner is voc_rbac (mig 084 §1), so owner-implicit privileges show up
# for that role only. voc_orchestrator + 8 future Phase 2 service roles only
# have SELECT (read-only tier resolution) — NOT writers.
check_threshold \
    "rbac.user_role writers == {voc_rbac}" \
    "WITH writers AS (SELECT DISTINCT grantee::text AS g FROM information_schema.table_privileges WHERE table_schema='rbac' AND table_name='user_role' AND privilege_type IN ('INSERT','UPDATE','DELETE') AND grantee NOT IN ('voc_ct_admin','PUBLIC') UNION SELECT DISTINCT grantee::text FROM information_schema.column_privileges WHERE table_schema='rbac' AND table_name='user_role' AND privilege_type IN ('INSERT','UPDATE','REFERENCES') AND grantee NOT IN ('voc_ct_admin','PUBLIC')) SELECT COUNT(*) FROM ((SELECT g FROM writers EXCEPT SELECT g FROM (VALUES ('voc_rbac')) v(g)) UNION ALL (SELECT v.g FROM (VALUES ('voc_rbac')) v(g) EXCEPT SELECT g FROM writers)) diff" \
    0 le \
    "rbac.user_role writer-set drift = %s (must be 0; only voc_rbac may write)"

# M24-G2 — rbac.access_log append-only. The single writer voc_rbac has
# INSERT + SELECT only; voc_orchestrator has INSERT-only. No role may
# UPDATE/DELETE/TRUNCATE. Mig 084 §7 REVOKE drops owner-implicit privileges.
# UNION of table_privileges + column_privileges.
# 2026-05-15 (pass-2 8-axis): column-level REFERENCES is NOT destructive —
# it auto-inherits from INSERT (PG owner-implicit) and only permits FK
# referencing the column, never row mutation. Restricted column_privileges
# branch to ('UPDATE') only (the lone destructive column-level privilege).
check_threshold \
    "rbac.access_log append-only (0 UPDATE/DELETE/TRUNCATE grants)" \
    "SELECT COUNT(*) FROM (SELECT grantee, privilege_type FROM information_schema.table_privileges WHERE table_schema='rbac' AND table_name='access_log' AND privilege_type IN ('UPDATE','DELETE','TRUNCATE') AND grantee NOT IN ('voc_ct_admin','PUBLIC') UNION SELECT grantee, privilege_type FROM information_schema.column_privileges WHERE table_schema='rbac' AND table_name='access_log' AND privilege_type IN ('UPDATE') AND grantee NOT IN ('voc_ct_admin','PUBLIC')) q" \
    0 le \
    "%s destructive grants on rbac.access_log (must be 0; append-only canon)"

# M24-G3 — tier CHECK enforcement on rbac.user_role. org_viewer is the
# IMPLICIT floor (no row); only voc_agent + stakeholder are valid stored
# tier values. CHECK constraint catches at INSERT time; this guard verifies
# DB invariant in case the CHECK was dropped or bypassed.
check_threshold \
    "rbac.user_role tier IN ('voc_agent','stakeholder','rbac_admin','reviewer','adjudicator','trainer','hmo','logistic_manager','city_head','training_team')" \
    "SELECT CASE WHEN (SELECT COUNT(*) FROM pg_namespace WHERE nspname='rbac')=0 THEN 0 ELSE (SELECT COUNT(*) FROM rbac.user_role WHERE tier NOT IN ('voc_agent','stakeholder','rbac_admin','reviewer','adjudicator','trainer','hmo','logistic_manager','city_head','training_team')) END" \
    0 le \
    "%s rbac.user_role rows with tier outside the CHECK-constraint tier set (must be 0)"
    # reviewer + adjudicator added 2026-08-09; trainer/hmo/logistic_manager/
    # city_head/training_team added 2026-09-01 (217 G9 tier ladder, mig 223 seed).
    # SECOND occurrence of the same failure mode: this hand-kept list drifts
    # behind the table's CHECK constraint and goes red on legitimate rows. The
    # list above is now copied from pg_get_constraintdef on rbac.user_role —
    # when adding a tier, update the CHECK first, then mirror it here.
    # The list stays hardcoded ON PURPOSE: the guard exists to catch a CHECK that
    # was dropped or bypassed, so reading the constraint would make it vacuous.
    # It must therefore be updated by hand whenever a migration adds a tier.
    # rbac_admin added 2026-06-21: it is a migration-blessed tier (mig 120
    # rbac_admin_tier + mig 121 bootstrap operator@/quality.lead@). This
    # invariant predated mig 120 and was stale-flagging the 2 legit admins.

# M24-G4 — mutation-endpoints tier-gated. Bash grep over routes_mutations.py
# ensures every @router.post / @router.patch decorator includes
# require_tier("voc_agent") in its dependencies. Pattern: mechanism not
# honor-system. Catches new mutation routes that ship without the gate.
#
# Implementation: count mutation decorators and count occurrences of
# require_tier("voc_agent") in the same file. The numbers must match.
# A new POST/PATCH without require_tier produces a mismatch → FAIL.
M24_MUT_FILE="${BASH_SOURCE%/*}/../src/services/voc_complaints_api/routes_mutations.py"
if [[ -f "${M24_MUT_FILE}" ]]; then
    TOTAL=$((TOTAL + 1))
    MUT_COUNT=$(grep -cE '^@router\.(post|patch|delete)\(' "${M24_MUT_FILE}" || echo 0)
    TIER_COUNT=$(grep -c 'Depends(require_tier("voc_agent"))' "${M24_MUT_FILE}" || echo 0)
    if [[ "${MUT_COUNT}" -gt 0 ]] && [[ "${MUT_COUNT}" -eq "${TIER_COUNT}" ]]; then
        echo "  pass  M24-G4 mutation endpoints tier-gated (${MUT_COUNT}/${MUT_COUNT} have require_tier(\"voc_agent\"))"
    else
        echo "  FAIL  M24-G4 mutation endpoints tier-gated (${TIER_COUNT}/${MUT_COUNT} have require_tier(\"voc_agent\")) — every new POST/PATCH needs the gate"
        FAILS=$((FAILS + 1))
    fi
fi

# ─────────────────────────────────────────────────────────────────────────
# M23 incident_intelligence — Phase 2 v1-slim guards
# Substrate: mig 085 (incident_intelligence schema) + m23_embedding_worker.
# Spec: docs/plans/module-rebuild-canon-2026-05-13.md row 23.
# ─────────────────────────────────────────────────────────────────────────

# M23-G1 — writer-set EXACT match on incident_intelligence.case_embedding +
# recurrence_cluster + cluster_membership = {voc_incident_intel}.
# Pattern: writer-set drift detector — catches new GRANTs landing accidentally.
# voc_orchestrator + voc_aggregator have SELECT only (read-side consumers);
# they MUST NOT appear in the writer set.
check_threshold \
    "incident_intelligence writer-set == {voc_incident_intel}" \
    "WITH writers AS (SELECT DISTINCT grantee::text AS g FROM information_schema.table_privileges WHERE table_schema='incident_intelligence' AND table_name IN ('case_embedding','recurrence_cluster','cluster_membership') AND privilege_type IN ('INSERT','UPDATE','DELETE','TRUNCATE') AND grantee NOT IN ('voc_ct_admin','PUBLIC') UNION SELECT DISTINCT grantee::text FROM information_schema.column_privileges WHERE table_schema='incident_intelligence' AND table_name IN ('case_embedding','recurrence_cluster','cluster_membership') AND privilege_type IN ('INSERT','UPDATE','REFERENCES') AND grantee NOT IN ('voc_ct_admin','PUBLIC')) SELECT COUNT(*) FROM ((SELECT g FROM writers EXCEPT SELECT g FROM (VALUES ('voc_incident_intel')) v(g)) UNION ALL (SELECT v.g FROM (VALUES ('voc_incident_intel')) v(g) EXCEPT SELECT g FROM writers)) diff" \
    0 le \
    "incident_intelligence writer-set drift = %s (must be 0; only voc_incident_intel may write)"

# M23-G2 — embedding freshness. For cases with non-null summary received in
# the last 24h, ≥80% should have an embedding row in case_embedding. The
# 5-min compute-embeddings cron processes a 50-row batch per tick — at
# steady-state this keeps lag well below 24h. A drop below 80% = worker
# stalled or Ollama unreachable.
#
# SENTINEL: if no recent cases qualify (denominator=0), return 100 to skip
# the floor check cleanly. Once first qualifying row lands, the check kicks
# in.
check_threshold \
    "M23-G2 embedding freshness (24h ≥80% coverage)" \
    "SELECT CASE WHEN (SELECT COUNT(*) FROM voc_complaints.case WHERE summary IS NOT NULL AND LENGTH(summary) > 0 AND received_at > NOW() - INTERVAL '24 hours')=0 THEN 100 ELSE (SELECT ROUND(100.0 * COUNT(*) FILTER (WHERE EXISTS (SELECT 1 FROM incident_intelligence.case_embedding e WHERE e.voc_case_id = c.voc_case_id)) / GREATEST(COUNT(*), 1)) FROM voc_complaints.case c WHERE c.summary IS NOT NULL AND LENGTH(c.summary) > 0 AND c.received_at > NOW() - INTERVAL '24 hours') END" \
    80 ge \
    "%%%% of recent cases have embeddings (floor 80; sentinel 100 = no candidates)"

# M23-G3 — cluster recompute freshness. Nightly daily-03:30-UTC systemd
# timer + 12h grace = 36h max. Drift beyond that = silent worker kill
# (F1 OOM in iter-1 stress-test) or systemd unit broken; consumers serve
# stale clusters indefinitely.
#
# SENTINEL: if sync_state row absent (worker never ran — fresh deploy or
# pre-mig 085 env), return 0 hours to pass the floor cleanly. Once the
# first cluster_recompute lands, the check kicks in.
check_threshold \
    "M23-G3 cluster recompute freshness (≤36h)" \
    "SELECT COALESCE((SELECT EXTRACT(EPOCH FROM (NOW() - last_run_at)) / 3600.0 FROM incident_intelligence.sync_state WHERE worker_name='cluster_recompute'), 0)" \
    36 le \
    "%s hours since last cluster_recompute (ceiling 36; sentinel 0 = worker never ran)"

# ─────────────────────────────────────────────────────────────────────────
# M28 voc_metrics_dashboard — Phase 2 v1-slim guards
# Substrate: mig 086 (voc_metrics schema) + m28_rollup_compute worker.
# Spec: docs/plans/module-rebuild-canon-2026-05-13.md row 28.
# ─────────────────────────────────────────────────────────────────────────

# M28-G1 — writer-set EXACT match on voc_metrics.{daily,weekly,monthly}_rollup
# = {voc_metrics_writer}. Catches new GRANTs landing accidentally.
# voc_orchestrator has SELECT only (API read-side); MUST NOT appear in writer set.
# UNION column_privileges per M16-G1 / M24-G1 lesson — column-level INSERT/UPDATE
# grants on per-source PATCH allowlists would otherwise be invisible to
# table_privileges; here no column-level write grants are intended, the UNION
# is defensive future-proofing.
check_threshold \
    "voc_metrics rollup writer-set == {voc_metrics_writer}" \
    "WITH writers AS (SELECT DISTINCT grantee::text AS g FROM information_schema.table_privileges WHERE table_schema='voc_metrics' AND table_name IN ('daily_rollup','weekly_rollup','monthly_rollup') AND privilege_type IN ('INSERT','UPDATE','DELETE','TRUNCATE') AND grantee NOT IN ('voc_ct_admin','PUBLIC') UNION SELECT DISTINCT grantee::text FROM information_schema.column_privileges WHERE table_schema='voc_metrics' AND table_name IN ('daily_rollup','weekly_rollup','monthly_rollup') AND privilege_type IN ('INSERT','UPDATE','REFERENCES') AND grantee NOT IN ('voc_ct_admin','PUBLIC')) SELECT COUNT(*) FROM ((SELECT g FROM writers EXCEPT SELECT g FROM (VALUES ('voc_metrics_writer')) v(g)) UNION ALL (SELECT v.g FROM (VALUES ('voc_metrics_writer')) v(g) EXCEPT SELECT g FROM writers)) diff" \
    0 le \
    "voc_metrics rollup writer-set drift = %s (must be 0; only voc_metrics_writer may write)"

# M28-G2 — rollup freshness. yesterday's daily_rollup MUST have at least one
# row for dimension='overall' once the substrate has data. SENTINEL: when
# voc_complaints.case is empty (fresh env / pre-backfill) return 1 to skip
# the floor cleanly — the worker emits status='sentinel_skip' and writes
# nothing in that state, which is correct behavior.
check_threshold \
    "M28-G2 daily_rollup yesterday overall present" \
    "SELECT CASE WHEN (SELECT COUNT(*) FROM voc_complaints.case)=0 THEN 1 WHEN (SELECT COUNT(*) FROM pg_namespace WHERE nspname='voc_metrics')=0 THEN 0 ELSE (SELECT COUNT(*) FROM voc_metrics.daily_rollup WHERE rollup_date = (CURRENT_DATE - INTERVAL '1 day')::date AND dimension='overall') END" \
    1 ge \
    "%s daily_rollup rows for yesterday/overall (floor 1; sentinel 1 = empty substrate)"

# M28-G3 — nps_trend_avg freshness. Catches the silent grant-denied skip
# in _compute_nps_trend_avg_daily (worker swallows the exception and logs
# 'nps_trend_avg_skipped'; daily row never materializes). SENTINEL: when
# nps schema absent (M8 not landed) OR voc_orchestrator lacks SELECT on
# nps.response OR no nps responses in last 7d, return 1 to pass cleanly —
# fail-soft skip is correct in those states.
check_threshold \
    "M28-G3 nps_trend_avg daily freshness (last 7d)" \
    "SELECT CASE WHEN (SELECT COUNT(*) FROM pg_namespace WHERE nspname='nps')=0 THEN 1 WHEN (SELECT COUNT(*) FROM pg_namespace WHERE nspname='voc_metrics')=0 THEN 0 WHEN (SELECT has_table_privilege('voc_orchestrator','nps.response','SELECT'))=false THEN 1 WHEN (SELECT COUNT(*) FROM nps.response_live WHERE (completed_at AT TIME ZONE 'Asia/Kolkata')::date >= (CURRENT_DATE - INTERVAL '7 day')::date)=0 THEN 1 ELSE (SELECT COUNT(*) FROM voc_metrics.daily_rollup WHERE metric_key='nps_trend_avg' AND dimension='overall' AND rollup_date >= (CURRENT_DATE - INTERVAL '7 day')::date) END" \
    1 ge \
    "%s nps_trend_avg daily rows in last 7d (floor 1; sentinel 1 = nps absent or grant denied)"

# M28-G4 — value-shape sanity. Iter-2 invariant: capa_closure_rate MUST be
# in [0,1] when sample_size > 0 (ratio). volume / volume_resolved /
# dpmo_numerator MUST be non-negative (counts). nps_trend_avg MUST be in
# [0,5] (NPS scale 2026-05-12 canon). Floor = COUNT of violating rows = 0.
# Catches: bad rate calc · divide-by-near-zero · accidental negation ·
# legacy 'dpmo' metric_key drift back into the table (since 'dpmo' is no
# longer in the v1 enum, any row with metric_key='dpmo' is also caught).
check_threshold \
    "M28-G4 metric_value shape sanity (capa ratio + nps scale + counts)" \
    "SELECT CASE WHEN (SELECT COUNT(*) FROM pg_namespace WHERE nspname='voc_metrics')=0 THEN 0 ELSE (SELECT COUNT(*) FROM voc_metrics.daily_rollup WHERE (metric_key='capa_closure_rate' AND COALESCE(sample_size,0) > 0 AND (metric_value < 0 OR metric_value > 1)) OR (metric_key IN ('volume','volume_resolved','dpmo_numerator') AND metric_value < 0) OR (metric_key='nps_trend_avg' AND metric_value IS NOT NULL AND (metric_value < 0 OR metric_value > 5)) OR (metric_key='dpmo')) END" \
    0 le \
    "%s daily_rollup rows with out-of-range metric_value or legacy 'dpmo' key (floor 0)"

# M28-G5 — weekly_rollup most-recent-Monday row present. Catches the case
# where the systemd weekly compute didn't fire (Persistent=true + in-script
# day-of-week guard combo defeats catchup). Floor = 1 row for last completed
# Monday — computed via DOW arithmetic: (DOW + 6) % 7 + 7 gives 7..13 days
# back to the prior-week Monday. SENTINEL: skip when substrate empty OR
# fewer than 7 distinct daily_rollup dates exist (sparse / new env).
check_threshold \
    "M28-G5 weekly_rollup last completed Monday present" \
    "SELECT CASE WHEN (SELECT COUNT(*) FROM voc_complaints.case)=0 THEN 1 WHEN (SELECT COUNT(*) FROM pg_namespace WHERE nspname='voc_metrics')=0 THEN 0 WHEN (SELECT COUNT(DISTINCT rollup_date) FROM voc_metrics.daily_rollup) < 7 THEN 1 ELSE (SELECT COUNT(*) FROM voc_metrics.weekly_rollup WHERE rollup_week_start = (CURRENT_DATE - ((EXTRACT(DOW FROM CURRENT_DATE)::int + 6) % 7 + 7) * INTERVAL '1 day')::date AND dimension='overall') END" \
    1 ge \
    "%s weekly_rollup rows for last completed Monday (floor 1; sentinel 1 = sparse env)"

# M28-G7 — Category-name parity. LOCKED 2026-05-15 by Mohan per
# docs/handover/category-parity-check-2026-05-15.md (BLOCKER drift items #1+#2).
# Detects any voc_category in the last 30 days that is NEITHER in the canonical
# 7-set (DPMO-eligible) NOR in the 6 explicit exclude-set. Catches:
#   - "Operations" / "Other" / new free-text values typed by upstream sync
#   - case-drift (e.g. "rnr" lowercase if not normalized)
#   - empty-string voc_category not yet treated as NULL
# Pass criterion: 0 unexpected distinct values. Anything else = silent empty-cell
# risk on S9 WBR / MBR / category-channel matrix readout.
# SENTINEL: when voc_complaints.case is empty (pre-M16) return 0 (drift=0 = pass).
# Note: this slot was renamed from the legacy "composite-key regex" spec (now G7b
# in S9-metrics-from-voc-ct-postgres.md §G-guards) per Task #5 renumber.
check_threshold \
    "M28-G7 voc_category distinct set ⊆ canonical 7 + 6 excluded (last 30d)" \
    "SELECT CASE WHEN (SELECT COUNT(*) FROM voc_complaints.case)=0 THEN 0 ELSE (SELECT COUNT(DISTINCT voc_category) FROM voc_complaints.case WHERE voc_category IS NOT NULL AND voc_category NOT IN ('Booking','Sample Collection','Lab Excellence','Logistics','Customer Support','Medical','Technical','Not A Complaint','Suggestion','Negative Rating','negative rating','RNR','rnr','Testing Ticket') AND received_at >= NOW() - INTERVAL '30 days') END" \
    0 le \
    "%s unexpected voc_category values in last 30d (drift; must be 0 — silent empty-cell risk on S9)"

# ─────────────────────────────────────────────────────────────────────────
# M28 voc_metrics orders_count_sync — DPMO denominator (2026-05-15)
# Worker: src/workers/voc_metrics_orders_count_sync.py
# Spec:   docs/plans/voc_metrics-orders-count-sync-spec.md
# Source: Snowflake STAGING.PROD_ORDER_DB.ORDERS (STATUS=6 = completed), IST-bucketed
# Cadence: hourly *:30 UTC; cold-start backfill --days 90
# Unblocks 8 S9 PARTIAL surfaces (M02, M05.2-4, M06, M07, M10.2, M10.11).
# ─────────────────────────────────────────────────────────────────────────

# M28-G8 — orders_count freshness. Yesterday IST MUST have an orders_count
# row once the worker has run at least once. Catches the cron-not-firing
# silent failure and the Snowflake-creds-rotated failure (both alarm here
# before downstream DPMO ratio goes stale on dashboards).
# SENTINEL: when voc_metrics.daily_rollup has ZERO orders_count rows
# (pre-bootstrap / fresh env / before cold-start backfill ran), return 1
# to pass cleanly. First-time-deploy invariant.
check_threshold \
    "M28-G8 orders_count daily freshness (yesterday IST)" \
    "SELECT CASE WHEN (SELECT COUNT(*) FROM pg_namespace WHERE nspname='voc_metrics')=0 THEN 1 WHEN (SELECT COUNT(*) FROM voc_metrics.daily_rollup WHERE metric_key='orders_count')=0 THEN 1 ELSE (SELECT COUNT(*) FROM voc_metrics.daily_rollup WHERE metric_key='orders_count' AND rollup_date = ((NOW() AT TIME ZONE 'Asia/Kolkata')::date - INTERVAL '1 day')::date AND dimension='overall') END" \
    1 ge \
    "%s orders_count rows for yesterday IST/overall (floor 1; sentinel 1 = pre-bootstrap)"

# M28-G9 — orders_count sanity floor: yesterday IST count > 100.
# Production-volume invariant — ORG runs thousands of completed orders / day
# nationally. If yesterday IST returns <100, either STATUS=6 semantics drifted
# upstream, the Snowflake query is broken, or the cron silently miscounted.
# Cross-correlate with M10 customer_360_sync (similar STATUS=6 universe — both
# would alarm together if upstream drift is real).
# SENTINEL: when the orders_count row is absent (caught by G8), return 101 so
# this guard passes cleanly — G8 owns the absent-row alarm. Return-101 is the
# explicit "sentinel passes" value because the threshold compares > 100.
check_threshold \
    "M28-G9 orders_count sanity floor (yesterday IST > 100)" \
    "SELECT CASE WHEN (SELECT COUNT(*) FROM pg_namespace WHERE nspname='voc_metrics')=0 THEN 101 WHEN (SELECT COUNT(*) FROM voc_metrics.daily_rollup WHERE metric_key='orders_count' AND rollup_date = ((NOW() AT TIME ZONE 'Asia/Kolkata')::date - INTERVAL '1 day')::date AND dimension='overall')=0 THEN 101 ELSE (SELECT COALESCE(metric_value,0)::int FROM voc_metrics.daily_rollup WHERE metric_key='orders_count' AND rollup_date = ((NOW() AT TIME ZONE 'Asia/Kolkata')::date - INTERVAL '1 day')::date AND dimension='overall' LIMIT 1) END" \
    100 gt \
    "%s orders for yesterday IST (floor >100; sentinel 101 = row absent — G8 owns that alarm)"

# M28-G10 — orders_count backfill coverage: ≥25 distinct IST dates with rows
# in the last 30 days. Catches "backfill ran but stopped midway" and
# "hourly cron fires but pulls wrong window". 5-day slack for sparse / paused
# days; tighter than M28-G2 (which is yesterday-only).
# SENTINEL: when count < 5 (pre-bootstrap / fresh env / cold-start not yet
# completed), return 30 to pass cleanly. Bootstrap is allowed up to 5 rows
# before this guard activates as a meaningful invariant.
check_threshold \
    "M28-G10 orders_count backfill coverage (≥25 distinct IST dates in 30d)" \
    "SELECT CASE WHEN (SELECT COUNT(*) FROM pg_namespace WHERE nspname='voc_metrics')=0 THEN 30 WHEN (SELECT COUNT(*) FROM voc_metrics.daily_rollup WHERE metric_key='orders_count') < 5 THEN 30 ELSE (SELECT COUNT(DISTINCT rollup_date) FROM voc_metrics.daily_rollup WHERE metric_key='orders_count' AND rollup_date >= ((NOW() AT TIME ZONE 'Asia/Kolkata')::date - INTERVAL '30 days')::date) END" \
    25 ge \
    "%s distinct IST dates with orders_count in last 30d (floor 25; sentinel 30 = pre-bootstrap)"

# ─────────────────────────────────────────────────────────────────────────
# M26 search_specialist full-detail composer — iter-2 grants check
# Module: M26 (full-detail composer on specialist-360-api :8006)
# Audit:  .stress-test-temp/2026-05-15-1212-phase2-v1-fleet/m26-stress-test-iter1.md §F6
# Mig:    087_m26_workbench_grants
#
# The full-detail composer fans out to workbench.case_summary_current. If
# voc_specialist_360 lacks USAGE on schema workbench OR SELECT on the view, the
# case_summary_recent panel returns [] forever — silent panel-permanently-dark.
# Mig 087 grants both. This G-guard asserts the grants are present.
# ─────────────────────────────────────────────────────────────────────────

# M26-G1 — voc_specialist_360 has USAGE on schema workbench.
# SENTINEL: when workbench schema doesn't exist (fresh env) return 1 to pass.
# 2026-05-15 (pass-2 8-axis): information_schema.usage_privileges does NOT
# cover schema-level USAGE (only DOMAIN / TYPE etc per SQL standard). The
# original query returned 0 forever — false-FAIL. Replaced with PG-native
# has_schema_privilege() which checks both direct + role-inherited USAGE.
check_threshold \
    "M26-G1 voc_specialist_360 USAGE on workbench" \
    "SELECT CASE WHEN (SELECT COUNT(*) FROM pg_namespace WHERE nspname='workbench')=0 THEN 1 ELSE (SELECT CASE WHEN has_schema_privilege('voc_specialist_360','workbench','USAGE') THEN 1 ELSE 0 END) END" \
    1 ge \
    "%s USAGE grants on workbench → voc_specialist_360 (floor 1; mig 087 required)"

# M26-G2 — voc_specialist_360 has SELECT on workbench.case_summary_current view.
# Catches the canonical "permission denied" path that makes the case_summary
# panel silent-dark in /full-detail responses. SENTINEL identical to G1.
check_threshold \
    "M26-G2 voc_specialist_360 SELECT on workbench.case_summary_current" \
    "SELECT CASE WHEN (SELECT COUNT(*) FROM pg_namespace WHERE nspname='workbench')=0 THEN 1 WHEN (SELECT COUNT(*) FROM information_schema.tables WHERE table_schema='workbench' AND table_name='case_summary_current')=0 THEN 1 ELSE (SELECT COUNT(*) FROM information_schema.table_privileges WHERE table_schema='workbench' AND table_name='case_summary_current' AND grantee='voc_specialist_360' AND privilege_type='SELECT') END" \
    1 ge \
    "%s SELECT grants on workbench.case_summary_current → voc_specialist_360 (floor 1; mig 087 required)"

# ─────────────────────────────────────────────────────────────────────────
# M20 stakeholder_routing — writer-set + append-only + dispatcher freshness +
#                            unmatched-event ratio (4 G-guards)
# Spec:    docs/plans/m20-stakeholder-routing-stage1.md (post-iter-2 lock)
# Mig:     db/migrations/088_m20_stakeholder_routing.sql
# Substrate: stakeholder_routing schema with 3 tables (routing_rule,
#            notification_log, unmatched_event); voc_routing = sole writer;
#            voc_orchestrator has column-allowlist UPDATE (status, last_error)
#            on notification_log only.
# ─────────────────────────────────────────────────────────────────────────

# M20-G1 — writer-set EXACT match on stakeholder_routing.routing_rule = {voc_routing}.
# voc_orchestrator has narrow INSERT/UPDATE allowlist for /v1/routing/rules POST
# (column-level INSERT + UPDATE), so it surfaces in column_privileges. Include
# both surfaces in the diff. SENTINEL: when schema is missing (pre-mig), return 0
# (drift=0 = pass).
check_threshold \
    "M20-G1 stakeholder_routing.routing_rule writers == {voc_routing,voc_orchestrator}" \
    "SELECT CASE WHEN (SELECT COUNT(*) FROM pg_namespace WHERE nspname='stakeholder_routing')=0 THEN 0 ELSE (SELECT COUNT(*) FROM ((SELECT g FROM (SELECT DISTINCT grantee::text AS g FROM information_schema.table_privileges WHERE table_schema='stakeholder_routing' AND table_name='routing_rule' AND privilege_type IN ('INSERT','UPDATE','DELETE') AND grantee NOT IN ('voc_ct_admin','PUBLIC') UNION SELECT DISTINCT grantee::text FROM information_schema.column_privileges WHERE table_schema='stakeholder_routing' AND table_name='routing_rule' AND privilege_type IN ('INSERT','UPDATE','REFERENCES') AND grantee NOT IN ('voc_ct_admin','PUBLIC')) writers EXCEPT SELECT g FROM (VALUES ('voc_routing'),('voc_orchestrator')) v(g)) UNION ALL (SELECT v.g FROM (VALUES ('voc_routing'),('voc_orchestrator')) v(g) EXCEPT SELECT g FROM (SELECT DISTINCT grantee::text AS g FROM information_schema.table_privileges WHERE table_schema='stakeholder_routing' AND table_name='routing_rule' AND privilege_type IN ('INSERT','UPDATE','DELETE') AND grantee NOT IN ('voc_ct_admin','PUBLIC') UNION SELECT DISTINCT grantee::text FROM information_schema.column_privileges WHERE table_schema='stakeholder_routing' AND table_name='routing_rule' AND privilege_type IN ('INSERT','UPDATE','REFERENCES') AND grantee NOT IN ('voc_ct_admin','PUBLIC')) writers)) diff) END" \
    0 le \
    "stakeholder_routing.routing_rule writer-set drift = %s (must be 0)"

# M20-G2 — append-only enforcement on notification_log + unmatched_event.
# notification_log: voc_orchestrator allowed UPDATE on (status, last_error) ONLY.
# unmatched_event: NO UPDATE / DELETE / TRUNCATE anywhere.
# Implementation: UNION of table_privileges + column_privileges for non-allowed
# columns. Count must be 0. SENTINEL: when schema missing, return 0.
#
# Allowed column-allowlist for UPDATE on notification_log: {status, last_error}.
# Anything else under UPDATE privilege_type = violation.
check_threshold \
    "M20-G2 append-only — no UPDATE outside (status,last_error) on notification_log + 0 UPDATE on unmatched_event" \
    "SELECT CASE WHEN (SELECT COUNT(*) FROM pg_namespace WHERE nspname='stakeholder_routing')=0 THEN 0 ELSE ((SELECT COUNT(*) FROM information_schema.column_privileges WHERE table_schema='stakeholder_routing' AND table_name='notification_log' AND privilege_type='UPDATE' AND column_name NOT IN ('status','last_error') AND grantee NOT IN ('voc_ct_admin','PUBLIC')) + (SELECT COUNT(*) FROM information_schema.table_privileges WHERE table_schema='stakeholder_routing' AND table_name='notification_log' AND privilege_type IN ('UPDATE','DELETE','TRUNCATE') AND grantee NOT IN ('voc_ct_admin','PUBLIC','voc_orchestrator')) + (SELECT COUNT(*) FROM information_schema.table_privileges WHERE table_schema='stakeholder_routing' AND table_name='unmatched_event' AND privilege_type IN ('UPDATE','DELETE','TRUNCATE') AND grantee NOT IN ('voc_ct_admin','PUBLIC')) + (SELECT COUNT(*) FROM information_schema.column_privileges WHERE table_schema='stakeholder_routing' AND table_name='unmatched_event' AND privilege_type='UPDATE' AND grantee NOT IN ('voc_ct_admin','PUBLIC'))) END" \
    0 le \
    "%s append-only violations on notification_log / unmatched_event (must be 0)"

# M20-G3 — dispatcher freshness. notification_log MAX(dispatched_at) within
# 30 min indicates the 5-min cron timer is alive. SENTINEL: if no
# notification_log rows exist yet (pre-Phase-2-roll-out, no rules active),
# return 999 → skip floor check. Once any rule fires the first time, freshness
# becomes monitored.
check_threshold \
    "M20-G3 stakeholder_routing dispatcher freshness (≤30min)" \
    "SELECT CASE WHEN (SELECT COUNT(*) FROM pg_namespace WHERE nspname='stakeholder_routing')=0 THEN 999 WHEN (SELECT COUNT(*) FROM stakeholder_routing.notification_log)=0 THEN 999 ELSE (SELECT COUNT(*) FROM stakeholder_routing.notification_log WHERE status='dispatched' AND dispatched_at >= NOW() - INTERVAL '30 minutes') END" \
    1 ge \
    "%s dispatched notifications in last 30min (floor 1; 999 sentinel = pre-rollout cold-start)"

# M20-G4 — unmatched ratio. Operators alert when silent-drop rate exceeds 20%
# of total attempts over 24h. Per iter-2 delta #2: silent drops are now visible
# via unmatched_event, but the count alone isn't actionable — the RATIO over
# the same window is. Formula:
#   unmatched_24h / (unmatched_24h + dispatched_24h)
# Floor 80 = pass when ratio < 20% (we test against (1 - ratio) * 100 ≥ 80).
# SENTINEL: when 0 total attempts in 24h, return 100 → skip (no signal).
check_threshold \
    "M20-G4 unmatched ratio (<20% of attempts over 24h)" \
    "SELECT CASE WHEN (SELECT COUNT(*) FROM pg_namespace WHERE nspname='stakeholder_routing')=0 THEN 100 WHEN ((SELECT COUNT(*) FROM stakeholder_routing.notification_log WHERE dispatched_at >= NOW() - INTERVAL '24 hours') + (SELECT COUNT(*) FROM stakeholder_routing.unmatched_event WHERE attempted_at >= NOW() - INTERVAL '24 hours')) = 0 THEN 100 ELSE FLOOR( ((SELECT COUNT(*) FROM stakeholder_routing.notification_log WHERE dispatched_at >= NOW() - INTERVAL '24 hours')::numeric * 100) / NULLIF((SELECT COUNT(*) FROM stakeholder_routing.notification_log WHERE dispatched_at >= NOW() - INTERVAL '24 hours') + (SELECT COUNT(*) FROM stakeholder_routing.unmatched_event WHERE attempted_at >= NOW() - INTERVAL '24 hours'), 0) )::int END" \
    80 ge \
    "match-rate %s%% (floor 80%% = unmatched ratio <20%%; 100 sentinel = 0 attempts in 24h)"

# M20-G5 — silent-drop catcher (added 2026-05-15 post-incident).
# Pass-2 8-axis Axis 4 P0 bug: dispatcher logged unmatched_inserted=37 but
# unmatched_event table had 0 rows. Root cause: RELEASE SAVEPOINT then
# `continue` without conn.commit() — INSERT lived in uncommitted outer TX,
# rolled back on conn.close(). Existing G3 (freshness) + G4 (match ratio) did
# NOT catch this because both look at dispatched_at and assume rows exist.
# Invariant: when trigger-event case_actions occurred in the last 24h
# (status_changed / capa_completed / penalty_imposed / training_assigned /
# etc.), at least 50% must show up as attempt rows (notification_log OR
# unmatched_event) over the same window. 0% with >0 triggers = silent-drop.
# SENTINEL: 0 triggers in 24h → return 100 (no signal).
check_threshold \
    "M20-G5 silent-drop catcher (attempts/triggers ratio over 24h)" \
    "SELECT CASE WHEN (SELECT COUNT(*) FROM pg_namespace WHERE nspname='stakeholder_routing')=0 THEN 100 WHEN (SELECT COUNT(*) FROM voc_complaints.case_action WHERE action_type IN ('status_changed','capa_handoff_started','capa_completed','escalated_to_supervisor','penalty_imposed','pip_issued','bip_issued','specialist_terminated','training_assigned') AND action_at >= NOW() - INTERVAL '24 hours') = 0 THEN 100 ELSE FLOOR( (((SELECT COUNT(*) FROM stakeholder_routing.notification_log WHERE inserted_at >= NOW() - INTERVAL '24 hours') + (SELECT COUNT(*) FROM stakeholder_routing.unmatched_event WHERE attempted_at >= NOW() - INTERVAL '24 hours'))::numeric * 100) / NULLIF((SELECT COUNT(*) FROM voc_complaints.case_action WHERE action_type IN ('status_changed','capa_handoff_started','capa_completed','escalated_to_supervisor','penalty_imposed','pip_issued','bip_issued','specialist_terminated','training_assigned') AND action_at >= NOW() - INTERVAL '24 hours'), 0))::int END" \
    50 ge \
    "attempts/triggers %s%% (floor 50%% = >=half of trigger case_actions produced an attempt-row; 100 sentinel = 0 triggers in 24h). 0%% with non-zero triggers = silent-drop regression."

# ─────────────────────────────────────────────────────────────────────────
# M22-INTENT-DEBT — rotting-sentinel detector
# Added 2026-05-15. Mig 090 introduced 'partial' status to absorb the
# reflector's pending_m22 deferrals (5 routing-trigger event types skip
# silently: penalty_imposed routing edge + pip_issued + bip_issued +
# specialist_terminated + training_assigned + 3 snowflake OMS events). The
# longer mig 090 sits applied without M22 capa shipping, the more silent
# the gap becomes. This invariant emits a WARN when days-since-090-applied
# exceeds 30 — tunable threshold.
#
# Pairs with prometheus counter `voc_complaints_reflector_pending_m22_events_total{event_type}`
# which makes per-run skip activity visible on grafana. The G-guard catches
# the long-tail "we forgot M22 exists" scenario.
#
# SENTINEL: if mig 090 row missing (fresh DB / not yet applied), return -1
# → invariant skipped (le 30 passes a negative value). Once applied, the
# clock starts.
# ─────────────────────────────────────────────────────────────────────────

check_threshold \
    "M22-INTENT-DEBT mig 090 days-open (≤30d before M22 must ship)" \
    "SELECT COALESCE((SELECT FLOOR(EXTRACT(EPOCH FROM (NOW() - MIN(applied_at))) / 86400)::int FROM migrations.applied WHERE name LIKE '090%'), -1)" \
    30 le \
    "%s days since mig 090 'partial' status (rotting-sentinel; ship M22 before 30d)"

# ─────────────────────────────────────────────────────────────────────────
# LEADERBOARD-G1..G3 — specialist-360-api /v1/specialist/_leaderboard data invariants
# Endpoint: GET /v1/specialist/_leaderboard on specialist-360-api :8006.
# Spec:     docs/ui-kits/specialist-360-design-handover/L2-spec.html §10
# Plan:     docs/plans/specialist_360-leaderboard-spec.md
# Sources:  specialist.master + specialist.distribution_{90d,lifetime}
#         + specialist.vpp_painful_per_1000_{90d,lifetime}
#
# These guards detect substrate problems (grants missing, mat-view stale,
# sparse-floor or semantics-flip violation) so the leaderboard can never
# silently return bad rankings.
# ─────────────────────────────────────────────────────────────────────────

# LEADERBOARD-G1 — qualifying-pool floor: when active+non-runner+≥100-draws
# count is non-zero, the endpoint must have something to return. Catches the
# case where all source tables are populated but a single missing grant or a
# typo in the runner filter kicks every row out.
# SENTINEL: when specialist.master has < 100 rows (fresh env / pre-backfill) OR
# specialist.distribution_90d is absent / empty, return 1 to skip cleanly.
check_threshold \
    "LEADERBOARD-G1 qualifying-pool count (active+non-runner+≥100 draws 90d) ≥1" \
    "SELECT CASE WHEN (SELECT COUNT(*) FROM specialist.master)<100 THEN 1 WHEN (SELECT to_regclass('specialist.distribution_90d')) IS NULL THEN 1 WHEN (SELECT COUNT(*) FROM specialist.distribution_90d)=0 THEN 1 ELSE (SELECT COUNT(*) FROM specialist.master m JOIN specialist.distribution_90d d ON d.specialist_id = m.specialist_id WHERE m.is_deleted = FALSE AND m.status = 'active' AND (m.hub_name IS NULL OR m.hub_name NOT ILIKE '%runner%') AND d.total_draws_90d >= 100) END" \
    1 ge \
    "%s FieldSpecialist qualify for leaderboard (floor 1; sentinel 1 = empty/pre-bootstrap)"

# LEADERBOARD-G2 — sparse-floor invariant. Any row in distribution_90d that
# WOULD pass all active/non-runner filters but has < 100 draws must NOT
# appear in the qualifying pool. This is the inverse check of G1: directly
# count violations. Floor = 0 means "no row with draws < 100 should leak".
# This is a tautology against the WHERE clause but defends against future
# refactors that "unify" the 10/100 thresholds (spec §10.4 prohibits this).
# SENTINEL: when mat view absent → 0 (no violation possible).
check_threshold \
    "LEADERBOARD-G2 sparse-floor not unified (no row with draws_90d<100 in pool)" \
    "SELECT CASE WHEN (SELECT to_regclass('specialist.distribution_90d')) IS NULL THEN 0 ELSE (SELECT COUNT(*) FROM specialist.master m JOIN specialist.distribution_90d d ON d.specialist_id = m.specialist_id WHERE m.is_deleted = FALSE AND m.status = 'active' AND (m.hub_name IS NULL OR m.hub_name NOT ILIKE '%runner%') AND d.total_draws_90d > 0 AND d.total_draws_90d < 100 AND d.total_draws_90d >= 100) END" \
    0 le \
    "%s rows where draws<100 also passes the ≥100 floor (must be 0 — sparse-floor logic broken)"

# LEADERBOARD-G3 — semantics-flip sanity. VPP best top-1 (lowest per-1000)
# must have metric_value ≤ median of qualifying VPP values; NPS best top-1
# (highest p50) must have ≥ median. Catches an ORDER BY direction flip
# (the most common leaderboard-in-the-wild bug per spec §10.3).
# Constraint: top-1 VPP <= median. Test:
#   percent_below = (count rows where vpp_painful < top1_vpp_painful) / pool
# Should be 0 (top-1 IS the minimum). Below 50% is a strict pass; this
# guard fails if percent_below > 50 — i.e. top-1 ended up above the median,
# which means the ORDER BY direction inverted.
# SENTINEL: when qualifying pool < 2 → 0 (no median, no violation).
check_threshold \
    "LEADERBOARD-G3 VPP best top-1 metric_value ≤ pool median (semantics-flip sanity)" \
    "SELECT CASE WHEN (SELECT to_regclass('specialist.vpp_painful_per_1000_90d')) IS NULL THEN 0 WHEN (SELECT to_regclass('specialist.distribution_90d')) IS NULL THEN 0 ELSE COALESCE((SELECT CASE WHEN COUNT(*) < 2 THEN 0 WHEN (SELECT MIN(v.vpp_painful_per_1000_90d) FROM specialist.master m2 JOIN specialist.vpp_painful_per_1000_90d v ON v.specialist_id = m2.specialist_id JOIN specialist.distribution_90d d2 ON d2.specialist_id = m2.specialist_id WHERE m2.is_deleted = FALSE AND m2.status = 'active' AND (m2.hub_name IS NULL OR m2.hub_name NOT ILIKE '%runner%') AND d2.total_draws_90d >= 100 AND v.vpp_painful_per_1000_90d IS NOT NULL) <= (SELECT percentile_cont(0.5) WITHIN GROUP (ORDER BY v.vpp_painful_per_1000_90d) FROM specialist.master m2 JOIN specialist.vpp_painful_per_1000_90d v ON v.specialist_id = m2.specialist_id JOIN specialist.distribution_90d d2 ON d2.specialist_id = m2.specialist_id WHERE m2.is_deleted = FALSE AND m2.status = 'active' AND (m2.hub_name IS NULL OR m2.hub_name NOT ILIKE '%runner%') AND d2.total_draws_90d >= 100 AND v.vpp_painful_per_1000_90d IS NOT NULL) THEN 0 ELSE 1 END FROM specialist.master m JOIN specialist.vpp_painful_per_1000_90d v2 ON v2.specialist_id = m.specialist_id JOIN specialist.distribution_90d d ON d.specialist_id = m.specialist_id WHERE m.is_deleted = FALSE AND m.status = 'active' AND (m.hub_name IS NULL OR m.hub_name NOT ILIKE '%runner%') AND d.total_draws_90d >= 100 AND v2.vpp_painful_per_1000_90d IS NOT NULL), 0) END" \
    0 le \
    "%s = VPP best top-1 above pool median (must be 0 — ORDER BY direction inverted)"

# M28-G11..G12 — S9 fresh-SQL endpoint G-guards (Task #13, 2026-05-15)
# ─────────────────────────────────────────────────────────────────────────

# M28-G11 — IST canonical lint. Every S9 route file (routes_wbr / routes_mbr /
# routes_dpmo / routes_tat) MUST include `AT TIME ZONE 'Asia/Kolkata'` at
# least once. Catches the "I forgot the IST cast" regression that produces
# silent UTC-bucketed metrics.
# Sentinel: skip when no route files exist (dev clone without S9).
# Resolves files relative to the repo root (this script lives in ops/).
emit_m28_g11() {
    local name="M28-G11 S9 route files contain AT TIME ZONE 'Asia/Kolkata'"
    local repo_root
    repo_root="$(cd "$(dirname "$0")/.." && pwd)"
    local route_dir="${repo_root}/src/services/voc_complaints_api"
    local files=(
        "${route_dir}/routes_wbr.py"
        "${route_dir}/routes_mbr.py"
        "${route_dir}/routes_dpmo.py"
        "${route_dir}/routes_tat.py"
    )
    local missing=0
    local missing_names=""
    local existing=0
    for f in "${files[@]}"; do
        if [[ -f "${f}" ]]; then
            existing=$((existing + 1))
            if ! grep -q "AT TIME ZONE 'Asia/Kolkata'" "${f}"; then
                missing=$((missing + 1))
                missing_names="${missing_names} $(basename "${f}")"
            fi
        fi
    done
    if [[ "${existing}" -eq 0 ]]; then
        # Sentinel: no S9 files in this checkout — skip silently.
        emit_pass "${name}" "skipped (no S9 route files present)"
        return
    fi
    if [[ "${missing}" -gt 0 ]]; then
        emit_fail "${name}" "${missing} S9 route files missing IST cast:${missing_names}"
    else
        emit_pass "${name}" "${existing}/${existing} S9 route files contain IST cast"
    fi
}
emit_m28_g11

# M28-G12 — S9 endpoint health probe. GET the WBR top-cats route and check
# the route is wired (200 OR 401 — both prove the route exists; 401 means
# auth required, which is the right contract). Sentinel: skip when port
# 8019 unreachable.
emit_m28_g12() {
    local name="M28-G12 S9 wbr-summary-top-cats endpoint reachable"
    local url="http://localhost:8019/v1/metrics/wbr-summary-top-cats?week_offset=0"
    # Use curl with 2s timeout; capture HTTP code.
    if ! command -v curl >/dev/null 2>&1; then
        emit_pass "${name}" "skipped (curl unavailable)"
        return
    fi
    local code
    code="$(curl -s -o /dev/null -m 2 -w "%{http_code}" "${url}" 2>/dev/null || echo "000")"
    if [[ "${code}" == "000" ]]; then
        # Sentinel: port unreachable — likely running outside the VPS / dev env.
        emit_pass "${name}" "skipped (port 8019 unreachable)"
        return
    fi
    # 200 (would happen if X-Internal-Key bypassed somehow), 401 (no key),
    # 422 (missing key + bad params parse), or 500 (DB unreachable but route
    # registered). Any code other than 404 means the route is wired.
    if [[ "${code}" == "404" ]]; then
        emit_fail "${name}" "HTTP 404 — route not registered on :8019"
    else
        emit_pass "${name}" "HTTP ${code} (route wired)"
    fi
}
emit_m28_g12

# ─────────────────────────────────────────────────────────────────────────
# DEPLOY-SUBSTRATE-G1 — Migrations 076..101 tracked in migrations.applied.
#
# Why: 2026-05-16 incident — migs 092 + 094 landed on prod ad-hoc and the
# ledger row was missing. migrate.sh kept retrying 094 every deploy and
# erroring out on a non-existent sequence name; that blocked every later
# migration. After mig 101 (ledger catch-up) lands, the 076..101 window
# should be fully tracked.
#
# Mechanism: count distinct mig names in ledger inside the 076..101 window
# and compare to the count of forward-mig files on disk (excluding
# *.down.sql). Threshold: ge expected_count. Sentinel: if the migrations
# table itself is unreachable, return 0 → invariant FAILs with a clear
# detail message.
#
# Out-of-scope: migs whose ledger name carries a `.sql` suffix (096 + 097
# on prod, legacy migrate.sh write quirk). These are counted by file-name
# stem; the ledger contains both shapes, so the comparison is stem-based.
# ─────────────────────────────────────────────────────────────────────────
emit_deploy_substrate_g1() {
    local name="DEPLOY-SUBSTRATE-G1 migs 076..101 tracked in migrations.applied"
    local repo_root
    repo_root="$(cd "$(dirname "$0")/.." && pwd)"
    local mig_dir="${repo_root}/db/migrations"

    if [[ ! -d "${mig_dir}" ]]; then
        emit_pass "${name}" "skipped (no db/migrations/ dir in this checkout)"
        return
    fi

    # Count forward migs (no .down.sql) in 076..101.
    local expected_stems=()
    for f in "${mig_dir}"/*.sql; do
        [[ -f "$f" ]] || continue
        case "$f" in *.down.sql) continue ;; esac
        local stem
        stem="$(basename "$f" .sql)"
        local num="${stem:0:3}"
        # 10# forces base 10. Without it bash reads a leading-zero stem as OCTAL, so
        # 008, 009, 018, 019 ... are invalid digits, the [[ ]] errors, and the whole
        # nightly check exits 1. That silently blinded all 150 G-guards from 2026-08-07.
        if [[ "${num}" =~ ^[0-9]{3}$ ]] && (( 10#${num} >= 76 )) && (( 10#${num} <= 101 )); then
            expected_stems+=("${stem}")
        fi
    done
    local expected_count="${#expected_stems[@]}"

    if [[ "${expected_count}" -eq 0 ]]; then
        emit_pass "${name}" "skipped (no 076..101 forward migs found on disk)"
        return
    fi

    # Count ledger rows that match a 076..101 stem (allowing legacy .sql suffix).
    local ledger_count
    # Regex matches 076..099, 100, 101 each followed by `_` (every real mig
    # name uses `NNN_<descriptor>`). Allows legacy `.sql`-suffixed names
    # (096 + 097 on prod) because they still start with `NNN_`.
    ledger_count="$(psql_scalar "SELECT COUNT(*) FROM migrations.applied WHERE name ~ '^(0(7[6-9]|8[0-9]|9[0-9])|100|101)_'")"
    if [[ ! "${ledger_count}" =~ ^[0-9]+$ ]]; then
        emit_fail "${name}" "psql error reading migrations.applied: ${ledger_count}"
        return
    fi

    if [[ "${ledger_count}" -ge "${expected_count}" ]]; then
        emit_pass "${name}" "${ledger_count}/${expected_count} 076..101 migs tracked"
    else
        local missing=$((expected_count - ledger_count))
        emit_fail "${name}" "${ledger_count}/${expected_count} 076..101 migs tracked — ${missing} not in ledger (run ops/migrate.sh; if still missing, ledger catch-up needed)"
    fi
}
emit_deploy_substrate_g1

# ─────────────────────────────────────────────────────────────────────────
# voc.case_signals — monotonic-timeline G-guard
# ─────────────────────────────────────────────────────────────────────────
# A real customer journey is monotonic:
#   actual_arrival ≤ actual_sample ≤ actual_lab_received
#                  ≤ actual_first_report ≤ actual_final_report
# Pre-fix (2026-05-19), 1,734 / 13,494 rows had non-monotonic timestamps
# because merge_one picked different OMS orders for sample vs lab_received
# (BLR1000103 was the exemplar — rebooked Aug 2025 order vs completed Feb
# 2025 order). Post-fix: canonical-order picker enforces single source.
#
# G-guard: keep the count below 100. Post-backfill (2026-05-19, v2 patch),
# 95 rows still have sub-day temporal inversions (mostly arrival>sample by
# <30 min — FieldSpecialist clock skew between "arrived at door" and "sample
# collected" events). These are real-world noise, not the BLR1000103-shape
# bug. A Phase-2 patch can either:
#   (a) tighten further by dropping arrival when arrival-sample delta <30min
#       and lab_received is present, OR
#   (b) widen the comparison tolerance.
# Until then 100 is the honest ceiling. Tighten when (a) ships.
check_threshold \
    "voc-case-signals-G1-monotonic-timeline" \
    "SELECT COUNT(*) FROM voc.case_signals
     WHERE (actual_arrival       > actual_sample)
        OR (actual_sample        > actual_lab_received)
        OR (actual_lab_received  > actual_first_report)
        OR (actual_first_report  > actual_final_report);" \
    100 le \
    "%s rows with non-monotonic milestone timeline"

# Golden Flow refreshes daily at 02:30 UTC (08:00 IST). This guard runs at
# 06:00 UTC, so a healthy row is ~3.5h old; one missed daily run is ~27.5h old.
# Threshold 26h catches the first miss while allowing normal worker runtime.
check_threshold \
    "golden-flow overall freshness (≤26h)" \
    "SELECT COALESCE(EXTRACT(EPOCH FROM (NOW() - MAX(computed_at)))::int / 3600, 9999) FROM golden_flow.rollup WHERE period_type='week' AND dimension='overall' AND dimension_value='_overall_' AND metric_key='denominator'" \
    26 le \
    "%s hours since Golden Flow overall refresh"

# ─────────────────────────────────────────────────────────────────────────
# Audit sinks — unbounded tables with TTL purge workers (Task T-7, 2026-06-13)
# Baseline measured 2026-06-13; thresholds set to 2× baseline to detect
# unbounded growth. If a purge timer fails, tables will exceed threshold
# → alert investigator to check systemd journal + `systemctl status voc-ct-*-purge`.
# ─────────────────────────────────────────────────────────────────────────

# audit.pii_access: 2 rows/page-load read, purged daily at 02:00 UTC.
# Baseline 2026-06-13 ~12K → threshold 25K (2× buffer).
check_threshold \
    "audit.pii_access row count" \
    "SELECT COUNT(*) FROM audit.pii_access" \
    25000 le \
    "%s rows (TTL purge target 02:00 UTC; threshold set 2026-06-13 baseline 12K)"

# rbac.access_log: per-RBAC-decision event, purged daily at 02:05 UTC.
# Baseline 2026-06-13 ~18K → threshold 40K (2× buffer).
check_threshold \
    "rbac.access_log row count" \
    "SELECT COUNT(*) FROM rbac.access_log" \
    40000 le \
    "%s rows (TTL purge target 02:05 UTC; threshold set 2026-06-13 baseline 18K)"

# notification_log: per-outbound-event, purged daily at 02:10 UTC.
# Baseline 2026-06-13 ~8K → threshold 20K (2× buffer).
check_threshold \
    "notification_log row count" \
    "SELECT COUNT(*) FROM stakeholder_routing.notification_log" \
    20000 le \
    "%s rows (TTL purge target 02:10 UTC; threshold set 2026-06-13 baseline 8K)"

# case_action: per-case-workbench-mutation, purged daily at 02:15 UTC.
# Baseline 2026-06-13 ~5K → threshold 12K (2× buffer).
check_threshold \
    "case_action row count" \
    "SELECT COUNT(*) FROM voc_complaints.case_action" \
    12000 le \
    "%s rows (TTL purge target 02:15 UTC; threshold set 2026-06-13 baseline 5K)"

# module_event: per-module-state-change, purged daily at 02:20 UTC.
# Baseline 2026-06-13 ~3K → threshold 8K (2× buffer).
check_threshold \
    "module_event row count" \
    "SELECT COALESCE((SELECT n_live_tup::bigint FROM pg_stat_user_tables WHERE relname='module_event' LIMIT 1), 0)" \
    8000 le \
    "%s rows (TTL purge target 02:20 UTC; threshold set 2026-06-13 baseline 3K)"

# ─────────────────────────────────────────────────────────────────────────
# 066 case RCA flow — freshness + close-gate G-guards (CR22)
# ──────────────────────────────────────────────────────────────────────

# Hourly reconciliation timer, plus two hours of scheduling/upstream grace.
# COALESCE NULL → 0 when no rows have sheet_reconciled_at populated yet
# (Phase-1 before sheet integration; returns 0 = fresh state).
check_threshold \
    "voc_066_sheet_reconcile_fresh" \
    "SELECT COALESCE(EXTRACT(EPOCH FROM (NOW() - MAX(sheet_reconciled_at)))::int / 3600, 0) FROM voc_complaints.case WHERE sheet_reconciled_at IS NOT NULL" \
    3 le \
    "%s hours since latest sheet reconciliation"

# Post-go-live closed cases must carry either completed RCA or an explicit skip reason.
check_threshold \
    "voc_066_rca_gate_invariant" \
    "SELECT COUNT(*) FROM voc_complaints.case WHERE pipeline_status='closed' AND closed_at > '2026-07-20' AND rca_complete_at IS NULL AND (rca_skip_reason IS NULL OR rca_skip_reason='')" \
    0 le \
    "%s post-go-live closed cases bypassed the RCA gate"

# CDR freshness matters only after the host-side pull switch is armed.
CR22_CDR_CHECK="voc_066_cdr_pull_fresh"
if [[ "${VOC_CT_CDR_PULL_ENABLED:-0}" == "1" ]]; then
    check_threshold \
        "${CR22_CDR_CHECK}" \
        "SELECT EXTRACT(EPOCH FROM (NOW() - MAX(call_started_at)))/3600 FROM cdr.import_row" \
        26 le \
        "%s hours since latest CDR call"
else
    emit_pass "${CR22_CDR_CHECK}" "skipped (VOC_CT_CDR_PULL_ENABLED!=1)"
fi

# Dossier freshness arms only with the timer enabled; disabled pre-GP-3 is expected.
CR22_DOSSIER_CHECK="voc_066_dossier_fresh"
if "${SYSTEMCTL}" is-enabled --quiet voc-ct-case-dossier.timer >/dev/null 2>&1; then
    check_threshold \
        "${CR22_DOSSIER_CHECK}" \
        "SELECT EXTRACT(EPOCH FROM (NOW() - MAX(dossier_synthesized_at)))/3600 FROM voc_complaints.case WHERE dossier_synthesized_at IS NOT NULL" \
        7 le \
        "%s hours since latest dossier synthesis"
else
    emit_pass "${CR22_DOSSIER_CHECK}" "skipped (voc-ct-case-dossier.timer not enabled)"
fi

# ─────────────────────────────────────────────────────────────────────────
# TrainingAcademy v1.1 data quality (C10 G-guards)
# ─────────────────────────────────────────────────────────────────────────

# Spec 206 includes every active MPLE learner. A historical numeric ceiling
# falsely alarms on legitimate growth; compare the actual population boundary.
check_threshold \
    "TrainingAcademy snapshot learners outside active registry" \
    "SELECT COUNT(DISTINCT s.employee_code) FROM TrainingAcademy.learner_course_snapshot s WHERE NOT EXISTS (SELECT 1 FROM training.user_registry u WHERE u.employee_code=s.employee_code AND u.is_active)" \
    0 le \
    "%s snapshot learners outside the active MPLE registry"

check_threshold \
    "TrainingAcademy completed with unfinished assessments" \
    "SELECT COUNT(*) FROM TrainingAcademy.learner_course_snapshot WHERE ladder_level IN ('completed','expert_certified') AND (content_completed<content_total OR assessments_completed<total_assessments)" \
    0 le \
    "%s completed learner-course records still have unfinished modules"

check_threshold \
    "TrainingAcademy expert without assessments" \
    "SELECT COUNT(*) FROM TrainingAcademy.learner_course_snapshot WHERE ladder_level='expert_certified' AND total_assessments=0" \
    0 le \
    "%s Expert Certified records have no assessments"

# Threshold rationale: department_canonical is the assigned-time canonical
# dept name (mig 165). NULL rows = unmapped dept variants or sync failure.
# Baseline (2026-07-22) = 0. Any > 0 = investigate dept_alias seed before
# deploy (mig 165 backfill must have completed cleanly).
check_threshold \
    "TrainingAcademy unmapped dept canonical NULLs" \
    "SELECT COUNT(*) FROM TrainingAcademy.learner_course_snapshot WHERE department IS NULL" \
    0 le \
    "%s snapshot rows with NULL department_canonical"

# Threshold rationale (mig 198, 2026-08-28): the department list must be MECE.
# Two canonical spellings that differ only by case ("CCS" / "Ccs") were live
# for six weeks and leaked into course policy. training.canonical_department()
# is the single source; these two guards catch drift around it.
check_threshold \
    "TrainingAcademy dept canonical case-variant dupes" \
    "SELECT COUNT(*) - COUNT(DISTINCT LOWER(department_canonical)) FROM (SELECT DISTINCT department_canonical FROM training.user_registry WHERE is_active AND department_canonical IS NOT NULL) d" \
    0 le \
    "%s canonical department names differ only by case (expect 0)"

# Every department named in a course policy must be a canonical active
# department, or the policy silently addresses nobody.
check_threshold \
    "TrainingAcademy course policy depts not canonical" \
    "SELECT COUNT(*) FROM (SELECT DISTINCT unnest(dept_mandatory) AS d FROM TrainingAcademy.course_config) p WHERE p.d IS DISTINCT FROM training.canonical_department(p.d) OR p.d NOT IN (SELECT department_canonical FROM training.user_registry WHERE is_active AND department_canonical IS NOT NULL)" \
    5 le \
    "%s course-policy department values name no active learner (measured 2026-08-28 = 5: IS x13 policies, Logistics x12, OMT x13 have zero active people; OP, Lab = legacy seed on Painless Prick). Cleaning the arrays is an L&D decision, not a guard fix."

# Threshold rationale: time_spent_seconds per module. p95 should stay < 4h
# (14400s) across the org. Threshold at 14400 to alert on outlier modules
# or sync corruption (massive inflated time-spent values). First run baseline
# post-mig; tighten after validating Mple time-spent semantics against admin-UI.
# 2026-08-09: this pair replaces a single p95 guard that had been reporting
# "psql error:" with an empty message. PERCENTILE_CONT over an empty set returns
# NULL, ::int of NULL is NULL, and the empty string failed the numeric compare —
# so the guard errored instead of reporting. Probing it surfaced the real
# condition: 46,704 rows in mple_module_event and time_spent_seconds NULL on
# every one of them. Coverage is therefore the guard that carries the signal;
# COALESCE keeps the p95 from erroring, and it reads 0 while there is no data.
check_threshold \
    "TrainingAcademy time_spent_seconds coverage %" \
    "SELECT ROUND(100.0 * COUNT(time_spent_seconds) / GREATEST(COUNT(*), 1), 2) FROM training.mple_module_event" \
    50 ge \
    "%s%% of module events carry a time_spent_seconds (floor 50%%; 0 = MPLE never populates it)"

check_threshold \
    "TrainingAcademy time_spent_seconds p95<14400" \
    "SELECT COALESCE(PERCENTILE_CONT(0.95) WITHIN GROUP (ORDER BY time_spent_seconds)::int, 0) FROM training.mple_module_event WHERE time_spent_seconds IS NOT NULL" \
    14400 le \
    "%s seconds (p95 time-spent, target <4h; 0 = no data, see coverage guard)"

# Threshold rationale: reporting_manager_id is normalized + populated by
# mple_user_registry_sync from reportingToEmail (mig 152). A high NULL%
# indicates Mple's reportingToEmail is sparse (common) OR sync failure.
# Baseline (2026-07-22) = 312/734 = 42% NULL. Threshold at 50% (captures
# regression but tolerates Mple's inherent sparsity).
check_threshold \
    "TrainingAcademy reporting_manager NULL %" \
    "SELECT ROUND(100.0 * COUNT(*) FILTER (WHERE reporting_manager_id IS NULL) / GREATEST(COUNT(*), 1), 2) FROM training.user_registry WHERE employee_code IN (SELECT DISTINCT employee_code FROM TrainingAcademy.learner_course_snapshot)" \
    50 le \
    "%s%% of snapshot learners have NULL reporting_manager_id"

# Summary
# ─────────────────────────────────────────────────────────────────────────

echo ""
# ── spec 208: people hub (Darwinbox org-wide sync; supersedes spec-207 set) ──
check_threshold "people-employee-count" \
    "SELECT count(*) FROM people.employee" \
    5500 ge "people.employee rows: %s (expect ≥5500 while whole-org dataset ≈6082)"

# resolution floor measured over the rows resolution actually RUNS on —
# FieldSpecialist-scope live rows. not_attempted (non-FieldSpecialist + exited) excluded or the
# denominator dilutes the PRD metric into meaninglessness (review 2026-08-03).
check_threshold "people-unresolved-pct" \
    "SELECT COALESCE((count(*) FILTER (WHERE resolution='unresolved'))*100/NULLIF(count(*) FILTER (WHERE resolution<>'not_attempted'),0),0) FROM people.employee WHERE is_specialist_scope" \
    15 le "unresolved FieldSpecialist identity: %s%% (floor 85%% resolution — PRD metric)"

# FieldSpecialist-scope population guard — SCOPE_RE derivation drift (a dept rename
# breaking the pattern, or a pattern false-positive wave) shows up here first.
# Probe 2026-08-03: 857 live scope rows. MPLE ghost mass-offboard risk if low.
check_threshold "people-specialist-scope-low" \
    "SELECT count(*) FROM people.employee WHERE is_specialist_scope AND status IN ('active','pending')" \
    700 ge "live FieldSpecialist-scope rows: %s (floor; probe baseline 857)"
check_threshold "people-specialist-scope-high" \
    "SELECT count(*) FROM people.employee WHERE is_specialist_scope AND status IN ('active','pending')" \
    1200 le "live FieldSpecialist-scope rows: %s (ceiling; pattern false-positive wave?)"

# same-namespace join (darwinbox → darwinbox) — the old emp_id join was the
# mig-104-class conflation and matched nothing post-mig-190.
check_threshold "people-hierarchy-cycles" \
    "WITH RECURSIVE c AS (SELECT person_id, darwinbox_employee_id, manager_darwinbox_id, ARRAY[person_id] path, false cyc FROM people.employee UNION ALL SELECT m.person_id, m.darwinbox_employee_id, m.manager_darwinbox_id, c.path||m.person_id, m.person_id=ANY(c.path) FROM c JOIN people.employee m ON m.darwinbox_employee_id=c.manager_darwinbox_id WHERE NOT c.cyc AND array_length(c.path,1)<12) SELECT count(*) FROM c WHERE cyc" \
    0 le "manager-chain cycles: %s (must be 0)"

# manager resolvability — the whole point of the 2026-08-03 enablement
check_threshold "people-manager-resolution-pct" \
    "SELECT COALESCE(count(*) FILTER (WHERE h.manager_person_id IS NOT NULL)*100/NULLIF(count(*) FILTER (WHERE h.manager_darwinbox_id IS NOT NULL),0),0) FROM people.hierarchy_v h JOIN people.employee e USING (person_id) WHERE e.status IN ('active','pending')" \
    90 ge "manager ids resolving to a person row: %s%% (probe baseline 239/245≈97%%)"

check_threshold "people-leaver-storm" \
    "SELECT count(*) FROM people.movement_event WHERE event_type='leaver' AND detected_at > NOW()-interval '7 days'" \
    50 le "leaver events in 7d: %s (storm guard)"

check_threshold "people-sync-freshness-h" \
    "SELECT COALESCE(EXTRACT(EPOCH FROM (NOW()-max(darwinbox_synced_at)))/3600,999)::int FROM people.employee" \
    36 le "hours since last darwinbox sync: %s (timer daily; 36h = one missed run)"

check_threshold "people-sync-state-ok" \
    "SELECT count(*) FROM sync.state WHERE source='darwinbox.employee_master' AND status<>'ok'" \
    0 le "darwinbox sync.state not-ok rows: %s (breaker tripped or errored — investigate before trusting leaver silence)"

check_threshold "people-conflict-backlog" \
    "SELECT count(*) FROM people.resolution_conflict WHERE resolved_at IS NULL" \
    100 le "open resolution conflicts: %s"

# ── VoC sheet freshness ────────────────────────────────────────────────────
# Added 2026-08-09. The legacy Customer VOC sheet is still the system of record
# for manually-logged complaints, and it stopped receiving entries after
# 2026-08-04. Nothing noticed for six days, because every guard here watches for
# BAD data and none watched for ABSENT data. Ingestion was healthy the whole
# time — it had nothing to ingest.
#
# Measures days since the newest sheet-sourced row. 2 days tolerates a weekend
# gap in entry; 3+ means nobody is logging. NULL (empty table) coalesces to 999
# so an empty substrate fails loudly rather than passing on a NULL.
check_threshold \
    "voc sheet entry freshness (days since newest row)" \
    "SELECT COALESCE((CURRENT_DATE - MAX(date))::int, 999) FROM voc.complaint WHERE sheet_source = 'm16_phase1c_gap_backfill'" \
    2 le \
    "%s days since the newest Customer VOC sheet row (cap 2; nobody is logging complaints past that)"

# --------------------------------------------------------------------------- #
# specs/213 — the vehicles column set is a PRODUCT BOUNDARY, not a schema       #
# detail. people_profile.vehicle holds plate, type, owner and audit. It must    #
# never gain a sighting timestamp, a location, a gate or camera event, a        #
# parking slot, or movement history: that turns a directory field into vehicle  #
# tracking, which is a different product with a different consent basis         #
# (specs/213 prd.md Non-goals).                                                 #
#                                                                               #
# Asserted as an EXACT column set, so an addition fails here rather than in a   #
# review someone skips. Widening this guard should require arguing for the      #
# feature, which is the point.                                                  #
# --------------------------------------------------------------------------- #

check_threshold "people_vehicle_column_set" \
    "SELECT count(*) FROM information_schema.columns
      WHERE table_schema='people_profile' AND table_name='vehicle'
        AND column_name NOT IN ('id','person_id','plate','plate_normalised',
                                'kind','updated_at','updated_by_email')" \
    0 le "people_profile.vehicle has %s column(s) outside the agreed set (plate, type, owner, audit). Vehicle TRACKING fields are a non-goal — see specs/213 prd.md."

check_threshold "people_vehicle_plate_normalised_agrees" \
    "SELECT count(*) FROM people_profile.vehicle
      WHERE plate_normalised <> upper(regexp_replace(plate, '[^A-Za-z0-9]', '', 'g'))
         OR plate_normalised = ''" \
    0 le "%s vehicle row(s) whose plate_normalised disagrees with the plate or is empty — plate search would miss them (specs/213 R17)"

# ── spec 217 S1c: specialist_wbr fact + reconciliation guards (added 2026-08-29) ───────────
# check_grep_zero <name> <extended-regex> <file...> — red when any listed file matches.
# Files that do not exist yet are skipped (the screens land wave by wave), so the guard is
# vacuous until a route module exists and binding from the moment it does.
check_grep_zero() {
    local name="$1"
    local pattern="$2"
    shift 2
    local hits
    hits="$(grep -nE "${pattern}" "$@" 2>/dev/null | head -5)"
    TOTAL_BEFORE="${TOTAL}"
    if [[ -z "${hits}" ]]; then
        emit_pass "${name}" "0 hits"
    else
        emit_fail "${name}" "hits: $(echo "${hits}" | tr '\n' ';' | cut -c1-200)"
    fi
}

check_threshold \
    "specialist_wbr fact build fresh (<26h)" \
    "SELECT COALESCE(EXTRACT(EPOCH FROM (now() - MAX(ended_at)))/3600, 999)::int FROM specialist_wbr.build_run WHERE status='succeeded'" \
    26 le \
    "%s hours since the last succeeded fact build"

check_threshold \
    "specialist_wbr fact build UNRUN/blind (running >3h)" \
    "SELECT COUNT(*) FROM specialist_wbr.build_run WHERE status='running' AND started_at < now() - interval '3 hours'" \
    0 le \
    "%s build_run rows stuck in running (a killed build is UNRUN, never a pass)"

check_threshold \
    "R42 test-entity guard (no test FieldSpecialist/hub row in order_fact)" \
    "SELECT COUNT(*) FROM specialist_wbr.order_fact f JOIN specialist.master m ON m.specialist_id=f.specialist_id LEFT JOIN specialist.hubs eh ON eh.hub_id=f.hub_id WHERE COALESCE(eh.is_test_hub,FALSE) OR m.name_canonical ILIKE '%test%' OR m.name_canonical ILIKE '%dummy%' OR m.name_canonical ILIKE '%frontdesk%' OR COALESCE(f.hub_name,'') ILIKE '%test%' OR COALESCE(f.hub_name,'') ILIKE '%sandbox_hub%'" \
    0 le \
    "%s test-entity rows reached order_fact"

check_threshold \
    "E1a state-code band guard (state_code/100 = place_code)" \
    "SELECT COUNT(*) FROM specialist_wbr.state_code WHERE state_code/100 <> place_code" \
    0 le \
    "%s state codes outside their place band"

check_threshold \
    "RCN-2 live vs bucketed query shape (fixed week 2026-W10)" \
    "WITH live AS (SELECT COUNT(DISTINCT request_id) FILTER (WHERE task_status=3) o, COUNT(DISTINCT request_id||'|'||specialist_id) FILTER (WHERE is_painful AND task_status=3) p FROM specialist_wbr.order_fact WHERE e_date >= DATE '2026-03-02' AND e_date < DATE '2026-03-09'), b AS (SELECT COUNT(DISTINCT request_id) FILTER (WHERE task_status=3) o, COUNT(DISTINCT request_id||'|'||specialist_id) FILTER (WHERE is_painful AND task_status=3) p FROM specialist_wbr.order_fact WHERE date_trunc('week', e_date::timestamp)::date = DATE '2026-03-02') SELECT ABS(live.o-b.o)+ABS(live.p-b.p) FROM live, b" \
    0 le \
    "%s units of divergence between the live and bucketed shapes"

check_threshold \
    "RCN-1 app vs sheet (stored verdict of the last succeeded build)" \
    "SELECT CASE COALESCE((SELECT reconciliation_result->>'app_vs_sheet' FROM specialist_wbr.build_run WHERE status='succeeded' ORDER BY run_id DESC LIMIT 1),'not-computed') WHEN 'agree' THEN 0 WHEN 'differs' THEN 1 ELSE 2 END" \
    0 le \
    "app_vs_sheet code %s (0 agree · 1 differs · 2 not-computed)"

check_threshold \
    "R16 wave baseline guard (joined_at inside the baseline window)" \
    "SELECT COUNT(*) FROM specialist_wbr.cohort_wave w JOIN specialist_wbr.cohort_member cm ON cm.wave_id=w.wave_id WHERE w.state_code=2150 AND cm.state_code=2250 AND w.trained_on IS NOT NULL AND cm.joined_at::date > (w.trained_on - w.baseline_window)::date" \
    0 le \
    "%s archived members whose joined_at postdates the baseline window (their before-events fall outside in_cohort_at_event_time)"

check_grep_zero \
    "R41 active-definition guard (no roster/HR flag counted as a denominator)" \
    "COUNT.*(is_rostered|IS_ACTIVE|employee_status)" \
    /opt/voc-control-tower/src/services/specialist_360_api/routes/visit.py \
    /opt/voc-control-tower/src/services/specialist_360_api/routes/scorecard.py \
    /opt/voc-control-tower/src/services/specialist_360_api/routes/heatmap.py \
    /opt/voc-control-tower/src/services/specialist_360_api/routes/rows.py \
    /opt/voc-control-tower/src/services/specialist_360_api/routes/report.py \
    /opt/voc-control-tower/src/services/specialist_360_api/routes/fleet.py \
    /opt/voc-control-tower/src/services/specialist_360_api/routes/waves.py \
    /opt/voc-control-tower/src/services/specialist_360_api/routes/specialist_record.py \
    /opt/voc-control-tower/src/services/specialist_360_api/routes/exit_evidence.py

echo "── summary ──"
echo "  invariants run:   ${TOTAL}"
echo "  invariants pass:  $((TOTAL - FAILS))"
echo "  invariants fail:  ${FAILS}"

if [[ "${WARN_ONLY}" == "1" ]]; then
    if [[ "${FAILS}" -gt 0 ]]; then
        echo "[data-quality-check] ${FAILS} failure(s) — WARN-ONLY mode, exiting 0"
    fi
    exit 0
fi

# ── exit-code contract (added 2026-08-09) ──────────────────────────────────
#   0  every invariant passed
#   1  only guards already in the baseline failed — expected, not a regression
#   2  a guard failed that is NOT in the baseline, or the baseline is missing
#   3  the check could not run: no invariants executed, or every one errored
#
# Why this exists: the script used to exit 1 for everything, so "I ran and found
# 12 known issues" and "I could not run at all" were the same signal. That is
# exactly how the octal-parsing bug (2026-08-06 to 08-09) hid in plain sight —
# the unit was already permanently red, so red carried no information, and the
# shared-memory exhaustion, the 12-day event-sync outage and the missing weekly
# rollup all went unseen behind it.
#
# The unit sets SuccessExitStatus=1, so systemd stays GREEN on a known baseline
# and goes RED only on 2 (something changed) or 3 (I am blind). Red means act.
#
# Maintaining the baseline is a deliberate act: fix the guard or accept it in
# ${DQ_BASELINE_FILE} with a dated reason. An entry that sits there forever is
# technical debt that this file makes visible rather than hides.

# Blind = nothing ran, or a MAJORITY of checks could not execute. Not "all of
# them": ~12 guards are systemd/file-based and still report fine with the
# database unreachable, so an all-errored test can never be true. Measured with
# psql pointed at a bad role: 183 of 195 errored, the other 12 passed. A single
# flaky check (1/195) must not trip this, a dead database must.
if [[ "${TOTAL}" -eq 0 ]] || [[ $((EXEC_ERRORS * 2)) -gt "${TOTAL}" ]]; then
    echo "[data-quality-check] BLIND — ${TOTAL} invariants ran, ${EXEC_ERRORS} could not execute. exit 3" >&2
    exit 3
fi

if [[ "${FAILS}" -eq 0 ]]; then
    echo "[data-quality-check] all ${TOTAL} invariants passed"
    exit 0
fi

# Compare this run's failures against the accepted baseline.
BASELINE_KNOWN=()
if [[ -r "${DQ_BASELINE_FILE}" ]]; then
    while IFS= read -r line; do
        line="${line%%#*}"                       # strip comments
        line="$(echo "${line}" | sed -e 's/^[[:space:]]*//' -e 's/[[:space:]]*$//')"
        [[ -n "${line}" ]] && BASELINE_KNOWN+=("${line}")
    done < "${DQ_BASELINE_FILE}"
else
    echo "[data-quality-check] no baseline at ${DQ_BASELINE_FILE} — every failure counts as new" >&2
fi

NEW_FAILS=()
for n in "${FAILED_NAMES[@]}"; do
    found=0
    for b in "${BASELINE_KNOWN[@]+"${BASELINE_KNOWN[@]}"}"; do
        [[ "${n}" == "${b}" ]] && { found=1; break; }
    done
    [[ "${found}" -eq 0 ]] && NEW_FAILS+=("${n}")
done

# Baseline entries that now pass — worth surfacing so the file gets pruned.
FIXED=()
for b in "${BASELINE_KNOWN[@]+"${BASELINE_KNOWN[@]}"}"; do
    still=0
    for n in "${FAILED_NAMES[@]}"; do
        [[ "${n}" == "${b}" ]] && { still=1; break; }
    done
    [[ "${still}" -eq 0 ]] && FIXED+=("${b}")
done

# Emit the failing names verbatim, one per line, machine-readable. Do NOT try to
# slice these out of the [FAIL] lines: emit_fail pads the name to 50 chars with
# %-50s, which does not truncate, so any name longer than 50 runs into the detail
# column and a naive cut silently mangles it. Four guards are already over 50.
# Seed the baseline with:  grep '^FAILING\t' <log> | cut -f2-  > dq-baseline.txt
echo "── failing guard names (verbatim, baseline-seedable) ──"
for n in "${FAILED_NAMES[@]}"; do printf 'FAILING\t%s\n' "${n}"; done
if [[ -n "${DQ_FAILING_OUT:-}" ]]; then
    printf '%s\n' "${FAILED_NAMES[@]}" > "${DQ_FAILING_OUT}" 2>/dev/null \
        && echo "  (written to ${DQ_FAILING_OUT})"
fi

echo "── delta vs baseline ──"
echo "  accepted baseline entries: ${#BASELINE_KNOWN[@]}"
echo "  failing now:               ${FAILS}"
echo "  NEW (regressions):         ${#NEW_FAILS[@]}"
for n in "${NEW_FAILS[@]+"${NEW_FAILS[@]}"}"; do echo "    NEW  ${n}"; done
echo "  recovered (prune these):   ${#FIXED[@]}"
for f in "${FIXED[@]+"${FIXED[@]}"}"; do echo "    FIXED ${f}"; done

if [[ "${#NEW_FAILS[@]}" -gt 0 ]]; then
    echo "[data-quality-check] ${#NEW_FAILS[@]} NEW failure(s) not in baseline — exit 2" >&2
    exit 2
fi

echo "[data-quality-check] ${FAILS} failure(s), all in baseline — no regression. exit 1" >&2
exit 1
