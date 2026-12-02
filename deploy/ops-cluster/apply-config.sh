#!/usr/bin/env bash
# Push the repo's cluster config into namespace ops: the proxy server config and the
# scripts two CronJobs mount. The current objects are saved under $BACKUP_DIR first.
#
#   deploy/ops-cluster/apply-config.sh [--restart-proxy]
#
# ConfigMaps:
#   voc-ct-nginx                default.conf           <- deploy/ops-cluster/nginx/default.conf
#   voc-ct-data-quality-script  data-quality-check.sh  <- ops/data-quality-check.sh
#                               dq-baseline.txt        <- deploy/ops-cluster/dq-baseline.txt
#   voc-ct-pat-expiry-script    snowflake-pat-expiry-check.py <- ops/snowflake-pat-expiry-check.py
set -euo pipefail

REPO="$(cd "$(dirname "$0")/../.." && pwd)"
KCTX="${KCTX:-ops}"
NS=ops
BACKUP_DIR="${BACKUP_DIR:-$HOME/ops-vps-migration/voc-k8s-backup/$(date +%Y%m%d-%H%M%S)}"
kc() { kubectl --context="$KCTX" -n "$NS" "$@"; }

mkdir -p "$BACKUP_DIR"
for cm in voc-ct-nginx voc-ct-data-quality-script voc-ct-pat-expiry-script; do
  kc get cm "$cm" -o yaml > "$BACKUP_DIR/$cm.yaml" 2>/dev/null || rm -f "$BACKUP_DIR/$cm.yaml"
done
echo "backups in $BACKUP_DIR"

# The proxy loads default.conf only at start; test it in a throwaway nginx first.
docker run --rm -v "$REPO/deploy/ops-cluster/nginx/default.conf:/etc/nginx/conf.d/default.conf:ro" \
  nginx:1.27-alpine sh -c 'printf "set \$voc_internal_key x;\nset \$netra_internal_key y;\n" > /etc/nginx/voc-internal-key.conf && nginx -t -q' \
  || { echo "nginx -t failed; nothing applied" >&2; exit 1; }

apply_cm() {
  local name="$1"; shift
  local args=()
  while [ $# -gt 0 ]; do args+=(--from-file="$1=$2"); shift 2; done
  kc create configmap "$name" "${args[@]}" --dry-run=client -o yaml \
    | kubectl label --local -f - app.kubernetes.io/part-of=voc-control-tower -o yaml \
    | kc apply -f -
}
apply_cm voc-ct-nginx default.conf "$REPO/deploy/ops-cluster/nginx/default.conf"
apply_cm voc-ct-data-quality-script data-quality-check.sh "$REPO/ops/data-quality-check.sh" \
  dq-baseline.txt "$REPO/deploy/ops-cluster/dq-baseline.txt"
apply_cm voc-ct-pat-expiry-script snowflake-pat-expiry-check.py "$REPO/ops/snowflake-pat-expiry-check.py"

if [ "${1:-}" = --restart-proxy ]; then
  kc rollout restart deploy/voc-ct-proxy
  kc rollout status deploy/voc-ct-proxy --timeout=180s
fi
