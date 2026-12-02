-- 012_workbench_audit.sql
-- Audit / edit-trail tables for the VoC workbench full-page investigation view.
--
-- Five tables, one schema (workbench):
--   transcript_edit        — agent corrections to LLM-extracted transcript
--   investigation_note     — free-text + slash-phrase investigation findings
--   classification_correction — overrides to LLM-tagged category/failure_point/is_fatal
--   pii_reveal_log         — mandatory audit trail for PII unmasking
--   extraction_history     — versioned LLM extraction runs (re-run / drift analysis)
--
-- Design: docs/plans/voc-workbench-end-to-end-flow.md §M10
--         docs/ui-kits/voc_workbench/addendum-fullpage-investigation.md §4
--
-- Grant pattern: voc_orchestrator = writer (workbench API service);
--               voc_llm_extract  = writer (re-run + history rows);
--               all other service roles = SELECT (cross-schema joins for digest).
-- Idempotent: CREATE TABLE IF NOT EXISTS throughout.

CREATE SCHEMA IF NOT EXISTS workbench;

-- ============================================================
-- 1. transcript_edit
--    Agent corrections to LLM-extracted transcript lines.
--    Every save in the editable-transcript panel writes a row
--    so the full before/after history is queryable.
-- ============================================================
CREATE TABLE IF NOT EXISTS workbench.transcript_edit (
    id              BIGSERIAL PRIMARY KEY,
    ticket_id       TEXT        NOT NULL,
    original_text   TEXT,                   -- NULL when op is pure-insert (new line appended)
    edited_text     TEXT        NOT NULL,
    editor_email    TEXT        NOT NULL,
    edit_reason     TEXT,                   -- optional one-liner; agent-supplied
    created_at      TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_te_ticket_id
    ON workbench.transcript_edit (ticket_id);

CREATE INDEX IF NOT EXISTS idx_te_editor_created
    ON workbench.transcript_edit (editor_email, created_at);

-- ============================================================
-- 2. investigation_note
--    Free-text investigation findings; auto-saved (debounced 800ms).
--    phrases_used records which /slash-phrase library tags were inserted.
--    updated_at tracks last edit (NULL on first save).
-- ============================================================
CREATE TABLE IF NOT EXISTS workbench.investigation_note (
    id              BIGSERIAL PRIMARY KEY,
    ticket_id       TEXT        NOT NULL,
    note_body       TEXT        NOT NULL,
    phrases_used    TEXT[],                 -- e.g. ARRAY['/lab-issue', '/specialist-grooming']
    editor_email    TEXT        NOT NULL,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at      TIMESTAMPTZ             -- NULL = never edited after creation
);

CREATE INDEX IF NOT EXISTS idx_in_ticket_id
    ON workbench.investigation_note (ticket_id);

CREATE INDEX IF NOT EXISTS idx_in_editor_created
    ON workbench.investigation_note (editor_email, created_at);

-- ============================================================
-- 3. classification_correction
--    Agent overrides to LLM-tagged category / failure_point / is_fatal.
--    Accumulates the training signal for extraction prompt fine-tuning.
-- ============================================================
CREATE TABLE IF NOT EXISTS workbench.classification_correction (
    id                      BIGSERIAL PRIMARY KEY,
    ticket_id               TEXT        NOT NULL,
    original_category       TEXT,
    original_failure_point  TEXT,
    original_is_fatal       BOOL,
    corrected_category      TEXT        NOT NULL,
    corrected_failure_point TEXT        NOT NULL,
    corrected_is_fatal      BOOL        NOT NULL,
    editor_email            TEXT        NOT NULL,
    correction_reason       TEXT,               -- agent-supplied rationale
    created_at              TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_cc_ticket_id
    ON workbench.classification_correction (ticket_id);

CREATE INDEX IF NOT EXISTS idx_cc_editor_created
    ON workbench.classification_correction (editor_email, created_at);

-- ============================================================
-- 4. pii_reveal_log
--    Mandatory audit row for every PII unmask action.
--    reveal_reason is NOT NULL — policy requires a logged justification.
--    One row per group reveal (e.g. group='tests') — not one per field,
--    per addendum §2 Section 4 (avoids click-fatigue whilst preserving audit).
-- ============================================================
CREATE TABLE IF NOT EXISTS workbench.pii_reveal_log (
    id              BIGSERIAL PRIMARY KEY,
    ticket_id       TEXT        NOT NULL,
    pii_field       TEXT        NOT NULL,   -- 'phone' | 'name' | 'email' | 'tests' | ...
    editor_email    TEXT        NOT NULL,
    reveal_reason   TEXT        NOT NULL,   -- NOT NULL: policy-required justification
    created_at      TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_prl_ticket_id
    ON workbench.pii_reveal_log (ticket_id);

CREATE INDEX IF NOT EXISTS idx_prl_editor_created
    ON workbench.pii_reveal_log (editor_email, created_at);

-- ============================================================
-- 5. extraction_history
--    Full record of every LLM extraction run for a ticket.
--    Preserves superseded runs when an agent triggers a re-run
--    ("Re-run LLM with my edits") and for drift analysis.
--    triggered_by: 'webhook' | 'agent_rerun' | 'cron_drift'
-- ============================================================
CREATE TABLE IF NOT EXISTS workbench.extraction_history (
    id                  BIGSERIAL PRIMARY KEY,
    ticket_id           TEXT        NOT NULL,
    model_id            TEXT        NOT NULL,   -- e.g. 'claude-haiku-4-5-20251001'
    prompt_version      TEXT        NOT NULL,   -- e.g. '1.3.0'
    extraction_inputs   JSONB,                  -- extractor.result IDs that fed this run
    extraction_output   JSONB,                  -- full LLM response payload
    confidence_overall  REAL,                   -- 0.0–1.0 aggregate confidence
    cost_usd            REAL,                   -- API cost for this run
    triggered_by        TEXT        NOT NULL
                            CHECK (triggered_by IN ('webhook', 'agent_rerun', 'cron_drift')),
    created_at          TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_eh_ticket_id
    ON workbench.extraction_history (ticket_id);

CREATE INDEX IF NOT EXISTS idx_eh_created_at
    ON workbench.extraction_history (created_at);

-- ============================================================
-- Grants
-- Writer: voc_orchestrator (workbench API) + voc_llm_extract (re-run rows)
-- Readers: all other service roles that need cross-schema joins
-- ============================================================

GRANT USAGE ON SCHEMA workbench TO
    voc_orchestrator,
    voc_llm_extract,
    voc_freshdesk_webhook,
    voc_stt_worker,
    voc_email_dispatch,
    voc_sheet_sync,
    voc_pattern_detect,
    voc_specialist_sync,
    voc_cdr_import;

-- Writers
GRANT SELECT, INSERT, UPDATE ON
    workbench.transcript_edit,
    workbench.investigation_note,
    workbench.classification_correction,
    workbench.pii_reveal_log,
    workbench.extraction_history
  TO voc_orchestrator;

GRANT SELECT, INSERT, UPDATE ON
    workbench.extraction_history
  TO voc_llm_extract;

GRANT SELECT ON
    workbench.transcript_edit,
    workbench.investigation_note,
    workbench.classification_correction,
    workbench.pii_reveal_log
  TO voc_llm_extract;

-- Sequence usage for writers
GRANT USAGE ON SEQUENCE workbench.transcript_edit_id_seq           TO voc_orchestrator;
GRANT USAGE ON SEQUENCE workbench.investigation_note_id_seq        TO voc_orchestrator;
GRANT USAGE ON SEQUENCE workbench.classification_correction_id_seq TO voc_orchestrator;
GRANT USAGE ON SEQUENCE workbench.pii_reveal_log_id_seq            TO voc_orchestrator;
GRANT USAGE ON SEQUENCE workbench.extraction_history_id_seq        TO voc_orchestrator;
GRANT USAGE ON SEQUENCE workbench.extraction_history_id_seq        TO voc_llm_extract;

-- Readers
GRANT SELECT ON
    workbench.transcript_edit,
    workbench.investigation_note,
    workbench.classification_correction,
    workbench.pii_reveal_log,
    workbench.extraction_history
  TO
    voc_freshdesk_webhook,
    voc_stt_worker,
    voc_email_dispatch,
    voc_sheet_sync,
    voc_pattern_detect,
    voc_specialist_sync,
    voc_cdr_import;

-- ============================================================
-- Migration ledger
-- ============================================================
INSERT INTO migrations.applied(name) VALUES ('012_workbench_audit') ON CONFLICT DO NOTHING;
