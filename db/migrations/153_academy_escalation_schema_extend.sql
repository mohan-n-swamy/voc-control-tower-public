-- 153_academy_escalation_schema_extend.sql
-- 2026-07-18  TrainingAcademy (spec 069) — nudge_send_log extension for F35 escalation worker
--
-- Extends TrainingAcademy.nudge_send_log with escalation state machine columns:
--   - escalation_level    TEXT — NULL=primary nudge, 'manager'|'dept_head'=escalation
--   - recipient_email     TEXT — email address of escalation recipient (manager/dept_head)
--
-- These columns allow the F35 escalation_worker to:
--   1. Read primary nudges (escalation_level IS NULL)
--   2. Append escalation rows (escalation_level = 'manager'|'dept_head')
--   3. Check idempotency (recent escalation for same learner + level)
--
-- Rollback: 153_academy_escalation_schema_extend.down.sql
-- ---------------------------------------------------------------------------

BEGIN;

-- ===========================================================================
-- Add columns to TrainingAcademy.nudge_send_log
-- ===========================================================================

ALTER TABLE TrainingAcademy.nudge_send_log
ADD COLUMN IF NOT EXISTS escalation_level TEXT CHECK (escalation_level IN ('manager', 'dept_head')),
ADD COLUMN IF NOT EXISTS recipient_email  TEXT;

-- ===========================================================================
-- Comment for clarity
-- ===========================================================================

COMMENT ON COLUMN TrainingAcademy.nudge_send_log.escalation_level IS
  'NULL = primary nudge, ''manager'' | ''dept_head'' = escalation level (F35)';

COMMENT ON COLUMN TrainingAcademy.nudge_send_log.recipient_email IS
  'Email address of escalation recipient (manager or dept_head); NULL for primary nudges';

-- ===========================================================================
-- Commit
-- ===========================================================================

INSERT INTO migrations.applied(name)
VALUES ('153_academy_escalation_schema_extend')
    ON CONFLICT DO NOTHING;

COMMIT;
