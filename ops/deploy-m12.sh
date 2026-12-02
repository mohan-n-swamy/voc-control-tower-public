#!/usr/bin/env bash
# ops/deploy-m12.sh — M12 W3 freshdesk_recent rollout.
#
# Sequence:
#   1. Apply mig 067 (creates voc_freshdesk_recent role + freshdesk_recent schema)
#   2. docker compose up freshdesk-recent-api on :8016
#   3. systemd reload + enable hourly refresh timer
#   4. Run ops/verify-m12.sh smoke
#
# Run on VPS as root:
#   sudo bash /opt/voc-control-tower/ops/deploy-m12.sh
#
# Idempotent: mig 067 self-records; compose / systemctl re-runs are no-ops.
#
# NOTE: nginx-proxy route (/freshdesk-recent/*) is added manually per
# ops/nginx/app.example.org.conf header — FULL `docker restart nginx-proxy`
# required after editing /opt/nginx-proxy/nginx.conf.

set -euo pipefail

REPO_DIR="${REPO_DIR:-/opt/voc-control-tower}"

echo "[deploy-m12] step 1/4 — apply mig 067"
cd "${REPO_DIR}"
set -a; source .env; set +a
# Host-side connection (override container-DNS DATABASE_URL).
DATABASE_URL="postgresql://voc_ct_admin:${VOC_PG_ADMIN_PASSWORD}@localhost:5434/voc_control_tower" \
    bash ops/migrate.sh

echo "[deploy-m12] step 2/4 — bring up freshdesk-recent-api"
docker compose up -d freshdesk-recent-api

# Wait for healthcheck.
for i in 1 2 3 4 5 6 7 8 9 10; do
    if curl -fsS http://127.0.0.1:8016/healthz >/dev/null 2>&1; then
        echo "    /healthz ok after ${i} attempt(s)"
        break
    fi
    sleep 2
done

echo "[deploy-m12] step 3/4 — enable hourly refresh timer"
SYSTEMD_DIR="/etc/systemd/system"
if [[ -d "${SYSTEMD_DIR}" ]]; then
    install -m 0644 "${REPO_DIR}/ops/systemd/voc-ct-freshdesk-recent-refresh.service" "${SYSTEMD_DIR}/"
    install -m 0644 "${REPO_DIR}/ops/systemd/voc-ct-freshdesk-recent-refresh.timer"   "${SYSTEMD_DIR}/"
    systemctl daemon-reload
    systemctl enable --now voc-ct-freshdesk-recent-refresh.timer
    systemctl status --no-pager voc-ct-freshdesk-recent-refresh.timer | head -5 || true
else
    echo "    (no ${SYSTEMD_DIR} — skipping systemd install; macOS dev?)"
fi

echo "[deploy-m12] step 4/4 — verify"
bash "${REPO_DIR}/ops/verify-m12.sh"

echo "[deploy-m12] DONE"
echo ""
echo "Next manual step (NOT idempotent across machines):"
echo "  1. Patch /opt/nginx-proxy/nginx.conf with /freshdesk-recent/* block from"
echo "     ops/nginx/app.example.org.conf"
echo "  2. docker exec nginx-proxy nginx -t"
echo "  3. docker restart nginx-proxy   # FULL restart (DNS cache)"
echo "  4. curl -sI https://app.example.org/freshdesk-recent/healthz   # 302 (auth-gated)"
