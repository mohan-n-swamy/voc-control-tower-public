#!/usr/bin/env bash
# Shared deploy safety functions. Sourced by ops/deploy.sh; no standalone work.

# Highest-risk case/complaint writers observed during migration incidents plus
# direct table-maintenance writers. Deliberately excludes gated workflows.
MIGRATION_WORKER_TIMERS=(
    voc-ct-m20-routing.timer
    voc-ct-m23-embed.timer
    voc-ct-freshdesk-voc-ingestor.timer
    voc-ct-voc-summary.timer
    voc-ct-voc-complaints-refresh.timer
    voc-ct-voc-complaints-reflect.timer
    voc-ct-voc-capa-export.timer
    voc-ct-voc-capa-sync.timer
    voc-ct-capa-sla-breach.timer
    voc-ct-voc-complaints-sheet-flush.timer
    voc-ct-voc-complaints-sheet-gap.timer
    voc-ct-voc-category-classify.timer
    voc-ct-case-summary-backfill.timer
    voc-ct-call-summary-backfill.timer
    voc-ct-case-action-purge.timer
)

QUIESCED_MIGRATION_TIMERS=()
MIGRATION_QUIESCENCE_ARMED=0

deploy_safety_log() {
    if declare -F log >/dev/null 2>&1; then
        log "$*"
    else
        echo "[deploy-safety] $*"
    fi
}

quiesce_migration_workers() {
    QUIESCED_MIGRATION_TIMERS=()

    if ! command -v systemctl >/dev/null 2>&1; then
        deploy_safety_log "systemctl unavailable; migration worker quiescence skipped."
        return 0
    fi
    if ! systemctl list-units --type=timer --no-legend >/dev/null; then
        echo "[deploy.sh] ERROR: systemd timer state cannot be queried; refusing unquiesced migration." >&2
        return 1
    fi

    MIGRATION_QUIESCENCE_ARMED=1
    deploy_safety_log "Quiescing active case workers for migrations..."

    local timer service
    for timer in "${MIGRATION_WORKER_TIMERS[@]}"; do
        if systemctl is-active --quiet "${timer}"; then
            QUIESCED_MIGRATION_TIMERS+=("${timer}")
            service="${timer%.timer}.service"
            systemctl stop "${timer}" "${service}"
            deploy_safety_log "  stopped ${timer} + ${service}"
        fi
    done

    deploy_safety_log "Migration workers quiesced: ${#QUIESCED_MIGRATION_TIMERS[@]} active timer(s)."
}

restore_migration_workers() {
    [[ "${MIGRATION_QUIESCENCE_ARMED}" == "1" ]] || return 0

    local failed=0 timer
    deploy_safety_log "Restoring previously active migration worker timers..."
    for timer in "${QUIESCED_MIGRATION_TIMERS[@]}"; do
        if systemctl start "${timer}"; then
            deploy_safety_log "  restored ${timer}"
        else
            echo "[deploy.sh] ERROR: failed to restore ${timer}." >&2
            failed=1
        fi
    done

    if [[ "${failed}" == "0" ]]; then
        MIGRATION_QUIESCENCE_ARMED=0
    fi
    return "${failed}"
}

reload_prometheus() {
    local reload_url="${PROMETHEUS_RELOAD_URL:-http://localhost:9090/-/reload}"
    local ready_url="${PROMETHEUS_READY_URL:-http://localhost:9090/-/ready}"
    local max_wait="${PROMETHEUS_RELOAD_MAX_WAIT:-30}"
    local count=0

    if [[ ! "${max_wait}" =~ ^[1-9][0-9]*$ ]]; then
        echo "[deploy.sh] ERROR: PROMETHEUS_RELOAD_MAX_WAIT must be a positive integer." >&2
        return 1
    fi

    deploy_safety_log "Reloading Prometheus configuration via ${reload_url}"
    if ! curl -fsS --max-time 10 -X POST "${reload_url}" >/dev/null; then
        echo "[deploy.sh] ERROR: Prometheus configuration reload failed." >&2
        echo "[deploy.sh]        Existing in-memory configuration was left running." >&2
        return 1
    fi

    until curl -fsS --max-time 5 "${ready_url}" >/dev/null; do
        count=$((count + 1))
        if [[ "${count}" -ge "${max_wait}" ]]; then
            echo "[deploy.sh] ERROR: Prometheus not ready after reload (${max_wait}s)." >&2
            return 1
        fi
        sleep 1
    done
    deploy_safety_log "Prometheus reload ready."
}
