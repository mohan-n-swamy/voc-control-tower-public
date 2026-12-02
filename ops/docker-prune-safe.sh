#!/usr/bin/env bash
# Safe weekly docker cleanup — replaces the raw root-cron prune line.
#
# Incident 2026-08-16 04:00 UTC: `docker image prune -af` untagged the IN-USE
# voc-ct-voc-orchestrator:latest (Docker 28.2.2 daemon anomaly — the image was
# protected by a running container, yet the tag vanished; likely a race with
# constant `docker run --rm` worker churn on that one tag). All 62 docker-run
# timer units AND the voc-ct-alert@ email channel run that single tag, so the
# cron fleet and its alerting died together for ~26 hours.
#
# Rules encoded here:
#   1. Never `docker image prune -a` on this box — dangling-only (`-f`).
#   2. Builder prune keeps recent cache instead of wiping it all.
#   3. After pruning, verify the orchestrator tag still resolves; self-heal by
#      re-tagging from the running container's pinned image ID if it doesn't.
#   4. Exit non-zero on any anomaly so the systemd unit's OnFailure alert fires.
set -uo pipefail

TAG="voc-ct-voc-orchestrator:latest"
CONTAINER="voc-ct-voc-orchestrator"

log() { logger -t voc-ct-prune -p "user.${2:-info}" "$1"; echo "$1"; }

log "prune start (dangling images + builder cache >10GB)"
docker image prune -f
docker builder prune -f --keep-storage=10GB

if docker image inspect "${TAG}" >/dev/null 2>&1; then
    log "tag check OK: ${TAG} resolves"
    exit 0
fi

log "TAG MISSING after prune: ${TAG} — attempting self-heal from running container" err
img="$(docker inspect "${CONTAINER}" --format '{{.Image}}' 2>/dev/null || true)"
if [[ -n "${img}" ]] && docker tag "${img}" "${TAG}"; then
    log "self-healed: re-tagged ${img} as ${TAG}" warning
    # Still exit non-zero: the untag anomaly fired again and must be seen.
    exit 1
fi

log "SELF-HEAL FAILED: ${TAG} missing and no running ${CONTAINER} to re-tag from" err
exit 1
