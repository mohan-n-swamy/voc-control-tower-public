# ops/ — Infrastructure runbook

Deployment, migration, and cron-worker operations for `voc-control-tower`.

---

## 1. Prerequisites

| Tool | Version | Install |
|---|---|---|
| Docker Desktop (or Engine) | 24+ | https://docs.docker.com/get-docker/ |
| Python | 3.11 | `brew install python@3.11` |
| psql client | 16 | `brew install libpq && brew link --force libpq` |
| envsubst | (GNU gettext) | `brew install gettext && brew link gettext --force` |

---

## 2. Secrets setup

```bash
cp .env.example .env
# Fill every placeholder — especially all VOC_PG_*_PASSWORD vars.
# Generate strong passwords: openssl rand -hex 32
# Generate internal API key: openssl rand -hex 32
```

`.env` is gitignored. Never commit it.

---

## 3. Database — spin up + migrate

```bash
# Start DB container
docker compose up -d voc-ct-db

# Wait for healthy (usually <10s)
docker compose ps voc-ct-db

# Apply all migrations (idempotent — safe to re-run)
source .env && bash ops/migrate.sh
```

`migrate.sh` does:
1. Resolves `DATABASE_URL` from env (or builds from `VOC_PG_ADMIN_PASSWORD` + defaults).
2. Waits for Postgres to be ready (30s timeout).
3. For each `db/migrations/*.sql` in lexicographic order:
   - Renders `${VAR}` placeholders via `envsubst` into a temp file.
   - Checks `migrations.applied` ledger — skips if already applied.
   - Applies via `psql -v ON_ERROR_STOP=1` — exits on first failure.
4. Cleans up rendered temp files on exit.

### Verify schema

```bash
psql "postgresql://voc_ct_admin:${VOC_PG_ADMIN_PASSWORD}@localhost:5434/voc_control_tower" -c '\dn'
```

Expected schemas: `cdr`, `specialist`, `email`, `migrations`, `nps`, `orchestrator`, `pattern`, `public`, `sync`, `voc`, `webhook`.

### Role-grant verification

Confirm each service role can connect with its password:

```bash
# freshdesk-webhook role
psql "postgresql://voc_freshdesk_webhook:${VOC_PG_FRESHDESK_WEBHOOK_PASSWORD}@localhost:5434/voc_control_tower" \
  -c "SELECT current_user, has_table_privilege('voc.complaint', 'INSERT') AS can_insert;"

# voc-orchestrator role
psql "postgresql://voc_orchestrator:${VOC_PG_ORCHESTRATOR_PASSWORD}@localhost:5434/voc_control_tower" \
  -c "SELECT current_user, has_table_privilege('orchestrator.pipeline_run', 'INSERT') AS can_insert;"

# email-dispatch role
psql "postgresql://voc_email_dispatch:${VOC_PG_EMAIL_DISPATCH_PASSWORD}@localhost:5434/voc_control_tower" \
  -c "SELECT current_user, has_table_privilege('email.log', 'INSERT') AS can_insert;"

# specialist-sync role
psql "postgresql://voc_specialist_sync:${VOC_PG_SPECIALIST_SYNC_PASSWORD}@localhost:5434/voc_control_tower" \
  -c "SELECT current_user, has_table_privilege('specialist.master', 'UPDATE') AS can_upsert;"
```

All 4 should print `can_insert|can_upsert = t`.

---

## 4. Hot services — start all

```bash
docker compose up -d
```

Verify health:

```bash
curl -fsS http://localhost:8001/healthz   # freshdesk-webhook
curl -fsS http://localhost:8002/healthz   # voc-orchestrator
curl -fsS http://localhost:8003/healthz   # email-dispatch
```

All three should return HTTP 200.

> **nginx-proxy note (2026-07-20):** recreating a container (`docker compose up -d`
> after a rebuild) changes its IP. The app.example.org server block in
> `ops/nginx/app.example.org.conf` uses `resolver 127.0.0.11` + variable-form
> `proxy_pass`, so nginx re-resolves upstreams per request and **no nginx reload
> is needed** after a recreation. If browser traffic still 502s while
> host-side curls pass, check the spliced `/opt/nginx-proxy/nginx.conf` actually
> carries the resolver block (re-run `ops/nginx/splice_voc_nginx.py` per its
> header), then `docker exec nginx-proxy nginx -t && docker exec nginx-proxy nginx -s reload`.

