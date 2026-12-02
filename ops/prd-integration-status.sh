#!/usr/bin/env bash
set -euo pipefail

ALLOW_INCOMPLETE=0
ENV_FILE="${VOC_CT_ENV_FILE:-.env}"
if [[ "${1:-}" == "--allow-incomplete" ]]; then
    ALLOW_INCOMPLETE=1
elif [[ -n "${1:-}" ]]; then
    echo "usage: $0 [--allow-incomplete]" >&2
    exit 2
fi

read_flag() {
    local name="$1" default="$2" value=""
    value="${!name:-}"
    if [[ -z "${value}" && -f "${ENV_FILE}" ]]; then
        value="$(sed -n "s/^${name}=//p" "${ENV_FILE}" | tail -n 1)"
    fi
    printf '%s' "${value:-${default}}"
}

emit() {
    local name="$1" status="$2" reason="$3"
    printf 'PRD-INTEGRATION %s status=%s reason=%s\n' "${name}" "${status}" "${reason}"
    [[ "${status}" == "ready" ]] && READY=$((READY + 1)) || NOT_READY=$((NOT_READY + 1))
}

READY=0
NOT_READY=0

if [[ "$(read_flag EXECUTE_EMAIL_DISPATCH 0)" != "1" ]]; then
    emit email disabled EXECUTE_EMAIL_DISPATCH_0
elif [[ "$(read_flag EMAIL_SEND_CANARY_VERIFIED 0)" == "1" ]]; then
    emit email ready canary_verified
else
    emit email unproven live_send_requires_canary
fi

if [[ "$(read_flag VOC_CT_SHEET_WRITER_DRY_RUN 1)" != "0" ]]; then
    emit sheet disabled VOC_CT_SHEET_WRITER_DRY_RUN_1
elif [[ "$(read_flag SHEET_RECONCILIATION_VERIFIED 0)" == "1" ]]; then
    emit sheet ready reconciliation_verified
else
    emit sheet unproven live_write_requires_reconciliation
fi

[[ "$(read_flag SCHEDULER_PENALTY_CONTRACT_VERIFIED 0)" == "1" ]] \
    && emit scheduler ready contract_verified \
    || emit scheduler blocked write_contract_not_frozen

if [[ "$(read_flag TelephonyProvider_DRY_RUN 1)" != "0" ]]; then
    emit TelephonyProvider blocked recording_access_unproven
elif [[ "$(read_flag TelephonyProvider_FRESH_CALL_VERIFIED 0)" == "1" ]]; then
    emit TelephonyProvider ready fresh_call_verified
else
    emit TelephonyProvider unproven live_recording_replay_required
fi

if [[ "$(read_flag CAPA_BRIDGE_ENABLED 0)" != "1" ]]; then
    emit capa disabled CAPA_BRIDGE_ENABLED_0
elif [[ "$(read_flag CAPA_CONTRACT_REPLAY_VERIFIED 0)" == "1" ]]; then
    emit capa ready contract_replay_verified
else
    emit capa unproven contract_replay_reconciliation_required
fi

[[ "$(read_flag PRD_OUTCOMES_VERIFIED 0)" == "1" ]] \
    && emit outcomes ready business_metrics_verified \
    || emit outcomes unproven business_metrics_not_measured

printf 'PRD-INTEGRATION-SUMMARY ready=%d not_ready=%d\n' "${READY}" "${NOT_READY}"
[[ "${ALLOW_INCOMPLETE}" == "1" || "${NOT_READY}" == "0" ]]
