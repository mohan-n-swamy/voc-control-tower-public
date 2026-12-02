-- 028_section13_investigation_note_customer_promise.sql
--
-- Section 13 (C10) schema:
--
--   1. workbench.investigation_note — add new columns to support the C9/C10 queue_id-
--      keyed write path used by recording.py (STT chain paraphrase write) and the
--      investigator auto-save endpoint (POST /v1/case/{queue_id}/investigation-note).
--
--      The original schema (mig 012) used ticket_id TEXT.  The new write path (C9 recording.py,
--      C10 investigation-note endpoint) uses queue_id BIGINT + transcript_id BIGINT + note_text
--      + note_source.  We ADD these columns IF NOT EXISTS (idempotent) — the old ticket_id /
--      note_body / phrases_used / editor_email columns remain for backward compatibility.
--
--      A UNIQUE constraint on (queue_id, note_source) enables the ON CONFLICT UPSERT
--      that recording.py already attempts.  The two sources are:
--        'llm_paraphrase'   — written by the STT chain (recording.py) at done stage
--        'investigator'     — written by the auto-save endpoint (POST /investigation-note)
--
--   2. workbench.customer_promise — new table for Section 13d.
--      Per project_case_page_layout_pdf.md §13d and plan §10.2.
--      Pilot scope: captures the free-text promise + optional JSONB item list.
--      Downstream flow A (delivery tracking) is β — table shape locked here
--      so the β worker can read it without schema churn.
--
-- Idempotent: ADD COLUMN IF NOT EXISTS / CREATE TABLE IF NOT EXISTS throughout.
-- Grants: voc_orchestrator is the sole writer (matching 012 pattern).
-- Next migration number after 027_pii_access_audit.sql (026 = case_violation).

-- ============================================================
-- 1. Extend workbench.investigation_note
-- ============================================================

ALTER TABLE workbench.investigation_note
    ADD COLUMN IF NOT EXISTS queue_id       BIGINT REFERENCES nps.callback_queue(queue_id) ON DELETE CASCADE,
    ADD COLUMN IF NOT EXISTS transcript_id  BIGINT REFERENCES nps.transcript(transcript_id) ON DELETE SET NULL,
    ADD COLUMN IF NOT EXISTS note_text      TEXT,
    ADD COLUMN IF NOT EXISTS note_source    TEXT
        CHECK (note_source IS NULL OR note_source IN ('llm_paraphrase', 'investigator'));

-- UNIQUE constraint on (queue_id, note_source) to support ON CONFLICT UPSERT.
-- Condition: only apply when both are non-NULL (partial unique index).
CREATE UNIQUE INDEX IF NOT EXISTS idx_investigation_note_queue_source
    ON workbench.investigation_note (queue_id, note_source)
    WHERE queue_id IS NOT NULL AND note_source IS NOT NULL;

-- Index to fetch by queue_id quickly (investigator auto-save + read-back)
CREATE INDEX IF NOT EXISTS idx_investigation_note_queue_id
    ON workbench.investigation_note (queue_id)
    WHERE queue_id IS NOT NULL;

-- ============================================================
-- 2. workbench.customer_promise
-- ============================================================
-- Section 13d input surface. One row per case (UNIQUE on queue_id).
-- promised_items JSONB is optional structured list:
--   [{text: "Refund ₹420", sla_hours: 24}, …]
-- β flow A worker reads this table to create per-item tracking tickets.

CREATE TABLE IF NOT EXISTS workbench.customer_promise (
    promise_id      BIGSERIAL PRIMARY KEY,
    queue_id        BIGINT NOT NULL REFERENCES nps.callback_queue(queue_id) ON DELETE CASCADE,
    promised_text   TEXT NOT NULL,
    promised_items  JSONB,                          -- [{text, sla_hours, status}, ...]
    promised_at     TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    by_actor        TEXT NOT NULL DEFAULT 'workbench-investigator',
    updated_at      TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE (queue_id)                               -- one promise record per case (upsert target)
);

CREATE INDEX IF NOT EXISTS idx_customer_promise_queue
    ON workbench.customer_promise (queue_id);

-- ============================================================
-- Grants — voc_orchestrator is the writer
-- ============================================================

-- investigation_note: voc_orchestrator already has INSERT, UPDATE, SELECT (mig 012)
-- No new GRANT needed for the added columns — table-level grants cover them.

-- customer_promise: new table needs full grants
GRANT SELECT, INSERT, UPDATE ON workbench.customer_promise TO voc_orchestrator;
GRANT USAGE, SELECT ON SEQUENCE workbench.customer_promise_promise_id_seq TO voc_orchestrator;

-- Readers (cross-schema joins for digest + future β flow A worker)
GRANT SELECT ON workbench.customer_promise TO
    voc_llm_extract,
    voc_email_dispatch,
    voc_sheet_sync,
    voc_pattern_detect,
    voc_specialist_sync,
    voc_cdr_import;

-- Sanity checks
DO $$
DECLARE
    missing TEXT := '';
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM information_schema.columns
        WHERE table_schema = 'workbench' AND table_name = 'investigation_note'
          AND column_name = 'queue_id'
    ) THEN missing := missing || ' investigation_note.queue_id'; END IF;

    IF NOT EXISTS (
        SELECT 1 FROM information_schema.columns
        WHERE table_schema = 'workbench' AND table_name = 'investigation_note'
          AND column_name = 'note_text'
    ) THEN missing := missing || ' investigation_note.note_text'; END IF;

    IF NOT EXISTS (
        SELECT 1 FROM information_schema.columns
        WHERE table_schema = 'workbench' AND table_name = 'investigation_note'
          AND column_name = 'note_source'
    ) THEN missing := missing || ' investigation_note.note_source'; END IF;

    IF NOT EXISTS (
        SELECT 1 FROM information_schema.tables
        WHERE table_schema = 'workbench' AND table_name = 'customer_promise'
    ) THEN missing := missing || ' customer_promise(table)'; END IF;

    IF missing <> '' THEN
        RAISE EXCEPTION '028: missing objects: %', missing;
    ELSE
        RAISE NOTICE '028: investigation_note extended + customer_promise created.';
    END IF;
END $$;

-- Migration ledger
INSERT INTO migrations.applied (name, applied_at)
VALUES ('028_section13_investigation_note_customer_promise', NOW())
ON CONFLICT (name) DO NOTHING;
