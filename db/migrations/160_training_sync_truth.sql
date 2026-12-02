-- 160_training_sync_truth.sql
-- Exact completion telemetry for Mple module-detail sync runs.
--
-- `training.sync_run` originally persisted only attempted users, row writes,
-- and a coarse error count.  That could not distinguish a full daily sweep
-- from a successful sample run or a sweep containing 404s.  TrainingAcademy freshness
-- must advance only after every expected user completed a full sweep.

BEGIN;

ALTER TABLE training.sync_run
    ADD COLUMN IF NOT EXISTS run_scope TEXT,
    ADD COLUMN IF NOT EXISTS users_expected INT,
    ADD COLUMN IF NOT EXISTS users_succeeded INT,
    ADD COLUMN IF NOT EXISTS users_not_found INT;

ALTER TABLE training.sync_run
    DROP CONSTRAINT IF EXISTS training_sync_run_scope_check;

ALTER TABLE training.sync_run
    ADD CONSTRAINT training_sync_run_scope_check
    CHECK (run_scope IN ('full', 'sample') OR run_scope IS NULL);

ALTER TABLE training.sync_run
    DROP CONSTRAINT IF EXISTS training_sync_run_counts_check;

ALTER TABLE training.sync_run
    ADD CONSTRAINT training_sync_run_counts_check
    CHECK (
        (users_expected IS NULL OR users_expected >= 0)
        AND (users_succeeded IS NULL OR users_succeeded >= 0)
        AND (users_not_found IS NULL OR users_not_found >= 0)
        AND (
            users_expected IS NULL
            OR users_succeeded IS NULL
            OR users_succeeded <= users_expected
        )
    );

COMMENT ON COLUMN training.sync_run.run_scope IS
    'full for the complete daily module-detail universe; sample for bounded manual probes.';
COMMENT ON COLUMN training.sync_run.users_expected IS
    'Number of users the run must successfully process before freshness may advance.';
COMMENT ON COLUMN training.sync_run.users_succeeded IS
    'Successful HTTP payloads, including valid empty-training payloads.';
COMMENT ON COLUMN training.sync_run.users_not_found IS
    'Per-user upstream 404s; persisted separately so a nominal exit 0 cannot look complete.';

INSERT INTO migrations.applied(name)
VALUES ('160_training_sync_truth')
ON CONFLICT DO NOTHING;

COMMIT;
