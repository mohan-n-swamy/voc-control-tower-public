-- 030_penalty_schema.sql
-- Penalty data ingest schema: event log, ingest run ledger, and enrichment unmatched queue.
-- Per plan §18.6.
--
-- Sole writers per table:
--   penalty.event           : penalty_sync_scheduler (nightly 04:15 IST)
--                             + import_penalty_sheet_historical (ONE-SHOT, pre-cutover rows)
--                             + enrich_scheduler_request_ids_from_sheet (ONE-SHOT, enrichment)
--   penalty.ingest_run      : all three writers above (each logs their own run)
--   penalty.enrich_unmatched: enrich_scheduler_request_ids_from_sheet (ONE-SHOT)
--
-- Grants: NOT written here — separate migration (orchestrator will add penalty-related roles).
-- See docs/plans/specialist-360-service.md §18.6 for design rationale.
--
-- ₹/points mapping (from rules/coc_rules.specialist.yaml §type_of_issue — NOT hardcoded here;
-- derived at read-time by workers):
--   Integrity  → penalty_rs=NULL, penalty_points=NULL, default_action=Termination
--   Attitude   → penalty_rs=1000, penalty_points=10,   default_action=BIP
--   Fatal      → penalty_rs=500,  penalty_points=5,    default_action=null
--   Non-Fatal  → penalty_rs=100,  penalty_points=1,    default_action=null
--
-- Cumulative thresholds (from coc_rules.specialist.yaml §cumulative_thresholds):
--   PIP issuance:              20 points
--   Termination threshold:     30 points  OR  ₹3,000
--
-- Cutover date: 2024-11-02 (Scheduler = canonical from this date; sheet = historical only before this).
-- Source doctrine: STAGING.PROD_DISPATCH_API.SPECIALIST_PENALTY is canonical (plan §18.1).
--
-- Type alignment (verified against 002_specialist_schema.sql):
--   specialist_id = BIGINT (002 line 12, PK of specialist.master)

-- ============================================================
-- penalty schema
-- ============================================================
CREATE SCHEMA IF NOT EXISTS penalty;

-- ============================================================
-- penalty.event — canonical penalty event log
-- Per plan §18.6. One row per discrete penalty occurrence.
-- Source hierarchy: Scheduler (primary, nightly) > Sheet (historical backfill, one-shot).
-- UNIQUE (source, source_natural_id) enables idempotent upserts on re-run.
--
-- Scheduler hierarchy (verified via probe 2026-05-12, §18.2):
--   SPECIALIST_PENALTY ⋈ PENALTY_TYPE ⋈ PENALTY_CATEGORY ⋈ PENALTY_ISSUE_TYPE
--   8,036 rows / 6,441 active / 590 distinct FieldSpecialist / 2024-11-02 → 2026-05-11
--
-- category values (mapped from PENALTY_CATEGORY.NAME at ingest time):
--   'grooming' | 'collection_sop' | 'behavioural' | 'inventory' | 'store_handling'
--   (inventory and store_handling tiles show empty until Mohan adds them to Scheduler — §18.5)
--
-- issue_type values (from PENALTY_ISSUE_TYPE.NAME):
--   'FATAL' | 'NON_FATAL' | 'ATTITUDE' | 'INTEGRITY'
--
-- REMARKS parsing (penalty_sync_scheduler, §18.7.1):
--   Regex: "Shift: (?P<shift>S\d)\nDate: (?P<date>.+?)\nTime: (?P<time>.+?)(?:\n\n(?P<extra>.+))?"
--   shift_code        → 'S1', 'S2', etc.
--   shift_observed_at → parsed datetime from Date + Time fields (TIMESTAMPTZ)
--   extra_remark      → free-text after blank line (optional)
-- ============================================================
-- V-gate (V-scheduler-rowcount): SELECT COUNT(*) FROM penalty.event
--   WHERE source='scheduler:SPECIALIST_PENALTY' AND is_active=true
--   → ≈ 6,441 ±20 after first full nightly sync.
-- V-gate (V-cutover-clean): SELECT COUNT(*) FROM penalty.event
--   WHERE source LIKE 'gsheet:%' AND penalty_date >= '2024-11-02'
--   → 0 (sheet backfill respects cutover date strictly).
-- V-gate (V-rs-derivation): SUM(penalty_rs) per FieldSpecialist over 30d
--   → matches manual calculation from coc_rules.specialist.yaml type_of_issue map.
-- V-gate (V-remarks-parse): SELECT COUNT(*) FROM penalty.event
--   WHERE source='scheduler:SPECIALIST_PENALTY' AND shift_code IS NULL
--   → < 5% of total Scheduler rows (≥95% parse success rate).

