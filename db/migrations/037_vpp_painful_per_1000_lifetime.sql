-- 037_vpp_painful_per_1000_lifetime.sql
-- specialist.vpp_painful_per_1000_lifetime — same shape as 036, no date filter.
--
-- Mohan 2026-05-12 19:12: extend the VPP painful metric to a lifetime window
-- alongside the 90d table (036). The 30d option from the original design is
-- dropped — only 90d (rolling) and lifetime (all-time) are surfaced.
--
-- Schema mirrors 036 exactly. Only the column names lose the "_90d" suffix
-- in favour of "_lifetime" so callers can disambiguate.
--
-- Sole writer: src/workers/vpp_painful_per_1000_sync.py --window lifetime
-- Sole reader: src/services/specialist_360_api/routes/specialist.py
--   Surfaced on GET /v1/specialist/{id} as SpecialistProfile.vpp_painful_per_1000_lifetime.
--
-- Worker runs BOTH windows under the same systemd timer (nightly 22:40 UTC):
--   1) --window 90d        → specialist.vpp_painful_per_1000_90d (036)
--   2) --window lifetime   → specialist.vpp_painful_per_1000_lifetime (037)
-- Same Snowflake source (GOLD.LOGISTICS.SPECIALIST_SCORECARD); the lifetime query
-- drops the SCHEDULED_AT > NOW() - 90d clause.
--
-- Test-account exclusion (Mohan 2026-05-12 19:12): worker pre-fetches
-- test specialist_ids from specialist.master (name_canonical ILIKE '%test%' OR
-- ILIKE '%dummy%') and skips them before upsert — applies to BOTH tables.

DROP TABLE IF EXISTS specialist.vpp_painful_per_1000_lifetime;

CREATE TABLE specialist.vpp_painful_per_1000_lifetime (
    specialist_id                     BIGINT  PRIMARY KEY
                                  REFERENCES specialist.master(specialist_id),
    painful_count_lifetime        INT     NOT NULL DEFAULT 0,
    orders_completed_lifetime     INT     NOT NULL DEFAULT 0,
    vpp_painful_per_1000_lifetime NUMERIC(10, 3)
        GENERATED ALWAYS AS (
            CASE
                WHEN orders_completed_lifetime > 0
                THEN (painful_count_lifetime::NUMERIC / orders_completed_lifetime) * 1000
                ELSE NULL
            END
        ) STORED,
    refreshed_at                  TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

-- Index for sort/filter on the lifetime metric (leaderboard "worst N all-time").
CREATE INDEX IF NOT EXISTS idx_vpp_painful_per_1000_lifetime_metric
    ON specialist.vpp_painful_per_1000_lifetime (vpp_painful_per_1000_lifetime DESC NULLS LAST)
    WHERE vpp_painful_per_1000_lifetime IS NOT NULL;

-- Index for staleness alarm (G-guard — alarm when refreshed_at < NOW() - 26h).
CREATE INDEX IF NOT EXISTS idx_vpp_painful_per_1000_lifetime_freshness
    ON specialist.vpp_painful_per_1000_lifetime (refreshed_at);

-- DML grant for voc_orchestrator (worker writer + API reader). DELETE is
-- required so the worker can idempotently purge stale test rows that landed
-- before --exclude-tests existed.
GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE specialist.vpp_painful_per_1000_lifetime
    TO voc_orchestrator;

-- V-gate: SELECT COUNT(*) FROM specialist.vpp_painful_per_1000_lifetime →
--   one row per FieldSpecialist that has EVER had a completed scorecard row.
--   Expect ≥ row count of vpp_painful_per_1000_90d (lifetime ⊇ 90d).
-- V-gate: Test accounts (TestAccountA 9901, TestAccountB 9902) must NOT appear.
-- G-guard: staleness alarm — same 26h SLA as 036.

INSERT INTO migrations.applied(name)
VALUES ('037_vpp_painful_per_1000_lifetime') ON CONFLICT DO NOTHING;
