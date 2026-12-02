-- 008_roles_and_grants.sql
-- 9 per-service Postgres roles + sole-writer grant enforcement.
-- Passwords are placeholders — Agent-E writes the actual values into .env.example.
-- Run as superuser (postgres or voc_ct_admin with CREATEROLE + GRANT OPTION).
--
-- G-guard (cross-cutting #3): nightly script queries pg_stat_user_tables
-- for INSERT/UPDATE counts grouped by role; any service-role writing to a table
-- outside its grant list triggers a critical alert.

-- ============================================================
-- 9 service roles
-- ============================================================
DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'voc_specialist_sync') THEN
        CREATE ROLE voc_specialist_sync WITH LOGIN PASSWORD '${VOC_PG_SPECIALIST_SYNC_PASSWORD}';
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'voc_orchestrator') THEN
        CREATE ROLE voc_orchestrator WITH LOGIN PASSWORD '${VOC_PG_ORCHESTRATOR_PASSWORD}';
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'voc_email_dispatch') THEN
        CREATE ROLE voc_email_dispatch WITH LOGIN PASSWORD '${VOC_PG_EMAIL_DISPATCH_PASSWORD}';
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'voc_freshdesk_webhook') THEN
        CREATE ROLE voc_freshdesk_webhook WITH LOGIN PASSWORD '${VOC_PG_FRESHDESK_WEBHOOK_PASSWORD}';
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'voc_cdr_import') THEN
        CREATE ROLE voc_cdr_import WITH LOGIN PASSWORD '${VOC_PG_CDR_IMPORT_PASSWORD}';
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'voc_stt_worker') THEN
        CREATE ROLE voc_stt_worker WITH LOGIN PASSWORD '${VOC_PG_STT_WORKER_PASSWORD}';
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'voc_llm_extract') THEN
        CREATE ROLE voc_llm_extract WITH LOGIN PASSWORD '${VOC_PG_LLM_EXTRACT_PASSWORD}';
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'voc_pattern_detect') THEN
        CREATE ROLE voc_pattern_detect WITH LOGIN PASSWORD '${VOC_PG_PATTERN_DETECT_PASSWORD}';
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'voc_sheet_sync') THEN
        CREATE ROLE voc_sheet_sync WITH LOGIN PASSWORD '${VOC_PG_SHEET_SYNC_PASSWORD}';
    END IF;
END
$$;

-- ============================================================
-- specialist schema grants
-- Sole writer: voc_specialist_sync
-- voc_llm_extract + voc_pattern_detect may INSERT into specialist.event (multi-writer allowed)
-- All other service roles get SELECT only on specialist
-- ============================================================
GRANT SELECT, INSERT, UPDATE ON ALL TABLES IN SCHEMA specialist TO voc_specialist_sync;
GRANT USAGE ON ALL SEQUENCES IN SCHEMA specialist TO voc_specialist_sync;

-- llm-extract and pattern-detect may write events
GRANT SELECT, INSERT ON specialist.event TO voc_llm_extract;
GRANT SELECT, INSERT ON specialist.event TO voc_pattern_detect;
GRANT USAGE ON SEQUENCE specialist.event_event_id_seq TO voc_llm_extract;
GRANT USAGE ON SEQUENCE specialist.event_event_id_seq TO voc_pattern_detect;

-- All other roles: read-only on specialist
GRANT SELECT ON ALL TABLES IN SCHEMA specialist TO
    voc_orchestrator,
    voc_freshdesk_webhook,
    voc_cdr_import,
    voc_stt_worker,
    voc_llm_extract,
    voc_email_dispatch,
    voc_sheet_sync,
    voc_pattern_detect;

-- ============================================================
-- orchestrator schema grants
-- Sole writer: voc_orchestrator
-- Also manages nps.callback_queue and nps.queue_state_log transitions
-- ============================================================
GRANT SELECT, INSERT, UPDATE ON ALL TABLES IN SCHEMA orchestrator TO voc_orchestrator;
GRANT USAGE ON ALL SEQUENCES IN SCHEMA orchestrator TO voc_orchestrator;

GRANT SELECT, INSERT, UPDATE ON nps.callback_queue TO voc_orchestrator;
GRANT SELECT, INSERT, UPDATE ON nps.queue_state_log TO voc_orchestrator;
GRANT USAGE ON SEQUENCE nps.callback_queue_queue_id_seq TO voc_orchestrator;
GRANT USAGE ON SEQUENCE nps.queue_state_log_id_seq TO voc_orchestrator;

