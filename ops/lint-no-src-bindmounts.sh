#!/usr/bin/env bash
# ops/lint-no-src-bindmounts.sh — G-guard: no host CODE bind-mounts into containers.
#
# Why (spec 059 T-1.3, 2026-07-02): the WBR weekly tracker once bind-mounted 19
# scripts/lib files from /opt/voc-control-tower so the timer ran "current" host
# code over a stale image. That pattern silently forks runtime code from the
# built artifact: the image says one commit, the container executes another —
# /healthz GIT_SHA proof becomes a lie and deploys stop being reproducible.
# Code reaches a container ONLY by being baked into the image (Dockerfile COPY).
#
# What it bans — any `-v` / volume mapping whose HOST side is a repo code path:
#   .../voc-control-tower/src/...    .../voc-control-tower/scripts/...
#   any single-file *.py mount       .../voc-control-tower/docs/*.sql
# What stays legal: secrets (/opt/app-secrets), .env, gws keyrings, and DATA
# mounts (state/, data/outputs, writable docs/ output dirs are judged by suffix).
#
# Scanned: ops/systemd/*.service + docker-compose*.yml (tracked files only).
# Exit 1 on any hit. Wire: ops/lint-all.sh.

set -uo pipefail
cd "$(dirname "$0")/.."

RED=$'\033[0;31m'; GREEN=$'\033[0;32m'; CYAN=$'\033[0;36m'; NC=$'\033[0m'
TAG="[no-src-bindmounts]"
fails=0

# Host-side code-path patterns (POSIX ERE), checked against the host half of a mount.
CODE_PATTERNS=(
    '/voc-control-tower/src(/|:)'
    '/voc-control-tower/scripts(/|:)'
    '\.py:'
    '/voc-control-tower/docs/[^:]*\.sql:'
)

scan_file() {
    local f="$1" matches line pat
    # systemd: "-v host:container"; compose: "- host:container" list items.
    # `|| true`: zero mount lines in a file is a PASS, not a grep failure.
    matches=$(grep -nE '(-v[[:space:]]+|^[[:space:]]*-[[:space:]]+)/[^[:space:]]+:[^[:space:]]+' "$f" 2>/dev/null || true)
    [ -n "$matches" ] || return 0
    while IFS= read -r line; do
        for pat in "${CODE_PATTERNS[@]}"; do
            if echo "$line" | grep -qE "$pat"; then
                echo "${RED}${TAG} CODE MOUNT${NC} ${f}:${line%%:*} — ${line#*:}"
                fails=1
                break
            fi
        done
    done <<< "$matches"
}

count=0
for f in ops/systemd/*.service docker-compose*.yml; do
    [ -f "$f" ] || continue
    count=$((count+1))
    scan_file "$f"
done

echo "${CYAN}${TAG}${NC} Scanned: ${count} files (systemd units + compose)."
if [ "$fails" -ne 0 ]; then
    echo "${RED}${TAG} FAILED — host code bind-mount(s) found. Bake the file into the image (Dockerfile COPY) instead.${NC}"
    exit 1
fi
echo "${GREEN}${TAG} PASSED.${NC}"
