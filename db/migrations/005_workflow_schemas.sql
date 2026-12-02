-- 005_workflow_schemas.sql
-- webhook, orchestrator, cdr, pattern schemas with all tables per LLD.

-- ============================================================
-- webhook schema — freshdesk event ingest
-- Sole writer: voc_freshdesk_webhook
-- ============================================================
CREATE SCHEMA IF NOT EXISTS webhook;

CREATE TABLE IF NOT EXISTS webhook.event (
    event_id            BIGSERIAL PRIMARY KEY,
    source              TEXT NOT NULL,                  -- 'freshdesk'
    event_type          TEXT NOT NULL,                  -- 'ticket_created' / 'ticket_updated' / 'note_added'
    external_id         TEXT NOT NULL,                  -- freshdesk ticket id
    received_at         TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    payload             JSONB NOT NULL,
    signature           TEXT,                           -- header echo for replay forensics
    processing_status   TEXT NOT NULL DEFAULT 'pending', -- pending / claimed / processed / dead
    processed_at        TIMESTAMPTZ,
    error               TEXT,
    inserted_at         TIMESTAMPTZ DEFAULT NOW(),
    UNIQUE(source, event_type, external_id, received_at)
);

CREATE INDEX IF NOT EXISTS idx_webhook_event_status ON webhook.event(processing_status, received_at)
    WHERE processing_status IN ('pending', 'claimed');

-- ============================================================
-- orchestrator schema — pipeline run + step tracking
-- Sole writer: voc_orchestrator
-- ============================================================
CREATE SCHEMA IF NOT EXISTS orchestrator;

CREATE TABLE IF NOT EXISTS orchestrator.pipeline_run (
    run_id          BIGSERIAL PRIMARY KEY,
    pipeline        TEXT NOT NULL,                      -- 'nps_callback' / 'sync.specialist-master' / 'sync.voc' / 'patterns.scan' / 'sla.scan'
    started_at      TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    finished_at     TIMESTAMPTZ,
    started_by      TEXT NOT NULL,                      -- 'cron' / 'manual:<user>' / 'webhook'
    args            JSONB DEFAULT '{}'::jsonb,
    status          TEXT NOT NULL DEFAULT 'running',    -- running / ok / partial / error / locked_out
    rows_processed  INT,
    errors          INT DEFAULT 0,
    error_summary   TEXT,
    advisory_key    BIGINT,                             -- key passed to pg_advisory_lock
    UNIQUE(pipeline, started_at)
);

CREATE INDEX IF NOT EXISTS idx_run_pipeline ON orchestrator.pipeline_run(pipeline, started_at DESC);

CREATE TABLE IF NOT EXISTS orchestrator.pipeline_step (
    step_id         BIGSERIAL PRIMARY KEY,
    run_id          BIGINT NOT NULL REFERENCES orchestrator.pipeline_run(run_id) ON DELETE CASCADE,
    step_name       TEXT NOT NULL,                      -- 'fetch_nps_low' / 'resolve_specialist' / 'invoke_stt' / 'invoke_llm_extract'
    started_at      TIMESTAMPTZ NOT NULL,
    finished_at     TIMESTAMPTZ,
    status          TEXT NOT NULL,                      -- ok / error / skipped
    payload         JSONB DEFAULT '{}'::jsonb,
    stdout_tail     TEXT,                               -- last 16KB of subprocess stdout
    error           TEXT
);

CREATE INDEX IF NOT EXISTS idx_step_run ON orchestrator.pipeline_step(run_id, started_at);

-- ============================================================
-- cdr schema — CDR CSV import audit
-- Sole writer: voc_cdr_import
-- ============================================================
CREATE SCHEMA IF NOT EXISTS cdr;

CREATE TABLE IF NOT EXISTS cdr.import_file (
    file_id         BIGSERIAL PRIMARY KEY,
    file_path       TEXT NOT NULL,
    file_sha256     TEXT NOT NULL UNIQUE,               -- file-level dedup
    file_size_bytes BIGINT,
    rows_seen       INT,
    rows_imported   INT,
    rows_skipped    INT,
    rows_failed     INT,
    started_at      TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    finished_at     TIMESTAMPTZ,
    status          TEXT NOT NULL DEFAULT 'running',    -- running / ok / partial / error
    error           TEXT,
    imported_by     TEXT,
    inserted_at     TIMESTAMPTZ DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS cdr.import_row (
    import_row_id   BIGSERIAL PRIMARY KEY,
    file_id         BIGINT NOT NULL REFERENCES cdr.import_file(file_id) ON DELETE CASCADE,
    row_num         INT NOT NULL,
    row_sha256      TEXT NOT NULL,                      -- per-row hash (cdr_call_id + recording_url + raw cells)
    cdr_call_id     TEXT NOT NULL,
    request_id      TEXT,
    customer_phone  TEXT,
    call_started_at TIMESTAMPTZ,
    call_duration_s INT,
    recording_url   TEXT,
    queue_id        BIGINT REFERENCES nps.callback_queue(queue_id),
    recording_id    BIGINT,
    status          TEXT NOT NULL,                      -- 'imported' / 'skipped_dup' / 'failed'
    error           TEXT,
    UNIQUE(row_sha256)
);

CREATE INDEX IF NOT EXISTS idx_cdr_row_file ON cdr.import_row(file_id, row_num);

-- ============================================================
-- pattern schema — cohort pattern detection runs + alerts
-- Sole writer: voc_pattern_detect
-- ============================================================
CREATE SCHEMA IF NOT EXISTS pattern;

CREATE TABLE IF NOT EXISTS pattern.detection_run (
    run_id              BIGSERIAL PRIMARY KEY,
    rule_id             TEXT NOT NULL,
    started_at          TIMESTAMPTZ NOT NULL,
    finished_at         TIMESTAMPTZ,
    status              TEXT NOT NULL DEFAULT 'running', -- running / ok / error
    candidates_scanned  INT,
    alerts_fired        INT,
    error               TEXT,
    inserted_at         TIMESTAMPTZ DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_detection_run_rule ON pattern.detection_run(rule_id, started_at DESC);

-- pattern.alert: REMOVED 2026-06-11 (specs/003 T-102 — from-zero rebuild repair).
-- The original block here carried `UNIQUE(..., (fired_at::date))`, which is
-- invalid syntax inside CREATE TABLE — this statement NEVER applied anywhere:
-- prod's 2026-05-12 state had only pattern.detection_run ("migration 005
-- partial apply", documented in 022), and migration 022 created the canonical
-- pattern.alert (fired_on GENERATED STORED + pattern_alert_daily_uq).
-- Removing the dead block (instead of fixing it) makes from-zero replay
-- converge to prod's real shape: 005 minus alert -> 022 creates alert.
-- FR-004 note: this edit does not alter anything any environment ever ran.

-- ============================================================
-- quality schema — Stage-3-prep placeholder (empty in Phase 0)
-- Referenced by specialist.master.derostered_action_id
-- ============================================================
CREATE SCHEMA IF NOT EXISTS quality;
-- Tables created in Stage 3 migrations. Schema created now so FK references compile.

INSERT INTO migrations.applied(name) VALUES ('005_workflow_schemas') ON CONFLICT DO NOTHING;
