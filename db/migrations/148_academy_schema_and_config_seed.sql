-- 148_academy_schema_and_config_seed.sql
-- 2026-07-17  TrainingAcademy (spec 068) — TrainingAcademy schema + config seed
--
-- Creates the TrainingAcademy data surface consumed by the academy_api service (v1 "SEE",
-- spec 068). DDL is the VERBATIM sketch from lld.md §7 (Mig 148); column names,
-- types, CHECKs and FKs match that sketch exactly.
--
--   TrainingAcademy.course_config              — per-course validity / due-window / role+dept
--                                        mandatory flags (config-as-files v1; PRD §4).
--   TrainingAcademy.training_matrix            — designation × course mandatory applicability
--                                        (PRD S2; compliance % computed over MANDATORY only).
--   TrainingAcademy.learner_exclusion_list     — vendor/test/external-trainer accounts excluded
--                                        from denominators (PRD S3).
--   TrainingAcademy.nudge_send_log             — per-learner nudge send history (PRD S7; v1.1 writes,
--                                        table present now so reads/funnels can join day-1).
--   TrainingAcademy.published_report_snapshot  — immutable frozen report snapshots (PRD S6).
--   TrainingAcademy.trainer_feedback           — learner→trainer ratings + text (PRD F25; v1.2 write
--                                        surface, the first TrainingAcademy WRITE).
--   TrainingAcademy.trainer_registry           — trainer profile identity/specialisation (PRD F24; v1.2,
--                                        admin CSV upsert; rating/count columns DERIVED later).
--
-- Single-writer canon: voc_academy (new role, NOLOGIN — app connects as its own
-- login role; voc_academy is the object-owner / privilege group, matching the
-- voc_training / voc_specialist_360 pattern in mig 060 / 050). Readers (every voc_*
-- role) get SELECT so cross-module SQL (specialist_360 → TrainingAcademy per PW3/Mig 150)
-- works without per-call grants.
--
-- Config seed: data/TrainingAcademy-config/{course_config.yaml,training_matrix.csv,
-- learner_exclusion.csv} are the AUTHORITATIVE source (loaded at runtime by
-- academy_api/config_loader.py per lld.md §11). This migration embeds the same
-- rows as an idempotent mirror so pure-SQL ladder joins work without a Python
-- boot dependency. ON CONFLICT DO NOTHING keeps it re-runnable.
--
-- Probes (probed live 2026-07-17):
--   training.mple_module_event = 21,356 rows · user_registry = 995 ·
--   snapshot_history = 0 (PW1) · 13 distinct courses. specialist_360.identity
--   exists (mig 050) with specialist_id BIGINT PK — FK target verified.
--
-- Rollback: 148_academy_schema_and_config_seed.down.sql
-- ----------------------------------------------------------------------------

BEGIN;

-- ===========================================================================
-- Role — NOLOGIN privilege group (no password var → no migrate.sh pre-flight entry)
-- ===========================================================================

DO $$
BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'voc_academy') THEN
    CREATE ROLE voc_academy WITH NOLOGIN;
  END IF;
END
$$;

-- ===========================================================================
-- Schema
-- ===========================================================================

CREATE SCHEMA IF NOT EXISTS TrainingAcademy AUTHORIZATION voc_academy;

-- ===========================================================================
-- TrainingAcademy.course_config — per-course validity + due windows + mandatory flags
-- PK = course_name (Mple canonical training_name; matches training.mple_module_event.training_name)
-- ===========================================================================

