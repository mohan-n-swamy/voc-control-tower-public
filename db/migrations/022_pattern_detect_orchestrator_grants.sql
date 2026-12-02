-- 022_pattern_detect_orchestrator_grants.sql
--
-- Durable form of the live grant needed by pattern_detect worker (Phase 1
-- implementation, commit 6e5a3f3). LLD §11 designs voc_pattern_detect as the
-- sole writer on pattern.*, but in current production all workers run via the
-- voc-ct-voc-orchestrator container which uses the voc_orchestrator role for
-- ALL DB writes (single DATABASE_URL per container).
--
-- Migration 010 already grants USAGE on schema pattern to voc_orchestrator
-- (read access). This adds INSERT/UPDATE on the two tables the worker writes:
--   pattern.detection_run — INSERT (status='running' / 'skipped_placeholder')
--                           UPDATE (finished_at, status, counts)
--   pattern.alert         — INSERT ON CONFLICT DO NOTHING
--
-- Future role-separation work (per LLD §11): switch the worker container to a
-- dedicated voc_pattern_detect DSN. Tracked in docs/plans/role-separation.md
-- (not yet authored). Until then, this grant unblocks the worker.
--
-- Idempotent: GRANT is a no-op if already granted. Sequence USAGE required for
-- BIGSERIAL run_id/alert_id auto-increment.
--
-- Also restores pattern.alert if missing — VPS state on 2026-05-12 had only
-- pattern.detection_run (migration 005 partial apply / pre-alert-table era).

CREATE TABLE IF NOT EXISTS pattern.alert (
    alert_id        BIGSERIAL PRIMARY KEY,
    rule_id         TEXT NOT NULL,
    target_type     TEXT NOT NULL,                      -- 'specialist' / 'hub' / 'lab'
    target_id       BIGINT NOT NULL,
    fired_at        TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    -- Generated DATE column for UNIQUE-on-day dedup.
    -- ((fired_at)::date) is NOT IMMUTABLE (depends on session TZ); using a
    -- STORED generated column with AT TIME ZONE 'UTC' sidesteps this and
    -- makes the UNIQUE constraint trivially indexable by column name.
    fired_on        DATE GENERATED ALWAYS AS (((fired_at AT TIME ZONE 'UTC'))::date) STORED,
    severity        TEXT NOT NULL,
    summary         TEXT,
    payload         JSONB DEFAULT '{}'::jsonb,
    case_id         BIGINT,
    acted_on        BOOLEAN DEFAULT FALSE,
    inserted_at     TIMESTAMPTZ DEFAULT NOW()
);
CREATE UNIQUE INDEX IF NOT EXISTS pattern_alert_daily_uq
    ON pattern.alert (rule_id, target_type, target_id, fired_on);
CREATE INDEX IF NOT EXISTS idx_alert_target ON pattern.alert(target_type, target_id, fired_at DESC);
CREATE INDEX IF NOT EXISTS idx_alert_unacted ON pattern.alert(acted_on) WHERE acted_on = FALSE;

GRANT SELECT, INSERT, UPDATE ON pattern.detection_run TO voc_orchestrator;
GRANT SELECT, INSERT, UPDATE ON pattern.alert         TO voc_orchestrator;
GRANT USAGE ON SEQUENCE pattern.detection_run_run_id_seq   TO voc_orchestrator;
GRANT USAGE ON SEQUENCE pattern.alert_alert_id_seq         TO voc_orchestrator;

-- Sanity check
DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM information_schema.role_table_grants
        WHERE grantee = 'voc_orchestrator'
          AND table_schema = 'pattern'
          AND table_name = 'detection_run'
          AND privilege_type = 'INSERT'
    ) THEN
        RAISE WARNING '022: voc_orchestrator does NOT have INSERT on pattern.detection_run after this migration — investigate.';
    ELSE
        RAISE NOTICE '022: voc_orchestrator now has INSERT on pattern.detection_run';
    END IF;
END $$;

-- Record in migrations.applied (idempotency ledger)
INSERT INTO migrations.applied (name, applied_at)
VALUES ('022_pattern_detect_orchestrator_grants', NOW())
ON CONFLICT (name) DO NOTHING;
