-- 036_vpp_painful_per_1000.sql
-- specialist.vpp_painful_per_1000_90d — safety metric per FieldSpecialist, rolling 90 days.
--
-- Definition locked Mohan 2026-05-12 18:43:
--     painful_per_1000 =
--       ( count(VPP responses where vpp_text in {HurtsWorst, HurtsWholeLot, HurtsEvenMore})
--       / count(orders completed)
--       ) * 1000
--
-- "Painful" = inverted scores 1+2+3 (the most painful tier of the 5-level scale).
-- Denominator is TOTAL ORDERS COMPLETED (TASK_STATUS=3) — not just those with a
-- VPP response. Per-1000 normalises across FieldSpecialist with different draw volumes.
--
-- WHY A TABLE (not a materialized view):
--   numerator + denominator come from DIFFERENT systems:
--     painful_count       — local nps.callback_queue.vpp_text (already ingested)
--     orders_completed_90d — Snowflake GOLD.LOGISTICS.SPECIALIST_SCORECARD live count
--   specialist.scorecard local mirror is currently empty (no scorecard-sync worker yet
--   as of 2026-05-12), so a Postgres mat view based on specialist.scorecard would
--   silently produce zero rows for the denominator. A table written by a dedicated
--   worker (vpp_painful_per_1000_sync) makes the dependency on Snowflake explicit.
--
-- Sole writer: src/workers/vpp_painful_per_1000_sync.py
--   Schedule: nightly 22:40 UTC (= 04:10 IST), between orders-sync (04:00) and
--   mat-view refresh (04:35). Both numerator and denominator come from Snowflake
--   in ONE batched GROUP BY SPECIALIST_ID query — single source of truth (avoids
--   the local/SF mismatch that would arise from splitting the metric across
--   nps.callback_queue and the Snowflake live count).
--
-- Sole reader: src/services/specialist_360_api/routes/specialist.py
--   Surfaced on GET /v1/specialist/{id} as SpecialistProfile.vpp_painful_per_1000_90d.
--   Future readers (hub leaderboard, weekly digest) consume the same column.
--
-- Type alignment (verified against 002_specialist_schema.sql):
--   specialist_id = BIGINT (002 line 12, PK of specialist.master)
--
-- NULL semantics:
--   orders_completed_90d = 0 → vpp_painful_per_1000_90d IS NULL (cannot divide).
--   API layer must treat NULL as "no draw activity in the last 90 days" not
--   "perfectly safe". Surface as "—" or "no recent draws" on UI.

DROP TABLE IF EXISTS specialist.vpp_painful_per_1000_90d;

CREATE TABLE specialist.vpp_painful_per_1000_90d (
    specialist_id               BIGINT  PRIMARY KEY
                            REFERENCES specialist.master(specialist_id),
    painful_count_90d       INT     NOT NULL DEFAULT 0,
    orders_completed_90d    INT     NOT NULL DEFAULT 0,
    -- Generated column: NULL when denominator is 0 (no recent draws);
    -- otherwise (painful / orders) * 1000 as a float rate per 1000.
    -- STORED so it survives reads without recomputation; refreshed_at lets
    -- callers tell whether the rate is stale (worker last ran > 26h ago).
    vpp_painful_per_1000_90d NUMERIC(10, 3)
        GENERATED ALWAYS AS (
            CASE
                WHEN orders_completed_90d > 0
                THEN (painful_count_90d::NUMERIC / orders_completed_90d) * 1000
                ELSE NULL
            END
        ) STORED,
    refreshed_at            TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

-- Index for sort/filter on the metric (e.g. hub leaderboard "worst N FieldSpecialist").
CREATE INDEX IF NOT EXISTS idx_vpp_painful_per_1000_90d_metric
    ON specialist.vpp_painful_per_1000_90d (vpp_painful_per_1000_90d DESC NULLS LAST)
    WHERE vpp_painful_per_1000_90d IS NOT NULL;

-- Index for staleness alarm (G-guard — alarm when refreshed_at < NOW() - 26h).
CREATE INDEX IF NOT EXISTS idx_vpp_painful_per_1000_90d_freshness
    ON specialist.vpp_painful_per_1000_90d (refreshed_at);

-- DML grant for voc_orchestrator (worker writer + API reader).
-- Schema-default ACLs in specialist schema do NOT cascade to tables created
-- after the role was granted USAGE — explicit GRANT required for the new
-- table (verified on VPS 2026-05-12: worker hit InsufficientPrivilege
-- without this grant). Both the API service and the worker run as this role
-- (single Postgres role per service per LLD §3.4).
GRANT SELECT, INSERT, UPDATE ON TABLE specialist.vpp_painful_per_1000_90d
    TO voc_orchestrator;

-- V-gate: SELECT COUNT(*) FROM specialist.vpp_painful_per_1000_90d
--   → row per active FieldSpecialist with ≥1 completed scorecard row in last 90d.
--   Expect 400-700 rows after first worker run (similar shape to distribution_90d).
-- V-gate: every row with painful_count_90d > 0 must have a non-NULL
--   vpp_painful_per_1000_90d (the generated column).
-- V-gate: SELECT MIN(refreshed_at), MAX(refreshed_at) FROM
--   specialist.vpp_painful_per_1000_90d → range within last 26h after nightly sync.
-- G-guard: staleness alarm — if MAX(refreshed_at) < NOW() - INTERVAL '26 hours'
--   the worker is failing silently; trigger email-on-error.

INSERT INTO migrations.applied(name)
VALUES ('036_vpp_painful_per_1000') ON CONFLICT DO NOTHING;