CREATE TABLE TrainingAcademy.course_config (
    course_name           TEXT PRIMARY KEY,
    validity_months       INT,                          -- NULL = permanent (PRD F23/S1)
    completion_window_days INT NOT NULL,                 -- days from assignment to due (S1)
    onboarding_window_days INT,                          -- if assigned on/near DOJ (S1)
    role_mandatory        BOOLEAN[] NOT NULL,            -- [Trainer, Onboarder, Clinician] T/F per role
    dept_mandatory        TEXT[] NOT NULL DEFAULT '{}',  -- ["OP","Lab"] → mandatory for these depts; '{}' = all
    created_at            TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

-- ===========================================================================
-- TrainingAcademy.training_matrix — designation × course mandatory applicability (S2)
-- ===========================================================================

CREATE TABLE TrainingAcademy.training_matrix (
    designation_code TEXT NOT NULL,
    course_name      TEXT NOT NULL,
    mandatory        BOOLEAN NOT NULL,
    created_at       TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    PRIMARY KEY (designation_code, course_name),
    FOREIGN KEY (course_name) REFERENCES TrainingAcademy.course_config(course_name)
);

-- ===========================================================================
-- TrainingAcademy.learner_exclusion_list — vendor/test/external accounts (S3)
-- ===========================================================================

CREATE TABLE TrainingAcademy.learner_exclusion_list (
    employee_code TEXT PRIMARY KEY,
    reason        TEXT NOT NULL,                        -- 'vendor_account' | 'test_account' | 'external_trainer'
    excluded_at   TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    CHECK (reason IN ('vendor_account', 'test_account', 'external_trainer'))
);

-- ===========================================================================
-- TrainingAcademy.nudge_send_log — per-learner nudge history (S7; v1.1 writes)
-- specialist_id nullable: a learner may be nudged before identity bridge resolves.
-- ===========================================================================

CREATE TABLE TrainingAcademy.nudge_send_log (
    nudge_id    BIGSERIAL PRIMARY KEY,
    specialist_id   BIGINT REFERENCES specialist_360.identity(specialist_id) ON DELETE SET NULL,
    course_name TEXT NOT NULL,
    sent_at     TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    channel     TEXT NOT NULL,                          -- 'email' | 'whatsapp' (v1.1+)
    status      TEXT NOT NULL,                          -- 'sent' | 'opened' | 'clicked' | 'responded'
    CHECK (channel IN ('email', 'whatsapp')),
    CHECK (status IN ('sent', 'opened', 'clicked', 'responded'))
);

-- ===========================================================================
-- TrainingAcademy.published_report_snapshot — immutable frozen reports (S6)
-- ===========================================================================

CREATE TABLE TrainingAcademy.published_report_snapshot (
    snapshot_id  BIGSERIAL PRIMARY KEY,
    period_date  DATE NOT NULL,                         -- start of week/month
    report_type  TEXT NOT NULL,                         -- 'weekly_digest' | 'monthly_bucket'
    payload      JSONB NOT NULL,                        -- frozen JSON snapshot
    generated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    CHECK (report_type IN ('weekly_digest', 'monthly_bucket'))
);

-- ===========================================================================
-- TrainingAcademy.trainer_feedback — learner→trainer ratings + text (F25; v1.2 WRITE)
-- One rating per assignment wave (latest wins is an app-side upsert, not a DB rule).
-- ===========================================================================

CREATE TABLE TrainingAcademy.trainer_feedback (
    feedback_id   BIGSERIAL PRIMARY KEY,
    specialist_id     BIGINT NOT NULL REFERENCES specialist_360.identity(specialist_id) ON DELETE CASCADE,
    trainer_id    BIGINT REFERENCES specialist_360.identity(specialist_id) ON DELETE SET NULL,  -- trainer's specialist_id (v1.2)
    course_name   TEXT NOT NULL,
    assigned_at   TIMESTAMPTZ NOT NULL,                  -- assignment wave key
    rating        INT CHECK (rating BETWEEN 1 AND 5),
    feedback_text TEXT,
    submitted_at  TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

-- ===========================================================================
-- TrainingAcademy.trainer_registry — trainer profile identity/specialisation (F24; v1.2)
-- rating_aggregate / candidates_trained are DERIVED columns (computed from feedback
-- + delivery data at v1.2); seeded NULL now, never uploaded (PRD F24 ruling).
-- ===========================================================================

CREATE TABLE TrainingAcademy.trainer_registry (
    specialist_id            BIGINT PRIMARY KEY REFERENCES specialist_360.identity(specialist_id) ON DELETE CASCADE,
    name_full            TEXT NOT NULL,
    specialisation       TEXT,
    courses_facilitated  TEXT[] NOT NULL DEFAULT '{}',
    rating_aggregate     FLOAT,                          -- DERIVED at v1.2
    candidates_trained   INT                             -- DERIVED at v1.2
);

-- ===========================================================================
-- Indexes (lld.md §7 index list, verbatim)
-- ===========================================================================

CREATE INDEX idx_course_config_validity
    ON TrainingAcademy.course_config (validity_months);
CREATE INDEX idx_training_matrix_designation
    ON TrainingAcademy.training_matrix (designation_code);
CREATE INDEX idx_nudge_send_log_specialist
    ON TrainingAcademy.nudge_send_log (specialist_id, sent_at DESC);
CREATE INDEX idx_published_report_snapshot_period
    ON TrainingAcademy.published_report_snapshot (period_date DESC, report_type);

-- ===========================================================================
-- Table + sequence ownership (BIGSERIAL tables) — match mig 093 pattern.
-- The TABLE owner must be set FIRST: an owned (BIGSERIAL) sequence is linked to
-- its table's column, and Postgres refuses `ALTER SEQUENCE ... OWNER` while the
-- owning table has a different owner ("cannot change owner of sequence ... linked
-- to table"). mig 093 sets ALTER TABLE then ALTER SEQUENCE; 148 originally set
-- only the sequence, which fails. Changing the table owner also cascades to its
-- owned sequence, so the ALTER SEQUENCE lines are belt-and-suspenders (idempotent).
-- ===========================================================================

ALTER TABLE    TrainingAcademy.nudge_send_log                        OWNER TO voc_academy;
ALTER SEQUENCE TrainingAcademy.nudge_send_log_nudge_id_seq           OWNER TO voc_academy;
ALTER TABLE    TrainingAcademy.published_report_snapshot             OWNER TO voc_academy;
ALTER SEQUENCE TrainingAcademy.published_report_snapshot_snapshot_id_seq OWNER TO voc_academy;
ALTER TABLE    TrainingAcademy.trainer_feedback                      OWNER TO voc_academy;
ALTER SEQUENCE TrainingAcademy.trainer_feedback_feedback_id_seq      OWNER TO voc_academy;

-- ===========================================================================
-- GRANTs — single-writer canon (writer = voc_academy; readers = voc_* fan-out)
-- ===========================================================================

GRANT USAGE ON SCHEMA TrainingAcademy TO voc_academy;
GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA TrainingAcademy TO voc_academy;
GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA TrainingAcademy TO voc_academy;

-- Reader fan-out (every voc_* role gets SELECT; mirrors mig 060 reader list +
-- the lld.md §7 grant: voc_specialist_360, voc_email_dispatch, voc_orchestrator
-- are the cross-module consumers explicitly named in lld.md §7 / Mig 150).
GRANT USAGE ON SCHEMA TrainingAcademy TO
    voc_orchestrator, voc_llm_extract, voc_case_summary, voc_specialist_sync,
    voc_sheet_sync, voc_freshdesk_webhook, voc_pattern_detect, voc_stt_worker,
    voc_cdr_import, voc_email_dispatch, voc_coc_catalog, voc_hub_org,
    voc_request_journey, voc_penalty, voc_roster, voc_nps, voc_specialist_360,
    voc_customer_360;

GRANT SELECT ON ALL TABLES IN SCHEMA TrainingAcademy TO
    voc_orchestrator, voc_llm_extract, voc_case_summary, voc_specialist_sync,
    voc_sheet_sync, voc_freshdesk_webhook, voc_pattern_detect, voc_stt_worker,
    voc_cdr_import, voc_email_dispatch, voc_coc_catalog, voc_hub_org,
    voc_request_journey, voc_penalty, voc_roster, voc_nps, voc_specialist_360,
    voc_customer_360;

ALTER DEFAULT PRIVILEGES FOR ROLE voc_academy IN SCHEMA TrainingAcademy
    GRANT SELECT ON TABLES TO
        voc_orchestrator, voc_llm_extract, voc_case_summary, voc_specialist_sync,
        voc_sheet_sync, voc_freshdesk_webhook, voc_pattern_detect, voc_stt_worker,
        voc_cdr_import, voc_email_dispatch, voc_coc_catalog, voc_hub_org,
        voc_request_journey, voc_penalty, voc_roster, voc_nps, voc_specialist_360,
        voc_customer_360;

REVOKE ALL ON SCHEMA TrainingAcademy       FROM PUBLIC;
REVOKE ALL ON ALL TABLES IN SCHEMA TrainingAcademy FROM PUBLIC;

-- ===========================================================================
-- Idempotent config seed — mirror of data/TrainingAcademy-config/*.yaml/.csv (lld.md §9)
-- Files remain runtime-authoritative; this seed lets pure-SQL joins resolve
-- without a Python boot. ON CONFLICT DO NOTHING ⇒ re-runnable.
-- ===========================================================================

INSERT INTO TrainingAcademy.course_config
    (course_name, validity_months, completion_window_days, onboarding_window_days, role_mandatory, dept_mandatory)
VALUES
    ('Painless Prick',        6,    30, NULL, ARRAY[TRUE,  FALSE, TRUE],  ARRAY['OP', 'Lab']),
    ('Bloodborne Basics',     12,   60, 7,    ARRAY[TRUE,  TRUE,  TRUE],  ARRAY[]::TEXT[]),
    ('Soft Skills for Ops',   NULL, 90, NULL, ARRAY[FALSE, FALSE, FALSE], ARRAY[]::TEXT[])
ON CONFLICT (course_name) DO NOTHING;

INSERT INTO TrainingAcademy.training_matrix (designation_code, course_name, mandatory) VALUES
    ('Trainer',   'Painless Prick',      TRUE),
    ('Trainer',   'Bloodborne Basics',   TRUE),
    ('Onboarder', 'Bloodborne Basics',   TRUE),
    ('Clinician', 'Soft Skills for Ops', FALSE)
ON CONFLICT (designation_code, course_name) DO NOTHING;

INSERT INTO TrainingAcademy.learner_exclusion_list (employee_code, reason) VALUES
    ('ext-vendor@lms.example.org', 'vendor_account'),
    ('ext-test-001',      'test_account'),
    ('contractor-xyz',    'external_trainer')
ON CONFLICT (employee_code) DO NOTHING;

-- ===========================================================================
-- Self-record
-- ===========================================================================

INSERT INTO migrations.applied(name)
    VALUES ('148_academy_schema_and_config_seed')
    ON CONFLICT DO NOTHING;

COMMIT;