-- ============================================================
-- nps.recording + cdr schema grants
-- Sole writer: voc_cdr_import
-- ============================================================
GRANT SELECT, INSERT, UPDATE ON nps.recording TO voc_cdr_import;
GRANT USAGE ON SEQUENCE nps.recording_recording_id_seq TO voc_cdr_import;
GRANT SELECT, INSERT, UPDATE ON ALL TABLES IN SCHEMA cdr TO voc_cdr_import;
GRANT USAGE ON ALL SEQUENCES IN SCHEMA cdr TO voc_cdr_import;

-- ============================================================
-- nps.transcript grants
-- Sole writer: voc_stt_worker
-- ============================================================
GRANT SELECT, INSERT, UPDATE ON nps.transcript TO voc_stt_worker;
GRANT USAGE ON SEQUENCE nps.transcript_transcript_id_seq TO voc_stt_worker;

-- ============================================================
-- nps.extraction + extraction_review_queue grants
-- Sole writer: voc_llm_extract
-- ============================================================
GRANT SELECT, INSERT, UPDATE ON nps.extraction TO voc_llm_extract;
GRANT SELECT, INSERT, UPDATE ON nps.extraction_review_queue TO voc_llm_extract;
GRANT USAGE ON SEQUENCE nps.extraction_extraction_id_seq TO voc_llm_extract;
GRANT USAGE ON SEQUENCE nps.extraction_review_queue_review_id_seq TO voc_llm_extract;

-- ============================================================
-- email schema grants
-- Sole writer: voc_email_dispatch
-- allowlist is read-only (allowlist managed by voc_ct_admin / migrations)
-- ============================================================
GRANT SELECT, INSERT, UPDATE ON email.log TO voc_email_dispatch;
GRANT USAGE ON SEQUENCE email.log_log_id_seq TO voc_email_dispatch;
GRANT SELECT ON email.allowlist TO voc_email_dispatch;

-- ============================================================
-- pattern schema grants
-- Sole writer: voc_pattern_detect
-- ============================================================
GRANT SELECT, INSERT, UPDATE ON ALL TABLES IN SCHEMA pattern TO voc_pattern_detect;
GRANT USAGE ON ALL SEQUENCES IN SCHEMA pattern TO voc_pattern_detect;

-- ============================================================
-- voc schema grants
-- Sole writer: voc_sheet_sync (for voc.complaint sheet columns + sheet_sync_run)
-- voc_freshdesk_webhook may INSERT into voc.complaint on receipt
-- ============================================================
GRANT SELECT, INSERT, UPDATE ON voc.complaint TO voc_sheet_sync;
GRANT SELECT, INSERT, UPDATE ON voc.sheet_sync_run TO voc_sheet_sync;
GRANT USAGE ON SEQUENCE voc.complaint_complaint_id_seq TO voc_sheet_sync;
GRANT USAGE ON SEQUENCE voc.sheet_sync_run_run_id_seq TO voc_sheet_sync;

GRANT SELECT, INSERT ON voc.complaint TO voc_freshdesk_webhook;
GRANT USAGE ON SEQUENCE voc.complaint_complaint_id_seq TO voc_freshdesk_webhook;

-- webhook schema grants
-- Sole writer: voc_freshdesk_webhook
GRANT SELECT, INSERT ON webhook.event TO voc_freshdesk_webhook;
GRANT USAGE ON SEQUENCE webhook.event_event_id_seq TO voc_freshdesk_webhook;

-- ============================================================
-- sync.state — multi-writer (all sync workers update their own source row)
-- ============================================================
GRANT SELECT, INSERT, UPDATE ON sync.state TO
    voc_specialist_sync,
    voc_cdr_import,
    voc_stt_worker,
    voc_llm_extract,
    voc_sheet_sync;

-- ============================================================
-- migrations.applied — read-only for all service roles
-- (only voc_ct_admin writes migration rows)
-- ============================================================
GRANT SELECT ON migrations.applied TO
    voc_specialist_sync,
    voc_orchestrator,
    voc_email_dispatch,
    voc_freshdesk_webhook,
    voc_cdr_import,
    voc_stt_worker,
    voc_llm_extract,
    voc_pattern_detect,
    voc_sheet_sync;

INSERT INTO migrations.applied(name) VALUES ('008_roles_and_grants') ON CONFLICT DO NOTHING;
