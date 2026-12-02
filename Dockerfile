# syntax=docker/dockerfile:1.6
# Multi-stage build — single image for hot services AND cron workers.
# Hot services: docker compose (command overrides CMD below).
# Cron workers: invoked directly as `python -m src.workers.<name>` from launchd on VPS.
# Both use the same runtime layer so VPS image cache stays lean.

# ── Stage 1: builder ──────────────────────────────────────────────────────────
FROM python:3.11-slim AS builder

WORKDIR /app

RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        build-essential \
        curl \
    && rm -rf /var/lib/apt/lists/*

COPY requirements.txt ./
RUN pip install --user --no-cache-dir -r requirements.txt

# NOTE: the React/Vite dashboard bundle is built by Dockerfile.auth-gate (which
# extends this runtime with a node build stage), NOT here. Keeping the frontend
# stage out of THIS shared Dockerfile avoids BuildKit resolving the node build
# transitively for all 11 services + 7 workers on every ops/ship-backend.sh
# deploy (+15-30s + cache invalidation for services that never touch the bundle).
# Adversary-confirmed 2026-07-22 (wf_268e715c-06b, H2). auth-gate → Dockerfile.auth-gate.

# ── Stage 2: runtime ──────────────────────────────────────────────────────────
FROM python:3.11-slim AS runtime

# curl needed for /healthz checks; ca-certificates for TLS to Snowflake/Anthropic
RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        curl \
        ca-certificates \
    && rm -rf /var/lib/apt/lists/*

# Google Workspace CLI (gws) — pinned x86_64 Linux release for voc-sheet-sync
# (LLD §9). Pre-built binary from googleworkspace/cli@v0.22.5; sha256 from the
# official .sha256 sidecar. OAuth creds (per-user, never baked into image) must
# be mounted at /home/voc/.gws/work from host at runtime.
ARG GWS_VERSION=0.22.5
ARG GWS_SHA256=de78ecdbd2f1a84cca0063a7ecbc440240fc14b6ebccbb17f4646b792a8c5c1f
RUN set -eux \
    && mkdir -p /tmp/gws \
    && cd /tmp/gws \
    && curl -fsSL -o gws.tgz "https://github.com/googleworkspace/cli/releases/download/v${GWS_VERSION}/google-workspace-cli-x86_64-unknown-linux-gnu.tar.gz" \
    && echo "${GWS_SHA256}  gws.tgz" | sha256sum -c - \
    && tar -xzf gws.tgz \
    && install -m 0755 gws /usr/local/bin/gws \
    && rm -rf /tmp/gws \
    && gws --version

# Non-root user (UID 1001) — matches VPS deploy expectations
RUN useradd -m -u 1001 voc

WORKDIR /app

# Copy installed packages from builder stage
COPY --from=builder /root/.local /home/voc/.local

# Application source
COPY src/ ./src/
COPY rules/ ./rules/
COPY scripts/ ./scripts/
# F33 weekly/admin TrainingAcademy digest template. Both the systemd worker and the
# academy-api BackgroundTask resolve this at /app/data/TrainingAcademy-config/.
COPY data/TrainingAcademy-config/ ./data/TrainingAcademy-config/
# Canonical channel/source classification SQL — read at runtime by
# scripts/build_wbr_channel.py + build_wbr_raw_problems.py. Baked so the WBR
# systemd steps run image code with zero host bind-mounts (spec 059 T-1.3).
COPY docs/channel-source-classification.sql ./docs/channel-source-classification.sql
# Operational backfill + probe scripts. Copied INTO the image (not bind-mounted)
# so `docker compose up -d` doesn't lose them on every rebuild — was being
# `docker cp`'d manually post-deploy. The chown below makes /app/tools/ writable
# for the voc user, so backfill state files (BACKFILL_STATE_DIR default) work
# without needing /tmp override.  (Codified 2026-05-12 from session A7.)
COPY tools/ ./tools/

RUN chown -R voc:voc /app

# Quality Signal upload volume mountpoint (docker-compose voc-ct-quality-signal-data).
# Pre-created + chowned so a FRESH named volume inherits voc ownership on first
# mount — without this the volume is root-owned and auth-gate's startup seed
# crash-loops on PermissionError (bit prod 2026-07-14).
RUN mkdir -p /data/quality-signal && chown -R voc:voc /data/quality-signal

# F36 learner-photo named volume. Same first-mount ownership rule: academy-api
# runs as UID 1001 and must be able to atomically create/replace image files.
RUN mkdir -p /var/lib/TrainingAcademy/photos && chown -R voc:voc /var/lib/TrainingAcademy

# Spec 210 phone-book profile-photo named volume (people-photo-data). Same
# first-mount ownership rule: people-api runs as UID 1001 and mkstemp()s into
# this dir on every upload. Without the pre-create+chown, Docker makes the
# mountpoint root-owned and EVERY upload 500s with "photo store failed" — the
# unit tests miss it because they monkeypatch PEOPLE_PHOTO_DIR to a tmp_path.
RUN mkdir -p /var/lib/people/photos && chown -R voc:voc /var/lib/people

# Audit portraits use the same UID for the one-shot writer and API reader.
RUN mkdir -p /var/lib/specialist/photos && chown -R voc:voc /var/lib/specialist

USER voc

# Build-stamped commit — served by every service's /healthz (spec 059 T-1.4).
# Passed by docker-compose build args / ops/ship-backend.sh; "unknown" only in
# ad-hoc local builds.
ARG GIT_SHA=unknown

# Build ID (spec 075 C7) — format: <commit>-<branch>-<timestamp>.
# Injected at docker-compose expansion time by ops/ship-backend.sh.
# Serves /healthz .build_id for deployment verification (served == built).
ARG BUILD_ID=unknown

ENV PATH=/home/voc/.local/bin:$PATH \
    PYTHONPATH=/app \
    PYTHONUNBUFFERED=1 \
    GIT_SHA=${GIT_SHA} \
    BUILD_ID=${BUILD_ID}

EXPOSE 8001 8002 8003

# Default entrypoint — compose overrides this per-service.
# Workers on VPS are invoked directly: python -m src.workers.<name>
CMD ["python", "-c", "print('voc-ct image ready; specify command in compose or invoke worker directly')"]