CREATE TABLE IF NOT EXISTS penalty.event (
    penalty_event_id  BIGSERIAL PRIMARY KEY,
    specialist_id         BIGINT REFERENCES specialist.master(specialist_id),
    -- Nullable FK: sheet rows may reference FieldSpecialist not yet in specialist.master
    -- (emp_id→specialist_id resolution failures logged in enrich_unmatched).
    -- Active FieldSpecialist will have non-null specialist_id.
    penalty_date      DATE NOT NULL,
    category          TEXT NOT NULL,
    -- 'grooming' | 'collection_sop' | 'behavioural' | 'inventory' | 'store_handling'
    issue_type        TEXT NOT NULL,
    -- 'FATAL' | 'NON_FATAL' | 'ATTITUDE' | 'INTEGRITY'
    reason            TEXT NOT NULL,            -- PENALTY_TYPE.NAME verbatim
    points            INT,                      -- derived from issue_type via coc_rules.yaml at ingest time
    penalty_rs        INT,                      -- derived from issue_type via coc_rules.yaml at ingest time
    request_id        TEXT,                     -- enriched from sheet one-shot OR future Scheduler column
    auditor_user_id   INT,                      -- CREATED_BY_ID (opaque until USER lookup resolved, §18.12 OV5)
    shift_code        TEXT,                     -- parsed from REMARKS: "Shift: S1"
    shift_observed_at TIMESTAMPTZ,              -- parsed from REMARKS: "Date: 11 May 2026, Time: 7.14 am"
    extra_remark      TEXT,                     -- parsed from REMARKS: free-text after blank line (optional)
    is_active         BOOLEAN NOT NULL,
    -- FALSE when Scheduler IS_DELETED='true' for a previously imported row
    source            TEXT NOT NULL,
    -- 'scheduler:SPECIALIST_PENALTY' | 'gsheet:Non Grooming Penalties' | 'gsheet:Non Grooming Penalties before 10th Nov' | ...
    source_natural_id TEXT NOT NULL,
    -- Scheduler: string of SPECIALIST_PENALTY.ID (e.g. '7984')
    -- Sheet: 'gsheet:<tab_name>:<row_num>'
    raw_payload       JSONB NOT NULL,           -- original Scheduler or sheet row preserved verbatim
    inserted_at       TIMESTAMPTZ DEFAULT NOW(),
    updated_at        TIMESTAMPTZ DEFAULT NOW(),
    UNIQUE (source, source_natural_id)          -- idempotent upsert key
);

CREATE INDEX IF NOT EXISTS idx_pen_specialist_date
    ON penalty.event(specialist_id, penalty_date DESC);

CREATE INDEX IF NOT EXISTS idx_pen_request
    ON penalty.event(request_id)
    WHERE request_id IS NOT NULL;

CREATE INDEX IF NOT EXISTS idx_pen_category
    ON penalty.event(category, penalty_date DESC);

CREATE INDEX IF NOT EXISTS idx_pen_issue
    ON penalty.event(issue_type, penalty_date DESC);

-- Partial index for active rows only — primary read pattern for 360 violation tiles
-- (SELECT ... WHERE specialist_id=? AND category=? AND is_active=true ORDER BY penalty_date DESC)
CREATE INDEX IF NOT EXISTS idx_pen_specialist_active
    ON penalty.event(specialist_id, category, penalty_date DESC)
    WHERE is_active = true;

-- ============================================================
-- penalty.ingest_run — run ledger for all three ingest workers/tools
-- Per plan §18.6. All writers log here; human-readable audit trail.
-- mode values: 'nightly' | 'historical_backfill' | 'order_id_enrichment'
-- status values: 'running' | 'success' | 'error'
-- ============================================================
-- V-gate: SELECT * FROM penalty.ingest_run ORDER BY started_at DESC LIMIT 1
--   → most-recent run; status='success' and finished_at IS NOT NULL after normal run.
-- G-guard: penalty.ingest_run.status='error' for last 24h → email-on-error (§18.9).

CREATE TABLE IF NOT EXISTS penalty.ingest_run (
    run_id          BIGSERIAL PRIMARY KEY,
    source          TEXT NOT NULL,
    -- 'scheduler:SPECIALIST_PENALTY' | 'gsheet:Non Grooming Penalties' | 'order_id_enrichment'
    mode            TEXT NOT NULL,              -- 'nightly' | 'historical_backfill' | 'order_id_enrichment'
    started_at      TIMESTAMPTZ NOT NULL,
    finished_at     TIMESTAMPTZ,
    rows_read       INT,
    rows_upserted   INT,
    rows_skipped    INT,
    rows_unresolved INT,                        -- specialist_id resolution failures (sheet backfill only)
    status          TEXT NOT NULL DEFAULT 'running',
    -- 'running' | 'success' | 'error'
    error           TEXT                        -- error message if status='error'
);

CREATE INDEX IF NOT EXISTS idx_ingest_run_started
    ON penalty.ingest_run(started_at DESC);

-- ============================================================
-- penalty.enrich_unmatched — sheet rows that failed order-ID enrichment
-- Per plan §18.6. Written by enrich_scheduler_request_ids_from_sheet (ONE-SHOT).
-- reason values: 'no_specialist_match' | 'no_date_match' | 'reason_fuzz_too_low' | ...
-- Inspect manually — may indicate fuzzy-match threshold tuning needed.
-- ============================================================
-- V-gate (V-enrich-match-rate): SELECT COUNT(*) FROM penalty.enrich_unmatched
--   after one-shot run → < 40% of post-cutover sheet rows with Order ID
--   (≥60% match rate per plan §18.8).
-- V-gate (V-specialist-resolution): SELECT COUNT(*) FROM penalty.enrich_unmatched
--   WHERE reason='no_specialist_match' → < 5% of sheet rows (emp_id resolution).

CREATE TABLE IF NOT EXISTS penalty.enrich_unmatched (
    -- Sheet rows that could not be matched to a Scheduler row during order-ID enrichment.
    -- Inspect manually; may indicate dedupe-key fuzziness or sheet-only historical data.
    id            BIGSERIAL PRIMARY KEY,
    sheet_row     JSONB NOT NULL,               -- raw sheet row preserved for manual inspection
    reason        TEXT,
    -- 'no_specialist_match' | 'no_date_match' | 'reason_fuzz_too_low' | 'no_category_match' | ...
    enrich_run_id BIGINT REFERENCES penalty.ingest_run(run_id),
    inserted_at   TIMESTAMPTZ DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_enrich_unmatched_run
    ON penalty.enrich_unmatched(enrich_run_id);

-- ============================================================
-- Migration ledger
-- ============================================================
INSERT INTO migrations.applied(name) VALUES ('030_penalty_schema') ON CONFLICT DO NOTHING;