---

## 5. launchd cron workers (Mac mini / macOS)

Six workers run as launchd agents. Install all from the project root:

```bash
PLIST_DIR="$(pwd)/ops/launchd"
LAUNCH_AGENTS="$HOME/Library/LaunchAgents"
LOG_DIR="/var/log/voc-ct"

# Create log dir (needs sudo on macOS)
sudo mkdir -p "$LOG_DIR"
sudo chown "$(whoami)" "$LOG_DIR"

# Install all 6 plists
for plist in "${PLIST_DIR}"/*.plist; do
    label=$(basename "$plist" .plist)
    cp "$plist" "${LAUNCH_AGENTS}/${label}.plist"
    launchctl load "${LAUNCH_AGENTS}/${label}.plist"
    echo "Loaded: $label"
done
```

### Verify loaded

```bash
launchctl list | grep voc-ct
```

All 6 labels should appear with exit code `0` (or `-` if not yet run).

### Manual trigger (one-off run)

```bash
# Example: trigger specialist-sync immediately
launchctl kickstart "gui/$(id -u)/in.NorthstarOps.voc-ct.specialist-sync"
```

### Unload

```bash
for plist in "${LAUNCH_AGENTS}"/in.NorthstarOps.voc-ct.*.plist; do
    launchctl unload "$plist"
done
```

### Tail logs

```bash
tail -f /var/log/voc-ct/specialist-sync.out
tail -f /var/log/voc-ct/cdr-import.err
```

---

## 6. Worker schedule reference

| Worker | Label | UTC | IST | Trigger mode |
|---|---|---|---|---|
| specialist-sync | `…specialist-sync` | 21:30 | 03:00 | calendar |
| cdr-import | `…cdr-import` | 22:30 | 04:00 | calendar |
| pattern-detect | `…pattern-detect` | 22:45 | 04:15 | calendar |
| voc-sheet-sync | `…voc-sheet-sync` | 17:30 | 23:00 | calendar |
| stt-worker | `…stt-worker` | — | — | queue-driven |
| llm-extract-worker | `…llm-extract-worker` | — | — | queue-driven |

Queue-driven workers use `StartOnDemand=true` + `ThrottleInterval=30s`. Trigger via:

```bash
launchctl kickstart "gui/$(id -u)/in.NorthstarOps.voc-ct.stt-worker"
launchctl kickstart "gui/$(id -u)/in.NorthstarOps.voc-ct.llm-extract-worker"
```

---

## 7. Systemd alternative (VPS — Linux)

The VPS runs Ubuntu. Translate each plist to a systemd unit pair (`.service` + `.timer`).

### Example: specialist-sync

```ini
# /etc/systemd/system/voc-ct-specialist-sync.service
[Unit]
Description=VoC Control Tower — specialist-sync
After=network.target

[Service]
Type=oneshot
User=voc
WorkingDirectory=/opt/voc-control-tower
EnvironmentFile=/opt/app-secrets/.env
Environment=PYTHONPATH=/opt/voc-control-tower
ExecStart=/usr/local/bin/python3.11 -m src.workers.specialist_sync --mode both
StandardOutput=journal
StandardError=journal
SyslogIdentifier=voc-ct-specialist-sync
```

```ini
# /etc/systemd/system/voc-ct-specialist-sync.timer
[Unit]
Description=VoC Control Tower — specialist-sync timer

[Timer]
OnCalendar=*-*-* 21:30:00 UTC
Persistent=true

[Install]
WantedBy=timers.target
```

Enable:

```bash
sudo systemctl daemon-reload
sudo systemctl enable --now voc-ct-specialist-sync.timer
sudo systemctl status voc-ct-specialist-sync.timer
```

Repeat pattern for all 4 calendar workers. For queue-driven workers (stt-worker, llm-extract-worker), use a systemd path unit watching a sentinel file dropped by the orchestrator instead of a timer.

### Cron fallback (simpler, less robust)

