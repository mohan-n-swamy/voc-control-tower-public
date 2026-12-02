-- 059_callback_queue_multi_prick.sql
-- 2026-05-13  Workbench trigger extension — multi-prick → callback_queue
--
-- Adds prick_count + is_multi_prick to nps.callback_queue so the
-- nps_callback worker can flag multi-prick events (SPECIALIST_PRICK_COUNT
-- IN 'Two' / 'MoreThanTwo') as trigger universe.
--
-- Trigger universe baseline (90d, mig 058):
--   multi_prick + bad_nps combo:  86 cases · 74 distinct specialist · ~1/day
--   multi_prick + painful combo:  108 cases (overlap with bad_nps subset)
--
-- Single-writer canon: nps.callback_queue is multi-writer legacy (voc_orchestrator
-- + voc_stt_worker + nps_callback worker write); will be claimed by M16
-- voc_complaints. This mig is additive-only — no GRANT shuffle.
--
-- Spec: docs/plans/nps-spec.md (M8) + commit 5113aca (mig 058 baseline)
-- ----------------------------------------------------------------------------

BEGIN;

ALTER TABLE nps.callback_queue
    ADD COLUMN IF NOT EXISTS prick_count TEXT;

ALTER TABLE nps.callback_queue
    ADD COLUMN IF NOT EXISTS is_multi_prick BOOLEAN
        GENERATED ALWAYS AS (prick_count IN ('Two','MoreThanTwo')) STORED;

CREATE INDEX IF NOT EXISTS idx_callback_queue_multi_prick
    ON nps.callback_queue (scheduled_at DESC)
    WHERE is_multi_prick = TRUE;

COMMENT ON COLUMN nps.callback_queue.prick_count IS
    'Mirror of SPECIALIST_FEEDBACK_RESPONSES.SPECIALIST_PRICK_COUNT at trigger time. NULL = not pulled.';
COMMENT ON COLUMN nps.callback_queue.is_multi_prick IS
    'True if prick_count in (Two, MoreThanTwo). Workbench trigger universe.';

INSERT INTO migrations.applied(name) VALUES ('059_callback_queue_multi_prick') ON CONFLICT DO NOTHING;

COMMIT;
