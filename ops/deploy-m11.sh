#!/usr/bin/env bash
# ops/deploy-m11.sh — atomic M11 W1 TelephonyProvider cutover.
#
# Sequence (per docs/plans/TelephonyProvider-spec.md §11 + stress-test iter-2):
#   1. pg_dump pre-snapshot (PRESERVE — paid LLM data)
#   2. Stop stt + cdr-import + call-summary timers (prevents writes during cutover)
#   3. Apply mig 061 (ALTER TABLE SET SCHEMA — atomic txn, sub-second)
#   4. docker compose restart voc-orchestrator + telephony-provider-api
#   5. Start timers
#   6. Run ops/verify-m11.sh (V1-V10 V-gate)
#
# Run on VPS as root:
#   sudo bash /opt/voc-control-tower/ops/deploy-m11.sh
#
# Idempotent: re-running after success is a no-op (mig 061 self-records).

set -euo pipefail

REPO_DIR="${REPO_DIR:-/opt/voc-control-tower}"
BACKUP_DIR="${BACKUP_DIR:-${REPO_DIR}/backups}"
STAMP="$(date -u +%Y-%m-%dT%H-%M-%SZ)"
SNAPSHOT="${BACKUP_DIR}/pre-m11-${STAMP}.sql.gz"

mkdir -p "${BACKUP_DIR}"

echo "[deploy-m11] step 1/6 — pg_dump pre-snapshot"
docker exec voc-ct-db pg_dump \
    -U voc_ct_admin \
    -d voc_control_tower \
    --schema=nps --schema=workbench --schema=TelephonyProvider --schema=audit \
    | gzip > "${SNAPSHOT}"
test -s "${SNAPSHOT}" || { echo "snapshot empty — abort"; exit 1; }
echo "    snapshot: ${SNAPSHOT} ($(du -h "${SNAPSHOT}" | cut -f1))"

echo "[deploy-m11] step 2/6 — stop writer timers"
for t in voc-ct-stt-worker.timer voc-ct-cdr-import.timer voc-ct-call-summary-backfill.timer; do
    systemctl stop "${t}" 2>/dev/null || true
done

echo "[deploy-m11] step 3/6 — apply mig 061"
cd "${REPO_DIR}"
set -a; source .env; set +a  # auto-export so subshells see the vars
# Override DATABASE_URL with host-side connection. The .env value uses the
# container-DNS host (voc-ct-db:5432) which doesn't resolve when migrate.sh
# runs on the host shell.
DATABASE_URL="postgresql://voc_ct_admin:${VOC_PG_ADMIN_PASSWORD}@localhost:5434/voc_control_tower" \
    bash ops/migrate.sh

echo "[deploy-m11] step 4/6 — restart services"
docker compose restart voc-orchestrator || true
# telephony-provider-api container will be created on first 'up' after compose file is updated
docker compose up -d telephony-provider-api

echo "[deploy-m11] step 5/6 — start timers"
systemctl daemon-reload
systemctl enable --now voc-ct-call-summary-backfill.timer
for t in voc-ct-stt-worker.timer voc-ct-cdr-import.timer; do
    systemctl start "${t}" 2>/dev/null || true
done

echo "[deploy-m11] step 6/6 — verify"
bash "${REPO_DIR}/ops/verify-m11.sh"

echo "[deploy-m11] DONE — snapshot retained at ${SNAPSHOT}"