```cron
# /etc/cron.d/voc-ct
30 21 * * *  voc  cd /opt/voc-control-tower && set -a && source /opt/app-secrets/.env && set +a && python3.11 -m src.workers.specialist_sync --mode both >> /var/log/voc-ct/specialist-sync.out 2>> /var/log/voc-ct/specialist-sync.err
30 22 * * *  voc  cd /opt/voc-control-tower && set -a && source /opt/app-secrets/.env && set +a && python3.11 -m src.workers.cdr_import --input-dir /opt/voc-control-tower/data/cdr >> /var/log/voc-ct/cdr-import.out 2>> /var/log/voc-ct/cdr-import.err
45 22 * * *  voc  cd /opt/voc-control-tower && set -a && source /opt/app-secrets/.env && set +a && python3.11 -m src.workers.pattern_detect --lookback-days 7 >> /var/log/voc-ct/pattern-detect.out 2>> /var/log/voc-ct/pattern-detect.err
30 17 * * *  voc  cd /opt/voc-control-tower && set -a && source /opt/app-secrets/.env && set +a && python3.11 -m src.workers.voc_sheet_sync --mode incremental >> /var/log/voc-ct/voc-sheet-sync.out 2>> /var/log/voc-ct/voc-sheet-sync.err
```

---

## 8. File-watch alternative for cdr-import (Linux inotifywait)

Instead of polling at 22:30 UTC, trigger cdr-import the moment a CSV lands:

```bash
# Install: apt install inotify-tools
inotifywait -m -e close_write /opt/voc-control-tower/data/cdr/ \
  --format '%f' | while read -r fname; do
    [[ "$fname" == *.csv ]] || continue
    source /opt/app-secrets/.env
    python3.11 -m src.workers.cdr_import \
      --input-dir /opt/voc-control-tower/data/cdr >> /var/log/voc-ct/cdr-import.out 2>&1
done
```

Wrap in a systemd service with `Restart=always` for durable operation.

---

## 9. Stage-1 kill-switch

`email-dispatch` reads `STAGE` from env. `STAGE=1` restricts outbound email to `STAGE_1_ALLOWLIST` (operator@ops.example.org + staff1@ops.example.org). Never raise STAGE without explicit sign-off from the product lead.

Check current stage on a running container:

```bash
docker exec voc-ct-email-dispatch printenv STAGE
```

---

## 10. Secrets rotation runbook

1. Generate new password: `openssl rand -hex 32`
2. Update `.env` (or `/opt/app-secrets/.env` on VPS).
3. Alter the Postgres role password:
   ```sql
   ALTER ROLE voc_freshdesk_webhook WITH PASSWORD 'newpassword';
   ```
4. `docker compose restart freshdesk-webhook` (or `systemctl restart voc-ct-freshdesk-webhook` on VPS).
5. Verify health: `curl -fsS http://localhost:8001/healthz`.

For `VOC_CT_INTERNAL_API_KEY` rotation: use the rolling-key approach — set `VOC_CT_INTERNAL_API_KEY_NEXT` alongside the current key, restart all hot services (they accept both), then remove the old key.

---

## 11. Disaster recovery

```bash
# Backup DB (from host)
docker exec voc-ct-db pg_dump -U voc_ct_admin voc_control_tower | gzip > voc_ct_$(date +%Y%m%d).sql.gz

# Restore
gunzip < voc_ct_YYYYMMDD.sql.gz | psql "postgresql://voc_ct_admin:${VOC_PG_ADMIN_PASSWORD}@localhost:5434/voc_control_tower"
```

Data volume is `voc-ct-db-data` — back up with `docker run --volumes-from voc-ct-db ...` or use a scheduled `pg_dump` cron.

---

## 12. TrainingAcademy snapshot rebuild

Rebuilds the TrainingAcademy analytics snapshot (`python -m src.workers.academy_snapshot_refresh`).

**In-container invocation (VPS):** the voc-orchestrator container inherits the
HOST-side `PG_HOST=127.0.0.1` / `PG_PORT=5434` from `.env` (the published port
mapping). Inside the compose network that endpoint is unreachable — the DB is
`voc-ct-db:5432`. Override both on the exec line:

```bash
docker exec -e PG_HOST=voc-ct-db -e PG_PORT=5432 \
    voc-ct-voc-orchestrator \
    python -m src.workers.academy_snapshot_refresh
```

Host-shell runs (local dev) need no override — `127.0.0.1:5434` is correct
there. Same DSN trap as `ops/migrate.sh` (see ops/deploy.sh §4 comment).
