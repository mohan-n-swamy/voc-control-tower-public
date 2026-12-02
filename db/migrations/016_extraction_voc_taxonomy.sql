-- 016_extraction_voc_taxonomy.sql
--
-- Phase 4 follow-on (2026-05-09):
-- Per Mohan 2026-05-09 (T2 dual-axis taxonomy decision): all 3 LLM consumers
-- (NPS-callback STT, NPS-comment extractor, chat-transcript extractor) emit
-- BOTH the existing CAPA axis (violation_domain) AND the customer-language axis
-- (voc_category / voc_subcategory).
--
-- Customer-language axis is sourced from src/shared/voc_taxonomy.py — single
-- source of truth, derived from voc-dashboard live data 2025-11-01+.
--
-- Why columns (not just JSONB.payload): pattern_detect aggregates over
-- voc_category for trend detection ("3 confidentiality complaints in 7 days
-- for hub X"); B-tree index lets that aggregation stay sub-second on
-- 100K+ extraction rows.
--
-- Idempotent: IF NOT EXISTS guards on column add + index creation.

ALTER TABLE nps.extraction
    ADD COLUMN IF NOT EXISTS voc_category    TEXT,
    ADD COLUMN IF NOT EXISTS voc_subcategory TEXT;

CREATE INDEX IF NOT EXISTS idx_extraction_voc_cat
    ON nps.extraction(voc_category, voc_subcategory);

-- nps_comment_extract worker connects as voc_orchestrator (per the worker's
-- DATABASE_URL fallback) and writes to specialist.event with event_type=
-- 'nps_comment_extract'. Migration 008 granted INSERT on specialist.event only
-- to voc_llm_extract + voc_pattern_detect. Add voc_orchestrator now so the
-- new worker can write events.
GRANT USAGE ON SCHEMA specialist TO voc_orchestrator;
GRANT SELECT, INSERT ON specialist.event TO voc_orchestrator;
GRANT USAGE, SELECT ON SEQUENCE specialist.event_event_id_seq TO voc_orchestrator;

INSERT INTO migrations.applied(name)
    VALUES ('016_extraction_voc_taxonomy')
    ON CONFLICT DO NOTHING;
