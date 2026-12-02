-- 135_vpp_painful_per_1000_30d.sql
-- specialist.vpp_painful_per_1000_30d — same shape as 036/037, 30-day rolling window.
--
-- Added 2026-06-23: the VPP Concentration analysis page needs the 30d-vs-60d
-- trajectory to classify each FieldSpecialist as WORSENING (30d rate > 60d rate) vs
-- IMPROVING. The 30d window was in the original 036 design intent, dropped, now
-- revived for the concentration surface + per-window profile chips.
--
-- Schema mirrors 037 exactly; column suffix "_30d". Sole writer:
-- src/workers/vpp_painful_per_1000_sync.py --window 30d (canonical query now
-- via src/lib/wbr_queries.painful_draws_by_specialist — transaction_logs→TASKS draws
-- + SCORECARD worst-3 painful, the SAME query the WBR sheet uses; see
-- memory/feedback_specialist360_vpp_must_match_wbr.md).

DROP TABLE IF EXISTS specialist.vpp_painful_per_1000_30d;

CREATE TABLE specialist.vpp_painful_per_1000_30d (
    specialist_id               BIGINT  PRIMARY KEY
                            REFERENCES specialist.master(specialist_id),
    painful_count_30d       INT     NOT NULL DEFAULT 0,
    orders_completed_30d    INT     NOT NULL DEFAULT 0,
    vpp_painful_per_1000_30d NUMERIC(10, 3)
        GENERATED ALWAYS AS (
            CASE
                WHEN orders_completed_30d > 0
                THEN (painful_count_30d::NUMERIC / orders_completed_30d) * 1000
                ELSE NULL
            END
        ) STORED,
    refreshed_at            TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_vpp_painful_per_1000_30d_metric
    ON specialist.vpp_painful_per_1000_30d (vpp_painful_per_1000_30d DESC NULLS LAST)
    WHERE vpp_painful_per_1000_30d IS NOT NULL;

CREATE INDEX IF NOT EXISTS idx_vpp_painful_per_1000_30d_freshness
    ON specialist.vpp_painful_per_1000_30d (refreshed_at);

GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE specialist.vpp_painful_per_1000_30d
    TO voc_orchestrator;

-- V-gate: row per FieldSpecialist with ≥1 completed draw in last 30d. Expect ≤ 90d count.
-- V-gate: specialist 3005 (Gaurav) 30d ≈ 92 (all 12 painful fell in last 30d / 130 draws).
-- V-gate: test accounts (name ILIKE %test%/%dummy%) absent (worker --exclude-tests).
-- G-guard: staleness alarm — refreshed_at within 26h (same SLA as 036).

INSERT INTO migrations.applied(name)
VALUES ('135_vpp_painful_per_1000_30d') ON CONFLICT DO NOTHING;
