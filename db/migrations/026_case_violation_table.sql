-- 026_case_violation_table.sql
--
-- workbench.case_violation — one row per (case, CoC violation) match.
-- A single VOC case can map to MULTIPLE CoC violations; this table is the
-- audit trail. Penalty on capa_ticket is the SUM across all matched rows.
--
-- YAML canonical: rules/coc_rules.specialist.yaml is the authoritative catalog.
-- This table denormalises type_of_issue + penalty_rs + penalty_points from
-- the YAML at match time so downstream queries never need to re-read the YAML.
--
-- Sole writer: voc_orchestrator (issue-capa endpoint via case_violation_matcher).
-- Readers: voc_orchestrator (cumulative-aggregator queries, Section 14 UI data).
--
-- Per plan §11 C12 / memory project_stage4_penalty_from_coc.md §Required data plumbing.
--
-- Design decisions (2026-05-12):
--   - YAML-only (in-memory cache): violation catalog stays in
--     rules/coc_rules.specialist.yaml at runtime. No Postgres mirror required —
--     analytics queries JOIN this table's denormalised columns; no YAML read
--     needed at query time. lookup_violation() at startup populates an in-process
--     dict; this table holds the denormalised snapshot at match time.
--   - UNIQUE (queue_id, coc_violation_id): prevents duplicate matches per case.
--   - match_source distinguishes LLM-suggested from investigator-added rows.
--   - confidence is NULL for investigator-added rows (no LLM confidence score).
--
-- Cumulative thresholds (from coc_rules.specialist.yaml §cumulative_thresholds):
--   PIP issuance:   20 cumulative points
--   Termination:    30 points  OR  ₹3,000
--
-- V-gate (schema verify):
--   psql "$DATABASE_URL" -c "\d workbench.case_violation"
--   → shows expected columns + UNIQUE constraint + indexes
--
-- V-gate (idempotency):
--   Second INSERT for same (queue_id, coc_violation_id) → ON CONFLICT DO NOTHING
--   → row count unchanged, no error

-- ============================================================
-- workbench.case_violation
-- ============================================================
CREATE TABLE IF NOT EXISTS workbench.case_violation (
    id               BIGSERIAL PRIMARY KEY,
    queue_id         BIGINT NOT NULL
                            REFERENCES nps.callback_queue(queue_id) ON DELETE CASCADE,
    coc_violation_id TEXT NOT NULL,
    -- Kebab-case id from rules/coc_rules.specialist.yaml (e.g. 'grooming_trouser_missing')

    -- Denormalised from YAML at match time — avoids YAML read at query time
    type_of_issue    TEXT NOT NULL
                            CHECK (type_of_issue IN ('Integrity', 'Attitude', 'Fatal', 'Non-Fatal')),
    penalty_rs       INTEGER,      -- NULL for Integrity-tier (termination, no ₹ penalty)
    penalty_points   INTEGER,      -- NULL for Integrity-tier

    -- Match provenance
    confidence       NUMERIC(3,2), -- 0.00-1.00 for LLM-suggested; NULL for investigator-added
    evidence_quote   TEXT,         -- verbatim customer phrase that evidences this violation
    match_source     TEXT NOT NULL DEFAULT 'llm_auto'
                            CHECK (match_source IN ('llm_auto', 'investigator_added')),

    created_at       TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at       TIMESTAMPTZ NOT NULL DEFAULT NOW(),

    -- One violation id per case — prevents duplicate matches
    UNIQUE (queue_id, coc_violation_id)
);

-- Lookup index: "give me all violations for this case"
CREATE INDEX IF NOT EXISTS idx_case_violation_queue_id
    ON workbench.case_violation(queue_id);

-- Analytics index: "show me all cases where late-arrival was matched"
CREATE INDEX IF NOT EXISTS idx_case_violation_coc_id
    ON workbench.case_violation(coc_violation_id);

-- ============================================================
-- Grants — voc_orchestrator writes; voc_case_summary reads
-- ============================================================
GRANT SELECT, INSERT, UPDATE ON workbench.case_violation TO voc_orchestrator;
GRANT USAGE, SELECT ON SEQUENCE workbench.case_violation_id_seq TO voc_orchestrator;
GRANT SELECT ON workbench.case_violation TO voc_case_summary;

-- ============================================================
-- Migration ledger
-- ============================================================
INSERT INTO migrations.applied(name) VALUES ('026_case_violation_table') ON CONFLICT DO NOTHING;
