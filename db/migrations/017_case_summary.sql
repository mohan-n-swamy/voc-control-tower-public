-- 017_case_summary.sql
--
-- Case Summary Synthesis service backing tables.
-- Per docs/plans/case-summary-synthesis.md (v0 design 2026-05-09).
--
-- v0 BASELINE — assumes Mohan locks Decision C2 (typed columns + JSONB metadata)
-- and Decision D2 (append-only versioning, latest = MAX(version) per case_id).
-- Revise if decisions land differently.
--
-- One table + one view:
--   workbench.case_summary           — append-only versioned synthesis
--   workbench.case_summary_current   — view returning latest version per case
--
-- Lives in workbench schema (created by mig 012). Reuses the workbench
-- writer/reader grant pattern.
--
-- Sole writer at v0: voc_case_summary (NEW role for the case-summary-api
-- service on :8004). voc_orchestrator gets SELECT for cross-service joins.
-- voc_email_dispatch gets SELECT for email body composition.

-- ============================================================
-- 1. New service role for case-summary-api
--    Password sourced from VOC_PG_CASE_SUMMARY_PASSWORD env var via the
--    standard ops/migrate.sh envsubst pattern (matches mig 008 shape).
-- ============================================================
DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'voc_case_summary') THEN
        CREATE ROLE voc_case_summary WITH LOGIN PASSWORD '${VOC_PG_CASE_SUMMARY_PASSWORD}';
    END IF;
END
$$;

GRANT USAGE ON SCHEMA workbench TO voc_case_summary;
GRANT USAGE ON SCHEMA nps      TO voc_case_summary;
GRANT USAGE ON SCHEMA specialist   TO voc_case_summary;
GRANT USAGE ON SCHEMA voc      TO voc_case_summary;

-- Read access: synthesizer pulls inputs from existing tables
GRANT SELECT ON nps.callback_queue,
                nps.transcript,
                nps.extraction
            TO voc_case_summary;
GRANT SELECT ON specialist.master,
                specialist.event,
                specialist.scorecard
            TO voc_case_summary;
GRANT SELECT ON voc.complaint TO voc_case_summary;

-- ============================================================
-- 2. workbench.case_summary
--    Append-only versioned synthesis per case.
--    Decision D2: each edit = new row (version + 1). Latest = MAX(version).
--    Decision C2: synthesis_text + typed metadata cols + JSONB extras.
-- ============================================================
CREATE TABLE IF NOT EXISTS workbench.case_summary (
    case_summary_id     BIGSERIAL PRIMARY KEY,
    case_id             BIGINT NOT NULL,                    -- = nps.callback_queue.queue_id
                                                            -- (FK left implicit since callback_queue rows can be cleaned up)
    version             INT    NOT NULL,                    -- 1, 2, 3 ... append-only

    -- ----- Synthesis output (the actual content) -----
    synthesis_text      TEXT   NOT NULL,                    -- markdown narrative
    synthesis_action    TEXT   NOT NULL,                    -- 1-line recommended action
    synthesis_confidence REAL  NOT NULL CHECK (synthesis_confidence >= 0.0
                                          AND synthesis_confidence <= 1.0),
    synthesis_severity  INT    CHECK (synthesis_severity BETWEEN 1 AND 5),
    voc_category        TEXT,                               -- denormalized from nps.extraction
    voc_subcategory     TEXT,                               -- denormalized

    -- ----- Provenance / audit -----
    is_llm_generated    BOOLEAN NOT NULL DEFAULT TRUE,      -- FALSE = associate wrote from scratch
    edited_by           TEXT    NOT NULL,                   -- 'system:case-summary-api' OR user email
    edited_at           TIMESTAMPTZ NOT NULL DEFAULT NOW(),

    -- ----- LLM provenance (NULL on associate edits) -----
    llm_model           TEXT,                               -- 'claude-sonnet-4-6'
    tokens_in           INT,
    tokens_out          INT,
    cache_read_tokens   INT,
    cache_write_tokens  INT,
    cost_usd            NUMERIC(10,6),

    -- ----- Diff vs prior version (computed at INSERT time by service) -----
    diff_summary        TEXT,                               -- "+ added: ..., - removed: ..."

    -- ----- Free-form metadata for future fields without schema bump -----
    extra               JSONB DEFAULT '{}'::jsonb,

    UNIQUE(case_id, version)
);

