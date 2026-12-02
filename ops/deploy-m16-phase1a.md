# M16 Phase 1a deploy steps

After this branch lands on VPS (`git pull` in `/opt/voc-control-tower`):

1. **Verify migrations 076 + 077 are applied** (already done 2026-05-14 22:30 IST):
   ```bash
   docker exec voc-ct-db psql -U voc_ct_admin -d voc_control_tower \
       -c "\dt voc_complaints.*"
   # Expect: case, case_action, sheet_write_queue, stakeholder, sync_state
   ```

2. **Build + start the new voc-complaints-api container**:
   ```bash
   docker compose up -d voc-complaints-api
   docker compose ps voc-complaints-api
   ```

3. **Run one-shot backfill** (12,661 legacy_sheet rows):
   ```bash
   docker exec voc-ct-voc-orchestrator \
       python -m src.workers.voc_complaints_aggregator backfill-legacy
   ```

4. **Install systemd timer + service files**:
   ```bash
   sudo install -m 0644 ops/systemd/voc-ct-voc-complaints-*.service /etc/systemd/system/
   sudo install -m 0644 ops/systemd/voc-ct-voc-complaints-*.timer   /etc/systemd/system/
   sudo systemctl daemon-reload
   sudo systemctl enable --now voc-ct-voc-complaints-refresh.timer
   sudo systemctl list-timers voc-ct-voc-complaints-refresh.timer
   ```

5. **Verify the 6 M16 G-guards**:
   ```bash
   bash ops/data-quality-check.sh 2>&1 | grep -E 'M16|voc_complaints'
   # Expect 6 PASS rows (case writers, case_action INSERT writers,
   # case_action append-only, UPDATE col count, sync_state seed, refresh
   # freshness, dedupe integrity).
   ```

6. **Smoke-test the read API**:
   ```bash
   curl -s http://localhost:8019/healthz
   curl -s "http://localhost:8019/v1/voc/cases?limit=5" \
       -H "X-Internal-Key: $VOC_CT_INTERNAL_API_KEY"
   ```

## Rollback

```bash
sudo systemctl disable --now voc-ct-voc-complaints-refresh.timer
docker compose stop voc-complaints-api
# Schema rollback (DESTRUCTIVE — drops case + case_action data):
docker exec voc-ct-db psql -U voc_ct_admin -d voc_control_tower \
    -f /db/migrations/077_voc_complaints_owner_fixup.down.sql
docker exec voc-ct-db psql -U voc_ct_admin -d voc_control_tower \
    -f /db/migrations/076_voc_complaints_init.down.sql
```
