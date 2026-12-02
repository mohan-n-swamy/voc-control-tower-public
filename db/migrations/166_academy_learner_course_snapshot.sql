-- 166_academy_learner_course_snapshot.sql
-- 2026-07-19  TrainingAcademy 504 durable fix — precomputed per-learner-course snapshot
--
-- GET /v1/TrainingAcademy/followups and /v1/TrainingAcademy/capability reconciled every active
-- learner × course wave × curriculum module at READ time (the 504 incident).
-- Incident-review fix: precompute the reconciliation once per successful full
-- module sync; the endpoints read this table with a plain indexed course
-- predicate instead of re-running the wave × curriculum expansion per request.
--
-- Grain: ONE ROW PER (employee_code, training_name, assigned_at) — the current
-- assignment wave per learner × course, exactly the wave the old live SQL
-- collapsed to with DISTINCT ON (employee_code, training_name) ... assigned_at
-- DESC. Rebuilt wholesale (DELETE + INSERT SELECT) inside the mple_module_sync
-- finalize transaction by src/workers/academy_snapshot_refresh.py, so
-- synced_at always equals the last-successful-full-sync watermark that the API
-- already reports as last_synced_at.
--
-- Column provenance (identical expressions to the pre-snapshot endpoint SQL):
--   counts / avg / completed_at / has_activity — the shared waves-rollup
--     aggregate over current-curriculum reconciled events;
--   ladder_level — LADDER_CASE_SQL over those counts (LOCKED five-rung ladder);
--   due_date / is_mandatory — followups' levels-CASE over course_config +
--     training_matrix, frozen at refresh (config only changes via migrations;
--     a config migration must be followed by a manual snapshot refresh);
--   department / designation / location / manager + exact flags —
--     training.assignment_department_attribution_v (mig 154), verbatim;
--   validity (expires_at / validity_state) is deliberately NOT stored: it is a
--     cheap live computation from completed_at + course_config.validity_months
--     so validity config changes stay retroactive (ladder_service doctrine).
--
-- Grants: single-writer canon. voc_training (the module-sync role) rebuilds
-- the table and therefore also needs SELECT on the TrainingAcademy config/exclusion
-- tables the rebuild reads — no TrainingAcademy grant to voc_training existed before
-- this migration (the mig 148 reader fan-out predates the sync-side read).
-- voc_academy keeps privilege-group DML; the mig 148 reader fan-out (incl.
-- voc_orchestrator, the academy_api login) gets SELECT.
--
-- Rollback: 166_academy_learner_course_snapshot.down.sql
-- ----------------------------------------------------------------------------

BEGIN;

CREATE TABLE TrainingAcademy.learner_course_snapshot (
    employee_code                  TEXT NOT NULL,
    mple_user_id                   TEXT NOT NULL,
    learner_name                   TEXT,                     -- registry name at refresh; nullable like training.user_registry.name
    training_name                  TEXT NOT NULL,
    assigned_at                    TIMESTAMPTZ NOT NULL,     -- assignment wave key
    content_total                  INT NOT NULL,
    content_completed              INT NOT NULL,
    total_assessments              INT NOT NULL,
    assessments_completed          INT NOT NULL,
    certified_count                INT NOT NULL,
    distinction_count              INT NOT NULL,
    has_activity                   BOOLEAN NOT NULL,
    avg_assessment_score           NUMERIC,                  -- NULL when the course has no scored assessments
    completed_at                   TIMESTAMPTZ,              -- last module completion in the wave; NULL = nothing done
    ladder_level                   TEXT NOT NULL,            -- LADDER_CASE_SQL verdict
    due_date                       DATE,                     -- NULL when the course has no due-window config
    is_mandatory                   BOOLEAN NOT NULL,
    department                     TEXT,
    designation                    TEXT,
    location                       TEXT,
    manager_email_at_assignment    TEXT,
    department_attribution_exact   BOOLEAN NOT NULL,
    designation_attribution_exact  BOOLEAN NOT NULL,
    location_attribution_exact     BOOLEAN NOT NULL,
    manager_attribution_exact      BOOLEAN NOT NULL,
    synced_at                      TIMESTAMPTZ NOT NULL,     -- = last successful full module-sync watermark
    PRIMARY KEY (employee_code, training_name, assigned_at)
);

-- Course-first reads: capability filters (training_name, ladder rank),
-- followups filters (training_name) + ladder IN ('Assigned','Audited').
CREATE INDEX idx_learner_course_snapshot_course_level
    ON TrainingAcademy.learner_course_snapshot (training_name, ladder_level);

-- Manager-scoped reads (followups group_by=manager; future manager_pivot).
CREATE INDEX idx_learner_course_snapshot_manager
    ON TrainingAcademy.learner_course_snapshot (manager_email_at_assignment);

COMMENT ON TABLE TrainingAcademy.learner_course_snapshot IS
    'Precomputed per-(learner, course, current assignment wave) reconciliation '
    'for followups/capability (504 durable fix). Rebuilt DELETE+INSERT inside '
    'the mple_module_sync finalize transaction; synced_at = sync watermark.';

-- ===========================================================================
-- GRANTs — single-writer canon (writer = voc_training via sync finalize hook)
-- ===========================================================================

GRANT SELECT, INSERT, UPDATE, DELETE ON TrainingAcademy.learner_course_snapshot TO voc_academy;

-- Reader fan-out (mirrors mig 148 list; voc_orchestrator is the academy_api login).
GRANT SELECT ON TrainingAcademy.learner_course_snapshot TO
    voc_orchestrator, voc_llm_extract, voc_case_summary, voc_specialist_sync,
    voc_sheet_sync, voc_freshdesk_webhook, voc_pattern_detect, voc_stt_worker,
    voc_cdr_import, voc_email_dispatch, voc_coc_catalog, voc_hub_org,
    voc_request_journey, voc_penalty, voc_roster, voc_nps, voc_specialist_360,
    voc_customer_360;

-- Sync-side writer + the config/exclusion reads the rebuild performs.
GRANT USAGE ON SCHEMA TrainingAcademy TO voc_training;
GRANT SELECT ON TrainingAcademy.course_config,
                TrainingAcademy.training_matrix,
                TrainingAcademy.learner_exclusion_list
    TO voc_training;
GRANT SELECT, INSERT, DELETE ON TrainingAcademy.learner_course_snapshot TO voc_training;

-- ===========================================================================
-- Self-record
-- ===========================================================================

INSERT INTO migrations.applied(name)
VALUES ('166_academy_learner_course_snapshot')
    ON CONFLICT DO NOTHING;

COMMIT;
