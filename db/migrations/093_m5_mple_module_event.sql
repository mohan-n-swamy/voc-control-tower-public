-- 093_m5_mple_module_event.sql
-- 2026-05-15  M5 v1.1 — per-module training events from Mple API
--
-- Source: /users/user-training-detail/{userId} (shipped by Mple 2026-05-15
-- per LMS vendor spec same day; sample payload in
-- docs/plans/m5-mple-module-detail-spec.md §2).
--
-- Adds ONE new table to the existing `training` schema:
--   training.mple_module_event — one row per (mple_user_id, training_name,
--     module_name, assigned_at). UPSERT-keyed on that 4-tuple.
--
-- Existing M5 substrate untouched:
--   training.event             — sheet-driven (training_sheet_sync.py)
--   training.vpp_mp_event      — sheet-driven (vpp_mp_sync.py)
--   training.complaint_link    — sheet-driven (wow_complaints_sync.py)
--   training.user_registry     — Mple organization-users mirror
--   training.snapshot          — Mple aggregate progress
--   training.sync_run          — shared run-ledger (CHECK enum extended below)
--
-- Single-writer canon: voc_training (existing from mig 060). Readers fan
-- out per the mig 060 template — every voc_* role gets SELECT.
--
-- Probes (per probe-real-data tenet, 2026-05-14):
--   1. Schema    — `training` schema exists (mig 060). voc_training role exists.
--   2. Format    — DEFERRED to Stage 4-5 VPS probe (no MPLE_API_KEY in agent env).
--   3. Grants    — voc_training already has ALL + default-privileges on schema (mig 060).
--   4. Cardinal. — bridge JOIN identical to mple_sync.py v1 pattern (works live).
--   5. Volatile. — no IMMUTABLE-required functions used; NOW() only in DEFAULT.
--
-- Rollback: 093_m5_mple_module_event.down.sql

BEGIN;

-- ===========================================================================
-- 1. Extend training.sync_run.mode CHECK to include 'module_detail'
-- ===========================================================================

ALTER TABLE training.sync_run
    DROP CONSTRAINT IF EXISTS sync_run_mode_check;

ALTER TABLE training.sync_run
    ADD CONSTRAINT sync_run_mode_check
    CHECK (mode IN ('full','incremental','csv','progress_only','module_detail'));

-- ===========================================================================
-- 2. training.mple_module_event — per-module training events from Mple API
-- ===========================================================================

CREATE TABLE training.mple_module_event (
    event_id              BIGSERIAL PRIMARY KEY,
    specialist_id             BIGINT REFERENCES specialist_360.identity(specialist_id) ON DELETE SET NULL,
    mple_user_id          TEXT NOT NULL,                  -- Mongo ObjectId (24-hex) from Mple
    employee_code         TEXT,                            -- bridge audit; may be NULL pre-resolution
    training_name         TEXT NOT NULL,
    training_published_at TIMESTAMPTZ,
    module_name           TEXT NOT NULL,
    module_type           TEXT NOT NULL,                   -- 'roleplay' | 'video' | future Mple types
    completed             BOOLEAN NOT NULL DEFAULT FALSE,
    assigned_at           TIMESTAMPTZ NOT NULL,            -- part of UNIQUE; never NULL upstream
    completed_at          TIMESTAMPTZ,
    raw_payload           JSONB NOT NULL,
    sync_run_id           BIGINT REFERENCES training.sync_run(run_id) ON DELETE SET NULL,
    source_pull_id        TEXT NOT NULL,                   -- stable-hash of conflict key
    ingested_at           TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    refreshed_at          TIMESTAMPTZ NOT NULL DEFAULT NOW(),

    UNIQUE (mple_user_id, training_name, module_name, assigned_at)
);

-- Indexes — chosen for the documented read patterns (spec §8).

-- partial idx — specialist timeline scan (skip unresolved bridge rows)
CREATE INDEX idx_mme_specialist
    ON training.mple_module_event (specialist_id, assigned_at DESC)
    WHERE specialist_id IS NOT NULL;

-- analytics — completion rollup per training
CREATE INDEX idx_mme_training
    ON training.mple_module_event (training_name, completed);

-- analytics — module-type rollup
CREATE INDEX idx_mme_module_type
    ON training.mple_module_event (module_type);

-- freshness scan (G-guard M5-G7)
CREATE INDEX idx_mme_ingested
    ON training.mple_module_event (ingested_at DESC);

-- mple_user_id direct lookup (debug + per-user scan)
CREATE INDEX idx_mme_mple_user
    ON training.mple_module_event (mple_user_id);

COMMENT ON TABLE training.mple_module_event IS
    'Per-module training events pulled from Mple /users/user-training-detail/{userId}. '
    'One row per (mple_user_id, training_name, module_name, assigned_at). '
    'UPSERT key absorbs duplicate calls; re-assignment of same module produces a new row '
    'because assigned_at advances. voc_training is the sole writer.';

COMMENT ON COLUMN training.mple_module_event.specialist_id IS
    'Resolved via training.user_registry.employee_code -> specialist_360.identity.emp_id. '
    'SET NULL when bridge fails (FieldSpecialist in Mple but not in our active universe).';

COMMENT ON COLUMN training.mple_module_event.module_type IS
    'TEXT (not enum) on purpose: Mple may add new types ("document", "quiz") without '
    'breaking the worker. Observed so far (2026-05-15): roleplay, video.';

COMMENT ON COLUMN training.mple_module_event.assigned_at IS
    'Part of the UNIQUE conflict key. Acts as version-stamp — same module re-assigned '
    'in a new wave gets a new row, not an overwrite.';

-- ===========================================================================
-- 3. Ownership — match mig 073 pattern for new tables
-- ===========================================================================
ALTER TABLE    training.mple_module_event                       OWNER TO voc_training;
ALTER SEQUENCE training.mple_module_event_event_id_seq          OWNER TO voc_training;

-- ===========================================================================
-- 4. GRANTs — single-writer canon
--    Writer: voc_training (full mutate)
--    Readers: every voc_* role gets SELECT (mirror mig 060 + 073)
-- ===========================================================================

GRANT SELECT, INSERT, UPDATE, DELETE ON training.mple_module_event TO voc_training;
GRANT USAGE, SELECT ON SEQUENCE training.mple_module_event_event_id_seq TO voc_training;

-- Reader fan-out (every voc_* role gets SELECT)
GRANT SELECT ON training.mple_module_event TO
    voc_orchestrator, voc_llm_extract, voc_case_summary, voc_specialist_sync,
    voc_sheet_sync, voc_freshdesk_webhook, voc_pattern_detect, voc_stt_worker,
    voc_cdr_import, voc_email_dispatch, voc_coc_catalog, voc_hub_org,
    voc_request_journey, voc_penalty, voc_roster, voc_nps, voc_specialist_360,
    voc_customer_360;

-- ===========================================================================
-- 5. Lock down PUBLIC
-- ===========================================================================
REVOKE ALL ON training.mple_module_event FROM PUBLIC;

-- ===========================================================================
-- 6. Self-record
-- ===========================================================================
INSERT INTO migrations.applied(name)
    VALUES ('093_m5_mple_module_event')
    ON CONFLICT DO NOTHING;

COMMIT;
