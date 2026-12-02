-- 134_multi_prick_morethantwo_only.down.sql — revert to mig 058/059 broad def.
BEGIN;

DROP INDEX IF EXISTS nps.idx_response_multi_prick_specialist;
DROP INDEX IF EXISTS nps.idx_response_multi_prick_bad_nps;
ALTER TABLE nps.response DROP COLUMN IF EXISTS is_multi_prick;
ALTER TABLE nps.response
    ADD COLUMN is_multi_prick BOOLEAN
        GENERATED ALWAYS AS (prick_count IN ('Two', 'MoreThanTwo')) STORED;
CREATE INDEX IF NOT EXISTS idx_response_multi_prick_specialist
    ON nps.response (specialist_id, completed_at DESC) WHERE is_multi_prick = TRUE;
CREATE INDEX IF NOT EXISTS idx_response_multi_prick_bad_nps
    ON nps.response (completed_at DESC) WHERE is_multi_prick = TRUE AND is_bad_nps = TRUE;

DROP INDEX IF EXISTS nps.idx_callback_queue_multi_prick;
ALTER TABLE nps.callback_queue DROP COLUMN IF EXISTS is_multi_prick;
ALTER TABLE nps.callback_queue
    ADD COLUMN is_multi_prick BOOLEAN
        GENERATED ALWAYS AS (prick_count IN ('Two', 'MoreThanTwo')) STORED;
CREATE INDEX IF NOT EXISTS idx_callback_queue_multi_prick
    ON nps.callback_queue (scheduled_at DESC) WHERE is_multi_prick = TRUE;

DELETE FROM migrations.applied WHERE name = '134_multi_prick_morethantwo_only';
COMMIT;
