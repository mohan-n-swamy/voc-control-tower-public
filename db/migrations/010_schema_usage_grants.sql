-- 010_schema_usage_grants.sql
-- GRANT USAGE ON SCHEMA — fills gap left by 008.
-- 008 granted table-level access but never granted schema USAGE; without USAGE on
-- the parent schema, the role cannot resolve any table inside it.
-- Discovered 2026-05-08 first VPS deploy: voc_specialist_sync hit
-- "permission denied for schema sync" reading sync.state during backfill.
--
-- Idempotent — GRANT USAGE is safe to re-run.

-- All service roles need USAGE on the schemas they READ from migrations.applied
GRANT USAGE ON SCHEMA migrations TO
    voc_specialist_sync,
    voc_cdr_import,
    voc_stt_worker,
    voc_llm_extract,
    voc_pattern_detect,
    voc_sheet_sync,
    voc_orchestrator,
    voc_freshdesk_webhook,
    voc_email_dispatch;

-- All sync-writing roles need USAGE on sync (matches 008 sync.state grants)
GRANT USAGE ON SCHEMA sync TO
    voc_specialist_sync,
    voc_cdr_import,
    voc_stt_worker,
    voc_llm_extract,
    voc_sheet_sync;

-- specialist schema: voc_specialist_sync (sole writer) + voc_llm_extract + voc_pattern_detect
-- (event multi-writers per 008) + read-only roles
GRANT USAGE ON SCHEMA specialist TO
    voc_specialist_sync,
    voc_llm_extract,
    voc_pattern_detect,
    voc_orchestrator,
    voc_email_dispatch,
    voc_sheet_sync;

-- nps schema: orchestrator (sole writer) + cdr_import (recordings) + stt_worker (transcripts)
-- + llm_extract (extractions) + reads from email_dispatch + sheet_sync
GRANT USAGE ON SCHEMA nps TO
    voc_orchestrator,
    voc_freshdesk_webhook,
    voc_cdr_import,
    voc_stt_worker,
    voc_llm_extract,
    voc_sheet_sync,
    voc_email_dispatch;

-- voc schema: voc_sheet_sync (sole writer for complaint + sheet_sync_run) + reads
GRANT USAGE ON SCHEMA voc TO
    voc_sheet_sync,
    voc_orchestrator,
    voc_email_dispatch,
    voc_pattern_detect;

-- cdr schema: voc_cdr_import (sole writer) + reads
GRANT USAGE ON SCHEMA cdr TO
    voc_cdr_import,
    voc_orchestrator,
    voc_stt_worker;

-- email schema: voc_email_dispatch (sole writer) + reads from orchestrator
GRANT USAGE ON SCHEMA email TO
    voc_email_dispatch,
    voc_orchestrator;

-- pattern schema: voc_pattern_detect (sole writer) + reads from orchestrator + email_dispatch
GRANT USAGE ON SCHEMA pattern TO
    voc_pattern_detect,
    voc_orchestrator,
    voc_email_dispatch;

-- orchestrator schema: voc_orchestrator owns
GRANT USAGE ON SCHEMA orchestrator TO voc_orchestrator;

-- quality schema: orchestrator + pattern_detect (action_verification rows)
GRANT USAGE ON SCHEMA quality TO
    voc_orchestrator,
    voc_pattern_detect;

-- webhook schema: voc_freshdesk_webhook (sole writer) + reads from orchestrator
GRANT USAGE ON SCHEMA webhook TO
    voc_freshdesk_webhook,
    voc_orchestrator;

INSERT INTO migrations.applied(name) VALUES ('010_schema_usage_grants') ON CONFLICT DO NOTHING;
