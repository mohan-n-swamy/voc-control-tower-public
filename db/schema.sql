-- db/schema.sql
-- MIGRATIONS ARE THE SOURCE OF TRUTH. See db/migrations/.
-- This file is kept as a human-readable schema overview ONLY.
-- Do not run this file against the database — it will conflict with migrations.
-- Last generated: 2026-05-07

/*
================================================================================
ER DIAGRAM (abbreviated — all schemas)
================================================================================

specialist schema
─────────────
specialist.master (PK: specialist_id)
  │  name_canonical, emp_id, mobile_number, hub_id, hub_name, city_code
  │  is_pte, employment_type, is_rostered, status, doj, leaver_date
  │  hmo_emp_id, shift_name, shift_start_time, shift_end_time
  ├─< specialist.master_history (FK: specialist_id) — SCD2 audit for hub_id/status/doj/leaver_date
  ├─< specialist.event (FK: specialist_id) — append-only event log
  ├─< specialist.scorecard (FK: specialist_id, PK: request_id+specialist_id) — Snowflake mirror
  ├─< specialist.name_resolver_unresolved (PK: raw_name+source) — resolver miss queue
  └─  specialist.scorecard_schema_log — DESCRIBE TABLE audit

nps schema
──────────
nps.callback_queue (PK: queue_id) — 18-state machine
  │  feedback_uuid UNIQUE, request_id, specialist_id, customer_phone, nps, status
  ├─< nps.queue_state_log (FK: queue_id ON DELETE CASCADE) — transition audit
  ├─< nps.recording (FK: queue_id ON DELETE CASCADE) — audio file
  │     └─< nps.transcript (FK: recording_id, queue_id ON DELETE CASCADE) — STT output
  │           └─1 nps.extraction (FK: transcript_id UNIQUE, queue_id ON DELETE CASCADE) — LLM output
  │                 └─1 nps.extraction_review_queue (FK: extraction_id UNIQUE ON DELETE CASCADE)

voc schema
──────────
voc.complaint (PK: complaint_id)
  │  specialist_id, request_id, ticket_id, source_extraction_id (FK → nps.extraction)
  │  sheet_appended_at, sheet_appended_row, sheet_reconciled_at
  └─< voc.sheet_sync_run (no FK; extraction_id is advisory)

webhook schema
──────────────
webhook.event (PK: event_id)
  source, event_type, external_id, payload, processing_status

orchestrator schema
───────────────────
orchestrator.pipeline_run (PK: run_id)
  pipeline, started_by, status, advisory_key
  └─< orchestrator.pipeline_step (FK: run_id ON DELETE CASCADE)

cdr schema
──────────
cdr.import_file (PK: file_id)
  file_sha256 UNIQUE, status
  └─< cdr.import_row (FK: file_id ON DELETE CASCADE)
        queue_id → nps.callback_queue, recording_id (advisory)

email schema
────────────
email.log (PK: log_id)
  dedupe_key UNIQUE, to_addrs[], sent, dry_run, stage_at_send
email.allowlist (PK: addr)
  [SEEDED] operator@ops.example.org, staff1@ops.example.org

pattern schema
──────────────
pattern.detection_run (PK: run_id) — per rule_id scan
pattern.alert (PK: alert_id)
  UNIQUE(rule_id, target_type, target_id, fired_at::date)

sync schema
───────────
sync.state (PK: source) — per-source watermark

quality schema   [Stage-3 placeholder — tables defined in Stage 3 migrations]
migrations schema
  migrations.applied (PK: name) — forward-only ledger

================================================================================
EXTENSION REQUIREMENTS
================================================================================
  pg_trgm  — fuzzy name matching (idx_master_name_trgm)
  vector   — transcript embeddings Phase 4+ (installed in migration 001)

================================================================================
ROLE MAP (sole-writer enforcement per LLD §cross-cutting)
================================================================================
  voc_ct_admin          superuser-equivalent; runs migrations
  voc_specialist_sync       WRITE specialist.* (except event: also writable by llm_extract/pattern_detect)
  voc_orchestrator      WRITE orchestrator.*, nps.callback_queue, nps.queue_state_log
  voc_freshdesk_webhook WRITE webhook.event, INSERT voc.complaint
  voc_cdr_import        WRITE cdr.*, nps.recording
  voc_stt_worker        WRITE nps.transcript
  voc_llm_extract       WRITE nps.extraction, nps.extraction_review_queue, INSERT specialist.event
  voc_email_dispatch    WRITE email.log; READ email.allowlist
  voc_pattern_detect    WRITE pattern.*; INSERT specialist.event
  voc_sheet_sync        WRITE voc.complaint, voc.sheet_sync_run

================================================================================
MIGRATION SEQUENCE
================================================================================
  001_extensions_and_ledger   pg_trgm, pgvector, migrations.applied
  002_specialist_schema           specialist schema + 6 tables
  003_voc_schema              voc schema + 2 tables
  004_nps_schema              nps schema + 6 tables + voc.complaint FK
  005_workflow_schemas        webhook + orchestrator + cdr + pattern + quality schemas
  006_email_schema            email schema + 2 tables + seed rows
  007_sync_state              sync schema + state table
  008_roles_and_grants        9 service roles + sole-writer grants
================================================================================
*/
