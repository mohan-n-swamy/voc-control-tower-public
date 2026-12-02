-- 055_nps_response_init.sql
-- 2026-05-13  M8 — NPS survey response store (canon position #8)
--
-- Full 28-column passthrough of GOLD.LOGISTICS.SPECIALIST_FEEDBACK_RESPONSES.
-- New role voc_nps owns writes on nps.response. Existing nps.* tables
-- (callback_queue, transcript, extraction, recording) untouched — multi-
-- writer reality kept until M16 cleanup.
--
-- Spec: docs/plans/nps-spec.md
-- ----------------------------------------------------------------------------

BEGIN;

-- ===========================================================================
-- Role
-- ===========================================================================

DO $$
BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'voc_nps') THEN
    CREATE ROLE voc_nps WITH LOGIN PASSWORD '${VOC_PG_NPS_PASSWORD}';
  END IF;
END
$$;

-- ===========================================================================
-- nps.response — verbatim 28-column passthrough
-- ===========================================================================

CREATE TABLE nps.response (
    feedback_uuid          TEXT PRIMARY KEY,
    response_id            BIGINT,
    survey_id              BIGINT,
    feedback_token         TEXT,
    source_status          TEXT,
    -- Context
    request_id             TEXT,
    specialist_id              BIGINT,
    emp_id                 TEXT,
    specialist_name            TEXT,
    specialist_photo           TEXT,
    hub_name               TEXT,
    city_code              TEXT,
    scheduled_at           TIMESTAMPTZ,
    -- 9 survey answer columns
    nps                    INT CHECK (nps IS NULL OR (nps >= 0 AND nps <= 5)),
    navigation             TEXT,
    experience             TEXT,
    prick                  TEXT,
    appearance             TEXT,
    prick_count            TEXT,
    single_needle_prick    TEXT,
    needle_prick_experience TEXT,
    feedback_comments      TEXT,
    -- Derived flags
    is_bad_nps             BOOLEAN GENERATED ALWAYS AS (nps IS NOT NULL AND nps <= 3) STORED,
    is_painful             BOOLEAN,
    is_grooming_fail       BOOLEAN GENERATED ALWAYS AS (appearance = 'No') STORED,
    has_comment            BOOLEAN GENERATED ALWAYS AS (feedback_comments IS NOT NULL AND LENGTH(TRIM(feedback_comments)) > 0) STORED,
    -- Lifecycle
    created_by             TEXT,
    source_created_at      TIMESTAMPTZ,
    opened_at              TIMESTAMPTZ,
    last_autosave_at       TIMESTAMPTZ,
    completed_at           TIMESTAMPTZ,
    source_deleted_at      TIMESTAMPTZ,
    -- voc-ct audit
    synced_at              TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    inserted_at            TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX idx_nps_response_request    ON nps.response (request_id) WHERE request_id IS NOT NULL;
CREATE INDEX idx_nps_response_specialist     ON nps.response (specialist_id, completed_at DESC) WHERE specialist_id IS NOT NULL;
CREATE INDEX idx_nps_response_completed  ON nps.response (completed_at DESC);
CREATE INDEX idx_nps_response_bad_nps    ON nps.response (completed_at DESC) WHERE is_bad_nps = TRUE;
CREATE INDEX idx_nps_response_painful    ON nps.response (completed_at DESC) WHERE is_painful = TRUE;
CREATE INDEX idx_nps_response_grooming   ON nps.response (completed_at DESC) WHERE is_grooming_fail = TRUE;
CREATE INDEX idx_nps_response_comments   ON nps.response (completed_at DESC) WHERE has_comment = TRUE;
CREATE INDEX idx_nps_response_comment_fts ON nps.response USING gin(to_tsvector('english', coalesce(feedback_comments, '')));

-- ===========================================================================
-- GRANTs
-- ===========================================================================

GRANT USAGE ON SCHEMA nps TO voc_nps;
GRANT ALL ON nps.response TO voc_nps;
-- voc_nps reads existing nps.* tables for context (workflow status, transcripts, etc.)
GRANT SELECT ON nps.callback_queue, nps.transcript, nps.extraction,
                nps.recording, nps.extraction_review_queue, nps.queue_state_log
              TO voc_nps;

-- Reader fan-out on nps.response
GRANT SELECT ON nps.response TO
  voc_orchestrator, voc_llm_extract, voc_case_summary, voc_specialist_sync,
  voc_sheet_sync, voc_freshdesk_webhook, voc_pattern_detect, voc_stt_worker,
  voc_cdr_import, voc_email_dispatch, voc_specialist_360, voc_coc_catalog,
  voc_hub_org, voc_request_journey, voc_penalty, voc_roster;

REVOKE ALL ON nps.response FROM PUBLIC;

INSERT INTO migrations.applied(name) VALUES ('055_nps_response_init') ON CONFLICT DO NOTHING;

COMMIT;
