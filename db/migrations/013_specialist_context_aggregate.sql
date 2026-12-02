-- 013_specialist_context_aggregate.sql
-- specialist.context_aggregate — materialised percentile/distribution context per FieldSpecialist.
--
-- Recomputed nightly by workers/specialist_context_recompute.py (03:00 IST).
-- One row per active FieldSpecialist; UPSERT on specialist_id = sub-millisecond drawer render.
-- Replaces the single specialist.AVERAGE_NPS field in extractor.specialist_360.
--
-- Design doc: docs/plans/specialist-context-percentiles.md §4
-- Doctrine call: feedback_averages_mislead.md — p25/p50/p75 + recency + extremes only.
-- FK: specialist.master exists (migration 002_specialist_schema.sql).
-- Sole writer: voc_specialist_sync (recompute worker runs under this role).
-- Window: 150 days (configurable via window_days column).

-- Schema already created by 002_specialist_schema.sql; kept here for idempotence.
CREATE SCHEMA IF NOT EXISTS specialist;

CREATE TABLE IF NOT EXISTS specialist.context_aggregate (
    specialist_id                   BIGINT PRIMARY KEY REFERENCES specialist.master(specialist_id),
    computed_at                 TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    window_days                 INT NOT NULL,                       -- e.g. 150 for "last 5 months"

    -- NPS distribution (§2 NPS distribution block)
    nps_n                       INT,                                -- count of scorecard rows in window
    nps_p25                     REAL,                               -- 25th percentile of SPECIALIST_NPS
    nps_p50                     REAL,                               -- 50th percentile of SPECIALIST_NPS
    nps_p75                     REAL,                               -- 75th percentile of SPECIALIST_NPS
    nps_count_5                 INT,                                -- count of NPS = 5
    nps_pct_5                   REAL,                               -- % of NPS = 5
    nps_count_low               INT,                                -- count of NPS ≤ 3 (detractor threshold)
    nps_pct_low                 REAL,                               -- % of NPS ≤ 3 (trigger threshold)
    nps_last_3                  JSONB,                              -- [{ts, nps}, ...] last 3 with timestamps
    nps_last_3_low_count        INT,                                -- of last 3, how many ≤ 3 (recency trend)

    -- NPS per-segment cuts (§2 "per-segment cuts" — senior-patient axis Mohan flagged)
    nps_p50_age_gte_65          REAL,                               -- median NPS where PATIENT_AGE >= 65
    nps_n_age_gte_65            INT,                                -- sample size — small N = low confidence
    nps_p50_age_lt_65           REAL,                               -- median NPS where PATIENT_AGE < 65

    -- Pain distribution (§2 pain distribution block)
    prick_count_distribution    JSONB,                              -- {One: N, Two: N, MoreThanTwo: N}
    prick_pct_more_than_two     REAL,                               -- MoreThanTwo / nps_n
    prick_pct_single            REAL,                               -- SPECIALIST_SINGLE_NEEDLE_PRICK='Yes' / nps_n
    prick_experience_distribution JSONB,                            -- {NoPain: N, HurtsALittle: N, HurtsEvenMore: N, HurtsTheMost: N}
    prick_pct_high_pain         REAL,                               -- (HurtsEvenMore + HurtsTheMost) / nps_n
    prick_last_3                JSONB,                              -- last 3 prick experiences with timestamp

    -- Latency distribution (§2 latency block)
    arrival_late_count          INT,                                -- ARRIVED_TIME > SLOT_TIME
    arrival_late_p50_min        REAL,                               -- p50 minutes-late among late tasks
    arrival_late_p75_min        REAL,                               -- p75 minutes-late
    arrival_late_p95_min        REAL,                               -- p95 minutes-late
    reschedule_count            INT,                                -- RESCHEDULE_REASON IS NOT NULL AND != ''
    tasks_in_window             INT,                                -- total scorecard rows in window

    -- Trend (§2 volume + trend block)
    nps_p50_trend_30d_vs_prior  REAL,                               -- delta: median last-30d minus prior-30d-to-150d
    pain_pct_trend_30d_vs_prior REAL,                               -- same for prick_pct_high_pain

    -- Provenance
    source_db                   TEXT,                               -- 'STAGING' or 'RAW' (per §2 M5a verification)
    payload                     JSONB                               -- full computation result for replay / debug
);

-- Index: alert query "FieldSpecialist with meaningful low-NPS % watch list" (partial — sparse, stays small)
CREATE INDEX IF NOT EXISTS idx_context_aggregate_computed_at
    ON specialist.context_aggregate (computed_at);

CREATE INDEX IF NOT EXISTS idx_context_aggregate_nps_pct_low_watchlist
    ON specialist.context_aggregate (nps_pct_low)
    WHERE nps_pct_low > 0.05;

-- ============================================================
-- Grants — voc_specialist_sync is sole writer (recompute worker).
-- All other service roles get SELECT (read drawer, extractor, pattern detect).
-- ============================================================
GRANT SELECT, INSERT, UPDATE ON specialist.context_aggregate TO voc_specialist_sync;

GRANT SELECT ON specialist.context_aggregate TO
    voc_orchestrator,
    voc_freshdesk_webhook,
    voc_cdr_import,
    voc_stt_worker,
    voc_llm_extract,
    voc_email_dispatch,
    voc_sheet_sync,
    voc_pattern_detect;

INSERT INTO migrations.applied(name) VALUES ('013_specialist_context_aggregate') ON CONFLICT DO NOTHING;
