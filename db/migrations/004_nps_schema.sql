-- 004_nps_schema.sql
-- nps schema: callback_queue, queue_state_log, recording, transcript,
-- extraction, extraction_review_queue.
-- Also adds the FK from voc.complaint.source_extraction_id -> nps.extraction.

CREATE SCHEMA IF NOT EXISTS nps;

-- ============================================================
-- nps.callback_queue — 18-state machine for NPS/VPP callbacks
-- ============================================================
CREATE TABLE IF NOT EXISTS nps.callback_queue (
    queue_id                BIGSERIAL PRIMARY KEY,
    feedback_uuid           TEXT NOT NULL UNIQUE,
    request_id              TEXT,
    specialist_id               BIGINT REFERENCES specialist.master(specialist_id),
    customer_phone          TEXT,
    nps                     INT,
    is_vpp                  BOOLEAN,
    scheduled_at            TIMESTAMPTZ,
    status                  TEXT NOT NULL DEFAULT 'pending'
        CHECK (status IN (
            'pending',
            'queued',
            'dialed',
            'no_answer',
            'requeue',
            'wrong_person',
            'completed_call',
            'recording_received',
            'transcribed',
            'extracted',
            'capture_issue',
            'case_intake_done',
            'ready_to_call',        -- state #19 added 2026-05-12 (LLD §2.2, case page §11 gate)
            'ticket_drafted',
            'email_dispatched',
            'done',
            'skipped_dup',
            'failed',
            'done_no_callback'
        )),
    cdr_call_id             TEXT,
    s3_recording_url        TEXT,
    transcript_id           BIGINT,                     -- denormalized shortcut; FK added after nps.transcript created
    extraction_id           BIGINT,                     -- denormalized shortcut; FK added after nps.extraction created
    voc_sheet_row_id        INT,
    email_log_id            BIGINT,
    capture_issue_flag      BOOLEAN DEFAULT FALSE,
    inserted_at             TIMESTAMPTZ DEFAULT NOW(),
    updated_at              TIMESTAMPTZ DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_callback_status ON nps.callback_queue(status, scheduled_at);

-- ============================================================
-- nps.queue_state_log — immutable state transition audit
-- ============================================================
CREATE TABLE IF NOT EXISTS nps.queue_state_log (
    id          BIGSERIAL PRIMARY KEY,
    queue_id    BIGINT NOT NULL REFERENCES nps.callback_queue(queue_id) ON DELETE CASCADE,
    from_status TEXT,
    to_status   TEXT NOT NULL,
    at          TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    by_actor    TEXT NOT NULL,                          -- 'orchestrator' / 'stt-worker' / 'llm-extract-worker' / 'manual:<user>'
    reason      TEXT
);

CREATE INDEX IF NOT EXISTS idx_state_log_queue ON nps.queue_state_log(queue_id, at DESC);

-- ============================================================
-- nps.recording — audio file metadata from cdr-import
-- ============================================================
CREATE TABLE IF NOT EXISTS nps.recording (
    recording_id        BIGSERIAL PRIMARY KEY,
    queue_id            BIGINT REFERENCES nps.callback_queue(queue_id) ON DELETE CASCADE,
    file_path           TEXT NOT NULL,
    file_hash           TEXT NOT NULL UNIQUE,           -- sha256 of audio bytes (dedupes across CSV re-runs)
    duration_s          INT,
    cdr_call_id         TEXT,
    recording_url_source TEXT,
    s3_url_hash         TEXT,                           -- sha256(recording_url) — second dedup layer
    purge_at            TIMESTAMPTZ,                    -- 90d from fetched_at
    fetched_at          TIMESTAMPTZ DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_recording_queue ON nps.recording(queue_id);

-- ============================================================
-- nps.transcript — Whisper / Groq STT output
-- ============================================================
CREATE TABLE IF NOT EXISTS nps.transcript (
    transcript_id       BIGSERIAL PRIMARY KEY,
    recording_id        BIGINT NOT NULL REFERENCES nps.recording(recording_id) ON DELETE CASCADE,
    queue_id            BIGINT NOT NULL REFERENCES nps.callback_queue(queue_id) ON DELETE CASCADE,
    file_hash           TEXT NOT NULL,                  -- denormalized from recording for cache
    raw_text            TEXT NOT NULL,
    raw_text_redacted   TEXT,                           -- post-pii_scrubber output
    language            TEXT,                           -- 'en-IN' / 'hi' / 'kn' / 'mixed'
    confidence          REAL,
    stt_provider        TEXT NOT NULL,                  -- 'groq' / 'openai'
    stt_model           TEXT NOT NULL,                  -- 'whisper-large-v3' / 'whisper-1'
    duration_s          INT,
    purge_at            TIMESTAMPTZ NOT NULL,           -- recording.fetched_at + 90d
    transcribed_at      TIMESTAMPTZ DEFAULT NOW(),
    UNIQUE(file_hash)                                   -- cache key: same audio never re-transcribed
);

CREATE INDEX IF NOT EXISTS idx_transcript_queue ON nps.transcript(queue_id);

-- ============================================================
-- nps.extraction — LLM ExtractionResult output (load-bearing)
-- ============================================================
CREATE TABLE IF NOT EXISTS nps.extraction (
    extraction_id               BIGSERIAL PRIMARY KEY,
    transcript_id               BIGINT NOT NULL REFERENCES nps.transcript(transcript_id) ON DELETE CASCADE,
    queue_id                    BIGINT NOT NULL REFERENCES nps.callback_queue(queue_id) ON DELETE CASCADE,
    specialist_id                   BIGINT REFERENCES specialist.master(specialist_id),
    -- Full ExtractionResult stored as jsonb audit + extracted columns for query
    payload                     JSONB NOT NULL,         -- full ExtractionResult dump
    channel                     TEXT NOT NULL DEFAULT 'at_home_specialist',
    violation_domain            TEXT NOT NULL,
    violation_specific          TEXT NOT NULL,
    type_of_issue               TEXT NOT NULL,          -- Integrity / Attitude / Fatal / Non-Fatal
    iap_tag                     TEXT NOT NULL,
    iap_action                  TEXT NOT NULL,
    penalty_rs                  INT NOT NULL,
    penalty_points              INT NOT NULL,
    observation_period_days     INT NOT NULL,
    summary                     TEXT NOT NULL,
    customer_quote              TEXT,
    confidence_overall          REAL NOT NULL,
    confidence_per_field        JSONB NOT NULL,
    capture_issue_flag          BOOLEAN NOT NULL DEFAULT FALSE,
    capture_issue_reasons       TEXT[] DEFAULT '{}',
    recommended_action          TEXT NOT NULL,
    recommended_recipients      TEXT[] DEFAULT '{}',
    matched_rule_id             TEXT,
    severity_within_step        INT,
    llm_provider                TEXT NOT NULL,          -- 'anthropic' / 'nvidia_nemotron'
    llm_model                   TEXT NOT NULL,
    tokens_in                   INT,
    tokens_out                  INT,
    cost_usd                    NUMERIC(10,6),
    extracted_at                TIMESTAMPTZ DEFAULT NOW(),
    UNIQUE(transcript_id)
);

CREATE INDEX IF NOT EXISTS idx_extraction_queue ON nps.extraction(queue_id);
CREATE INDEX IF NOT EXISTS idx_extraction_specialist ON nps.extraction(specialist_id, extracted_at DESC);
CREATE INDEX IF NOT EXISTS idx_extraction_capture ON nps.extraction(capture_issue_flag) WHERE capture_issue_flag = TRUE;
CREATE INDEX IF NOT EXISTS idx_extraction_violation ON nps.extraction(violation_domain, violation_specific);

-- ============================================================
-- nps.extraction_review_queue — human review for capture-issue rows
-- ============================================================
CREATE TABLE IF NOT EXISTS nps.extraction_review_queue (
    review_id           BIGSERIAL PRIMARY KEY,
    extraction_id       BIGINT NOT NULL REFERENCES nps.extraction(extraction_id) ON DELETE CASCADE UNIQUE,
    queue_id            BIGINT NOT NULL REFERENCES nps.callback_queue(queue_id) ON DELETE CASCADE,
    reasons             TEXT[] NOT NULL,                -- copy of capture_issue_reasons
    routed_to           TEXT NOT NULL DEFAULT 'shadow_reviewers',
    status              TEXT NOT NULL DEFAULT 'pending', -- pending / claimed / resolved / dismissed
    claimed_by          TEXT,
    claimed_at          TIMESTAMPTZ,
    resolved_at         TIMESTAMPTZ,
    resolution          TEXT,                           -- 'corrected' / 'confirmed_as_is' / 'dismissed'
    corrected_payload   JSONB,                          -- if resolution='corrected', the updated extraction
    created_at          TIMESTAMPTZ DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_review_status ON nps.extraction_review_queue(status, created_at);

-- ============================================================
-- Now that nps.extraction exists, add the FK from voc.complaint
-- ============================================================
ALTER TABLE voc.complaint
    ADD CONSTRAINT fk_complaint_extraction
    FOREIGN KEY (source_extraction_id) REFERENCES nps.extraction(extraction_id)
    NOT VALID;  -- NOT VALID avoids full-table scan on empty table; validate with separate migration if needed

INSERT INTO migrations.applied(name) VALUES ('004_nps_schema') ON CONFLICT DO NOTHING;
