# DOCTRINE Baseline — Inherited / Upstream Exceptions

Recorded on 2026-12-01 during clean-room open-source generalization (`oss-publish`).
All secrets/credentials were verified clean via `gitleaks detect --no-git` and `leak-gate.py`.
Remaining static `doctrine-check.sh` hits below come from inherited upstream test fixtures or legacy migration schemas:

```text
BLOCK  E1     text-typed state column (states are numeric codes + alias table):
         db/migrations/088_m20_stakeholder_routing.sql:107:    status                  TEXT NOT NULL DEFAULT 'pending' CHECK (status IN
         db/migrations/021_capa_ticket.sql:41:    status           TEXT NOT NULL DEFAULT 'issued'
         db/migrations/005_workflow_schemas.sql:41:    status          TEXT NOT NULL DEFAULT 'running',    -- running / ok / partial / error / locked_out
         db/migrations/005_workflow_schemas.sql:57:    status          TEXT NOT NULL,                      -- ok / error / skipped
         db/migrations/005_workflow_schemas.sql:82:    status          TEXT NOT NULL DEFAULT 'running',    -- running / ok / partial / error
         db/migrations/005_workflow_schemas.sql:101:    status          TEXT NOT NULL,                      -- 'imported' / 'skipped_dup' / 'failed'
         db/migrations/005_workflow_schemas.sql:119:    status              TEXT NOT NULL DEFAULT 'running', -- running / ok / error
         db/migrations/042_coc_catalog_init.sql:178:  status                   TEXT NOT NULL DEFAULT 'pending'
         db/migrations/042_coc_catalog_init.sql:214:  status                   TEXT NOT NULL CHECK (status IN ('queued','delivered','failed','retrying','dead')),
         db/migrations/046_request_journey_init.sql:113:    status                  TEXT NOT NULL CHECK (status IN ('active','assigned','in_progress','completed','cancelled','rejected')),
         db/migrations/173_voc_complaints_fetch_call_job.sql:62:    status         TEXT NOT NULL DEFAULT 'running' CHECK (status IN ('running','done','failed')),
         db/migrations/007_sync_state.sql:16:    status          TEXT,                               -- 'ok' / 'partial' / 'error' / 'running'
         db/migrations/050_specialist_360_identity_init.sql:46:    status             TEXT NOT NULL CHECK (status IN ('active','inactive','unknown')),
         db/migrations/148_academy_schema_and_config_seed.sql:112:    status      TEXT NOT NULL,                          -- 'sent' | 'opened' | 'clicked' | 'responded'
         db/migrations/033_orders_ingest_run.sql:23:    status          TEXT NOT NULL DEFAULT 'running',
         db/migrations/188_people_init.sql:31:    status                TEXT NOT NULL DEFAULT 'active'
         db/migrations/030_penalty_schema.sql:79:    category          TEXT NOT NULL,
         db/migrations/030_penalty_schema.sql:144:    status          TEXT NOT NULL DEFAULT 'runni
```
