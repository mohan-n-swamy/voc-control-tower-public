-- 011_extractor_cache.sql
-- extractor schema + extractor.result cache table — pluggable extractor framework.
--
-- One table, one query path. Every module's output lands in the same row shape
-- so the four downstream consumers (LLM context, drawer accordion, CAPA pre-fill,
-- pgvector embed) read from one place, not four.
--
-- Design doc: docs/plans/extractor-modules-v0.md §6 "Storage — cache schema"
--
-- UNIQUE(ticket_id, module_name) — not (ticket_id, module_name, module_version).
-- Version bump → explicit backfill (tools/backfill_extractor.py), not silent row-
-- multiplication. Documented in §6 rationale.
--
-- embedding_input + embedding columns: Phase B (Stage 3) — left nullable in v0.
-- pgvector extension must already be present (migration 001 ensures this).

CREATE SCHEMA IF NOT EXISTS extractor;

CREATE TABLE IF NOT EXISTS extractor.result (
    result_id        BIGSERIAL PRIMARY KEY,
    ticket_id        TEXT NOT NULL,           -- voc_ticket_id (canonical) — joins to voc.complaint
    module_name      TEXT NOT NULL,           -- 'freshdesk_journey' / 'oms' / 'snowflake_nps' / 'specialist_360'
    module_version   TEXT NOT NULL,           -- '0.1.0' — bumped → forces re-fetch + backfill
    fetched_at       TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    duration_ms      INT,
    status           TEXT NOT NULL            -- 'ok' / 'partial' / 'timeout' / 'error'
                         CHECK (status IN ('ok', 'partial', 'timeout', 'error')),
    error_reason     TEXT,                    -- populated when status != 'ok'
    summary          TEXT,                    -- ≤500 chars; LLM-injectable + drawer-displayable
    structured       JSONB NOT NULL,          -- per-module shape (typed via per-module Pydantic subclass)
    surface_hints    JSONB,                   -- consumer routing hints: { drawer_accordion_label, capa_prefill_targets, ... }
    embedding_input  TEXT,                    -- Phase B (Stage 3): text fed into bge-m3; NULL in Phase A
    embedding        VECTOR(1024),            -- Phase B (Stage 3): bge-m3 1024-dim; NULL in Phase A

    UNIQUE (ticket_id, module_name)           -- idempotent re-fetch: UPDATE same row, never INSERT duplicate
);

-- Hot read path: all extractor rows for a ticket (drawer open, LLM context bundler)
CREATE INDEX IF NOT EXISTS idx_extractor_result_ticket_id
    ON extractor.result (ticket_id);

-- Retention / TTL queries + module-level freshness monitoring
CREATE INDEX IF NOT EXISTS idx_extractor_result_module_fetched
    ON extractor.result (module_name, fetched_at);

-- Alert query: non-ok rows per module — fast scan without hitting ok rows
CREATE INDEX IF NOT EXISTS idx_extractor_result_status_non_ok
    ON extractor.result (status)
    WHERE status != 'ok';

-- ============================================================
-- Grants — voc_llm_extract is primary writer (bundles context + writes results);
-- voc_freshdesk_webhook + voc_orchestrator dispatch extractors (INSERT/UPDATE).
-- All service roles that read extractor context get SELECT.
-- ============================================================

GRANT USAGE ON SCHEMA extractor TO
    voc_freshdesk_webhook,
    voc_orchestrator,
    voc_llm_extract,
    voc_stt_worker,
    voc_email_dispatch,
    voc_sheet_sync,
    voc_pattern_detect,
    voc_specialist_sync,
    voc_cdr_import;

-- Writers: webhook + orchestrator dispatch; llm_extract writes the final rows
GRANT SELECT, INSERT, UPDATE ON extractor.result TO
    voc_freshdesk_webhook,
    voc_orchestrator,
    voc_llm_extract;

-- Readers: all other service roles that consume extractor context
GRANT SELECT ON extractor.result TO
    voc_stt_worker,
    voc_email_dispatch,
    voc_sheet_sync,
    voc_pattern_detect,
    voc_specialist_sync,
    voc_cdr_import;

INSERT INTO migrations.applied(name) VALUES ('011_extractor_cache') ON CONFLICT DO NOTHING;
