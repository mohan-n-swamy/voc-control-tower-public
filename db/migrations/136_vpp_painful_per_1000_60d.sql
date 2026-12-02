-- 136_vpp_painful_per_1000_60d.sql
-- specialist.vpp_painful_per_1000_60d — same shape as 036/037, 60-day rolling window.
--
-- Added 2026-06-23 alongside 135 (30d). The concentration page compares the 30d
-- rate to the 60d rate to determine trajectory (rising = worsening). 90d (036)
-- gives the headline absolute count; 30d/60d give the direction.
--
-- Schema mirrors 037 exactly; column suffix "_60d". Sole writer:
-- src/workers/vpp_painful_per_1000_sync.py --window 60d (canonical lib query).

DROP TABLE IF EXISTS specialist.vpp_painful_per_1000_60d;

CREATE TABLE specialist.vpp_painful_per_1000_60d (
    specialist_id               BIGINT  PRIMARY KEY
                            REFERENCES specialist.master(specialist_id),
    painful_count_60d       INT     NOT NULL DEFAULT 0,
    orders_completed_60d    INT     NOT NULL DEFAULT 0,
    vpp_painful_per_1000_60d NUMERIC(10, 3)
        GENERATED ALWAYS AS (
            CASE
                WHEN orders_completed_60d > 0
                THEN (painful_count_60d::NUMERIC / orders_completed_60d) * 1000
                ELSE NULL
            END
        ) STORED,
    refreshed_at            TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_vpp_painful_per_1000_60d_metric
    ON specialist.vpp_painful_per_1000_60d (vpp_painful_per_1000_60d DESC NULLS LAST)
    WHERE vpp_painful_per_1000_60d IS NOT NULL;

CREATE INDEX IF NOT EXISTS idx_vpp_painful_per_1000_60d_freshness
    ON specialist.vpp_painful_per_1000_60d (refreshed_at);

GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE specialist.vpp_painful_per_1000_60d
    TO voc_orchestrator;

-- V-gate: row per FieldSpecialist with ≥1 completed draw in last 60d (≥90d-count? no: ≤).
-- V-gate: specialist 3005 (Gaurav) 60d ≈ 44 (12 painful / 270 draws).
-- V-gate: test accounts absent.
-- G-guard: staleness alarm — refreshed_at within 26h.

INSERT INTO migrations.applied(name)
VALUES ('136_vpp_painful_per_1000_60d') ON CONFLICT DO NOTHING;
