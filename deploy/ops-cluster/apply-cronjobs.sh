#!/usr/bin/env bash
# Regenerate cronjobs.yaml from ops/systemd at an image tag and apply it without
# changing anyone's suspend state: CronJobs that already exist keep their live
# spec.suspend, new ones arrive suspended (gen_cronjobs.py emits suspend: true).
#
#   deploy/ops-cluster/apply-cronjobs.sh <image-tag> [--dry-run]
set -euo pipefail

TAG="${1:?usage: apply-cronjobs.sh <image-tag> [--dry-run]}"
MODE="${2:-}"
KCTX="${KCTX:-ops}"
NS=ops
REPO="$(cd "$(dirname "$0")/../.." && pwd)"
PY="$REPO/.venv/bin/python"; [ -x "$PY" ] || PY=python3
IMAGE="ghcr.io/example-org/voc-control-tower:latest:$TAG"

"$PY" "$REPO/deploy/ops-cluster/gen_cronjobs.py" --image "$IMAGE" --context "$KCTX" \
  > "$REPO/deploy/ops-cluster/cronjobs.yaml"

live="$(mktemp)"; out="$(mktemp)"
trap 'rm -f "$live" "$out"' EXIT
kubectl --context="$KCTX" -n "$NS" get cronjob -o json > "$live"

"$PY" - "$REPO/deploy/ops-cluster/cronjobs.yaml" "$live" > "$out" <<'PY'
import json, sys, yaml
docs = [d for d in yaml.safe_load_all(open(sys.argv[1])) if d]
live = {i["metadata"]["name"]: bool(i["spec"].get("suspend")) for i in json.load(open(sys.argv[2]))["items"]}
for d in docs:
    n = d["metadata"]["name"]
    d["spec"]["suspend"] = live.get(n, True)
    print(f"{n:55} suspend={d['spec']['suspend']}{'' if n in live else '  (new)'}", file=sys.stderr)
yaml.safe_dump_all(docs, sys.stdout, sort_keys=False)
PY

if [ "$MODE" = --dry-run ]; then
  kubectl --context="$KCTX" -n "$NS" apply --dry-run=server -f "$out"
else
  kubectl --context="$KCTX" -n "$NS" apply -f "$out"
fi
