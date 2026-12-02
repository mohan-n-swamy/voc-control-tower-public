# db/ — Database Layer

Postgres 16 + pgvector + pg_trgm. Forward-only migrations. Sole-writer role enforcement.

## Quick start

```bash
# 1. Bootstrap database (superuser once)
psql -U postgres -f db/init/01_create_db_and_user.sql

# 2. Fill in real passwords in .env (Agent-E owns .env.example)
export VOC_PG_ADMIN_PASSWORD=...

# 3. Run all migrations in order
for f in db/migrations/*.sql; do
    psql -U voc_ct_admin -d voc_control_tower -f "$f"
done
```

## Migration discipline

- **Forward-only.** No `down.sql`. Rollback = new migration that reverses.
- **Ledger:** every migration ends with `INSERT INTO migrations.applied(name) VALUES ('NNN_slug') ON CONFLICT DO NOTHING;`
- **Numbered:** `NNN_<slug>.sql` — gap-free, sequential. Next = `009_`.
- **Idempotent:** all `CREATE TABLE / SCHEMA / INDEX` use `IF NOT EXISTS`.

## File map

| File | Purpose |
|---|---|
| `init/01_create_db_and_user.sql` | Superuser bootstrap: CREATE DATABASE + voc_ct_admin |
| `migrations/001_extensions_and_ledger.sql` | pg_trgm, pgvector, migrations.applied |
| `migrations/002_specialist_schema.sql` | specialist schema: master, master_history, event, scorecard, scorecard_schema_log, name_resolver_unresolved |
| `migrations/003_voc_schema.sql` | voc schema: complaint, sheet_sync_run |
| `migrations/004_nps_schema.sql` | nps schema: callback_queue, queue_state_log, recording, transcript, extraction, extraction_review_queue |
| `migrations/005_workflow_schemas.sql` | webhook, orchestrator, cdr, pattern, quality schemas |
| `migrations/006_email_schema.sql` | email schema: log, allowlist + Stage-1 seed rows |
| `migrations/007_sync_state.sql` | sync schema: state table |
| `migrations/008_roles_and_grants.sql` | 9 service roles + sole-writer GRANT enforcement |
| `schema.sql` | Human-readable ER overview. NOT for execution. |
| `schema.sql.LEGACY-2026-05-04` | Preserved pre-migration monolith. Reference only. |

## Verify applied migrations

```sql
SELECT name, applied_at FROM migrations.applied ORDER BY applied_at;
```

Expected after full run: 8 rows (001 through 008).

## Role-grant verification query

```sql
-- Verify sole-writer grants: which roles can write which tables?
SELECT
    grantee,
    table_schema,
    table_name,
    string_agg(privilege_type, ', ' ORDER BY privilege_type) AS privileges
FROM information_schema.role_table_grants
WHERE grantee LIKE 'voc_%'
  AND privilege_type IN ('INSERT', 'UPDATE', 'DELETE')
GROUP BY grantee, table_schema, table_name
ORDER BY grantee, table_schema, table_name;
```

Compare output against LLD `§cross-cutting → Postgres role per service`.

## G-guard: sole-writer drift detector

Nightly script (Phase 0.5) queries `pg_stat_user_tables` for INSERT/UPDATE counts
grouped by role; any service-role that wrote to a table outside its declared grant
list triggers a critical alert. Query template:

```sql
SELECT schemaname, relname, n_tup_ins, n_tup_upd, n_tup_del
FROM pg_stat_user_tables
ORDER BY schemaname, relname;
-- Cross-join with pg_stat_activity filtered by application_name = service-role
-- to attribute writes. Implemented in scripts/audit_role_writes.py.
```

## callback_queue status values (18-state machine)

`pending` → `queued` → `dialed` → `completed_call` → `recording_received` →
`transcribed` → `extracted` → `case_intake_done` → `email_dispatched` → **`done`**

Side branches: `no_answer` → `requeue` (max 3) → `done_no_callback` (terminal)
Failure exit: `failed` (terminal from any non-terminal state)
Early exits: `skipped_dup` (terminal, from pending), `wrong_person` (terminal, from dialed),
`capture_issue` (from extracted, back to extracted after manual review or → done)

CHECK constraint on `nps.callback_queue.status` enforces all 18 values.