-- Indexes:
--   - case_id + version DESC: every read does "give me latest for case X" → covering
--   - voc_category / voc_subcategory: for analytics + pattern_detect cross-service joins
--   - GIN on extra: ad-hoc payload queries
CREATE INDEX IF NOT EXISTS idx_case_summary_case_version
    ON workbench.case_summary(case_id, version DESC);
CREATE INDEX IF NOT EXISTS idx_case_summary_voc_cat
    ON workbench.case_summary(voc_category, voc_subcategory);
CREATE INDEX IF NOT EXISTS idx_case_summary_edited_at
    ON workbench.case_summary(edited_at DESC);
CREATE INDEX IF NOT EXISTS idx_case_summary_extra_gin
    ON workbench.case_summary USING gin(extra);
-- Capture-issue surface (synthesis_confidence < 0.7 OR severity >= 4):
--   not a partial index here since both fields are commonly queried independently.

-- ============================================================
-- 3. View — workbench.case_summary_current
--    Returns latest (highest-version) row per case_id.
--    Use this for the "show me the case summary" read path.
--    DISTINCT ON is the Postgres-native way to get max-per-group.
-- ============================================================
CREATE OR REPLACE VIEW workbench.case_summary_current AS
SELECT DISTINCT ON (case_id) *
FROM workbench.case_summary
ORDER BY case_id, version DESC;

-- ============================================================
-- 4. Grants — writer / reader pattern (mirrors mig 012)
-- ============================================================

-- Writer: voc_case_summary
GRANT SELECT, INSERT ON workbench.case_summary TO voc_case_summary;
GRANT USAGE, SELECT ON SEQUENCE workbench.case_summary_case_summary_id_seq TO voc_case_summary;
GRANT SELECT ON workbench.case_summary_current TO voc_case_summary;

-- Readers: orchestrator (Screen 02 / 05 GET path) + email_dispatch (email body)
GRANT SELECT ON workbench.case_summary,
                workbench.case_summary_current
            TO voc_orchestrator,
               voc_email_dispatch;

-- Pattern_detect reads voc_category / voc_subcategory aggregates over time
GRANT SELECT ON workbench.case_summary,
                workbench.case_summary_current
            TO voc_pattern_detect;

-- ============================================================
-- 5. Helpful comments (psql \d+ output)
-- ============================================================
COMMENT ON TABLE workbench.case_summary IS
    'Append-only LLM-synthesised case summary. Each edit = new row (version+1). '
    'Latest = workbench.case_summary_current view. Drives Screen 02/05 top card, '
    'CAPA storyline, FieldSpecialist email body. Doctrine: docs/DESIGN-PRINCIPLES.md §1.';

COMMENT ON COLUMN workbench.case_summary.synthesis_action IS
    '1-line recommended action shown at top of Screen 02/05. The "what should I do" answer.';

COMMENT ON COLUMN workbench.case_summary.synthesis_text IS
    'Markdown narrative anchored on 5 points: context, what happened, what failed, '
    'pattern, recommendation. Editable. Persisted append-only.';

COMMENT ON COLUMN workbench.case_summary.diff_summary IS
    'Computed at INSERT time by the service: "+ added: X · - removed: Y" vs prior version. '
    'Lets quality reviewers find LLM-vs-associate divergence patterns.';

-- ============================================================
-- Migration ledger
-- ============================================================
INSERT INTO migrations.applied(name)
    VALUES ('017_case_summary')
    ON CONFLICT DO NOTHING;
