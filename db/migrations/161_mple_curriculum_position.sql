-- 161_mple_curriculum_position.sql
-- Capture the only positional identity supplied by Mple: modules[] array order.
--
-- Live probe 2026-07-19: raw module objects expose moduleName, type,
-- completed, assignedAt, completedAt and optional score/maxScore/attempts.
-- No module id or explicit position exists.  The enclosing JSON array is
-- ordered, so the sync worker records a 1-based position without modifying
-- raw_payload.  Historic rows remain NULL until a successful source refresh.

BEGIN;

ALTER TABLE training.mple_module_event
    ADD COLUMN IF NOT EXISTS module_position INT,
    ADD COLUMN IF NOT EXISTS is_current_curriculum BOOLEAN NOT NULL DEFAULT TRUE;

ALTER TABLE training.mple_module_event
    DROP CONSTRAINT IF EXISTS mple_module_event_module_position_check;

ALTER TABLE training.mple_module_event
    ADD CONSTRAINT mple_module_event_module_position_check
    CHECK (module_position IS NULL OR module_position >= 1);

ALTER TABLE training.mple_module_event
    ADD COLUMN IF NOT EXISTS module_identity TEXT
    GENERATED ALWAYS AS (
        CASE
            WHEN module_position IS NOT NULL THEN 'position:' || module_position::text
            ELSE 'name:' || module_name
        END
    ) STORED;

-- Drop the migration-093 unique constraint without depending on PostgreSQL's
-- truncated auto-generated name.
DO $$
DECLARE
    old_constraint TEXT;
BEGIN
    SELECT con.conname
      INTO old_constraint
      FROM pg_constraint con
     WHERE con.conrelid = 'training.mple_module_event'::regclass
       AND con.contype = 'u'
       AND pg_get_constraintdef(con.oid) =
           'UNIQUE (mple_user_id, training_name, module_name, assigned_at)'
     LIMIT 1;

    IF old_constraint IS NOT NULL THEN
        EXECUTE format(
            'ALTER TABLE training.mple_module_event DROP CONSTRAINT %I',
            old_constraint
        );
    END IF;
END
$$;

ALTER TABLE training.mple_module_event
    DROP CONSTRAINT IF EXISTS uq_mple_module_event_curriculum_identity;

ALTER TABLE training.mple_module_event
    ADD CONSTRAINT uq_mple_module_event_curriculum_identity
    UNIQUE (mple_user_id, training_name, assigned_at, module_identity);

CREATE INDEX IF NOT EXISTS idx_mme_current_curriculum
    ON training.mple_module_event (
        training_name,
        training_published_at DESC,
        module_identity
    )
    WHERE is_current_curriculum = TRUE;

-- One canonical read contract for every TrainingAcademy surface.  The latest
-- published course version wins; positional identities suppress legacy
-- name-fallback duplicates as soon as any refreshed positional row exists.
CREATE OR REPLACE VIEW training.current_curriculum_module_v AS
WITH latest_course_version AS (
    SELECT DISTINCT ON (training_name)
           training_name,
           training_published_at
      FROM training.mple_module_event
     WHERE is_current_curriculum = TRUE
     ORDER BY training_name,
              training_published_at DESC NULLS LAST,
              refreshed_at DESC
), version_rows AS (
    SELECT event.*
      FROM training.mple_module_event event
      JOIN latest_course_version version
        ON version.training_name = event.training_name
       AND version.training_published_at IS NOT DISTINCT FROM event.training_published_at
     WHERE event.is_current_curriculum = TRUE
), position_support AS (
    SELECT training_name,
           BOOL_OR(module_position IS NOT NULL) AS has_position
      FROM version_rows
     GROUP BY training_name
)
SELECT DISTINCT ON (rows.training_name, rows.module_identity)
       rows.training_name,
       rows.training_published_at,
       rows.module_identity,
       rows.module_position,
       rows.module_name,
       rows.module_type
  FROM version_rows rows
  JOIN position_support support USING (training_name)
 WHERE NOT support.has_position OR rows.module_position IS NOT NULL
 ORDER BY rows.training_name, rows.module_identity, rows.refreshed_at DESC;

ALTER VIEW training.current_curriculum_module_v OWNER TO voc_training;

GRANT SELECT ON training.current_curriculum_module_v TO
    voc_orchestrator, voc_llm_extract, voc_case_summary, voc_specialist_sync,
    voc_sheet_sync, voc_freshdesk_webhook, voc_pattern_detect, voc_stt_worker,
    voc_cdr_import, voc_email_dispatch, voc_coc_catalog, voc_hub_org,
    voc_request_journey, voc_penalty, voc_roster, voc_nps, voc_specialist_360,
    voc_customer_360;

REVOKE ALL ON training.current_curriculum_module_v FROM PUBLIC;

COMMENT ON COLUMN training.mple_module_event.module_position IS
    '1-based position in Mple data.trainings[].modules[]; NULL means legacy row awaiting source refresh.';
COMMENT ON COLUMN training.mple_module_event.module_identity IS
    'Position identity when captured; exact module-name fallback only for legacy rows.';
COMMENT ON COLUMN training.mple_module_event.is_current_curriculum IS
    'True only for modules present in the latest successful payload processed for this learner.';
COMMENT ON VIEW training.current_curriculum_module_v IS
    'Canonical latest published course module set; positional identity with legacy name fallback.';

INSERT INTO migrations.applied(name)
VALUES ('161_mple_curriculum_position')
ON CONFLICT DO NOTHING;

COMMIT;
