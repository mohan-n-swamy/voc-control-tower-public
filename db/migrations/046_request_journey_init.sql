-- 046_request_journey_init.sql
-- 2026-05-13  M3 Phase 1A — request_journey schema + journey table (state snapshot only)
--
-- Purpose
-- -------
-- Canonical per-request state snapshot. THE JOIN SPINE: every NPS/penalty/
-- complaint/order hangs off request_id. Drives DPMO denominator, case page
-- §10, leaderboard fan-out.
--
-- Phase 1A: ships `journey` table only. Phase 1B (next session) adds:
--   - request_journey.event (monthly-partitioned event log, ~30M rows)
--   - request_journey.event_dead_letter (drift detection)
-- See docs/plans/request_journey-spec.md.
--
-- Locked decisions (Mohan 2026-05-13, accept all):
--   Q1=c: co-exist; specialist.scorecard stays as legacy mirror
--   Q2=a: direct from Snowflake (parallel to scorecard_sync)
--   Q3=b: event table monthly partition (Phase 1B)
--   Q4=b: NO PII on journey (customer_360 owns it)
--   Q5=a: lab_id BIGINT NULL-able
--   Q6=a: 3 NULL-able timestamps reserved
--   Q7=a: journey HOURLY + event DAILY
--   Q8=c: scorecard.latest_nps_comment_summary out of M3 scope
--
-- Stress-test: .stress-test-temp/2026-05-13-0845-request-journey/final.md
--
-- Role: voc_request_journey (writer). Readers: all voc_* service roles.
-- ----------------------------------------------------------------------------

BEGIN;

-- ===========================================================================
-- Role
-- ===========================================================================

DO $$
BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'voc_request_journey') THEN
    CREATE ROLE voc_request_journey WITH LOGIN PASSWORD '${VOC_PG_REQUEST_JOURNEY_PASSWORD}';
  END IF;
END
$$;

-- ===========================================================================
-- Schema
-- ===========================================================================

CREATE SCHEMA IF NOT EXISTS request_journey AUTHORIZATION voc_request_journey;

-- ===========================================================================
-- 1. journey — state snapshot per request_id
-- ===========================================================================

CREATE TABLE request_journey.journey (
    request_id              TEXT PRIMARY KEY,           -- alpha: 'HYD1002036'
    request_id_numeric      BIGINT,                     -- 1002036 (OMS uses numeric)

    -- Entity FKs
    specialist_id               BIGINT,                     -- current FieldSpecialist; NULL if unresolved/unassigned
    hub_id                  BIGINT,                     -- assignment hub (refs hub_org.hub)
    lab_id                  BIGINT,                     -- Phase 2 (no source yet)
    patient_id              BIGINT,                     -- customer_360 PK (post-M10)
    order_id                BIGINT,                     -- OMS order key

    -- ANCHOR slots (Mohan 2026-05-13: nodes — UI renders as fixed time anchors)
    original_slot_at        TIMESTAMPTZ,                -- ORIGINAL appointment time
    slot_at                 TIMESTAMPTZ,                -- CURRENT scheduled slot (after reschedules)
    final_slot_at           TIMESTAMPTZ,                -- FINAL slot FieldSpecialist served against

    -- TAT promise (Mohan 2026-05-13: anchor — can be 6+ hours)
    report_tat_promised_at  TIMESTAMPTZ,                -- promised report delivery time
    report_tat_promised_minutes INT,                    -- 360 = 6 hours

    -- Key SLA timestamps
    request_created_at      TIMESTAMPTZ NOT NULL,
    specialist_assigned_at      TIMESTAMPTZ,
    specialist_started_at       TIMESTAMPTZ,
    arrived_at              TIMESTAMPTZ,
    collection_started_at   TIMESTAMPTZ,
    collection_completed_at TIMESTAMPTZ,
    sample_dropped_at       TIMESTAMPTZ,
    lab_received_at         TIMESTAMPTZ,
    first_report_generated_at TIMESTAMPTZ,
    first_report_delivered_at TIMESTAMPTZ,
    final_report_delivered_at TIMESTAMPTZ,
    report_delivered_at     TIMESTAMPTZ,                -- DEPRECATED: same as final_report_delivered_at
    nps_opened_at           TIMESTAMPTZ,
    nps_completed_at        TIMESTAMPTZ,
    order_completed_at      TIMESTAMPTZ,
    cancelled_at            TIMESTAMPTZ,

    -- Reschedule + reassignment tracking
    reschedule_count        INT NOT NULL DEFAULT 0,
    last_rescheduled_at     TIMESTAMPTZ,
    specialist_change_count     INT NOT NULL DEFAULT 0,
    report_count            INT NOT NULL DEFAULT 0,

    -- Pre-computed delays (minutes; NULL if either source ts is NULL)
    arrival_delay_minutes       INT,                    -- arrived_at - slot_at; +=late, -=early
    arrival_delay_vs_original   INT,                    -- arrived_at - original_slot_at
    assignment_lead_minutes     INT,
    task_duration_minutes       INT,
    collection_to_drop_minutes  INT,
    report_tat_actual_minutes   INT,                    -- final_report_delivered_at - collection_completed_at
    report_tat_breach_minutes   INT,                    -- final_report_delivered_at - report_tat_promised_at
    nps_response_minutes        INT,
    order_to_completion_hours   INT,

    -- Shape
    service_type            TEXT CHECK (service_type IS NULL OR service_type IN ('at_home','occ','lab','camp')),
    draws_count             INT NOT NULL DEFAULT 1,
    tests                   TEXT[],
    status                  TEXT NOT NULL CHECK (status IN ('active','assigned','in_progress','completed','cancelled','rejected')),

    -- City + channel (denormalized for filters)
    city_code               TEXT,
    channel                 TEXT,

    -- Source provenance
    sf_created_at           TIMESTAMPTZ,
    sf_deleted_at           TIMESTAMPTZ,

    -- Audit
    created_at              TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at              TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    synced_at               TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX idx_journey_specialist_slot   ON request_journey.journey(specialist_id, slot_at DESC);
CREATE INDEX idx_journey_hub_slot      ON request_journey.journey(hub_id, slot_at DESC);
CREATE INDEX idx_journey_status_open   ON request_journey.journey(status) WHERE status IN ('active','assigned','in_progress');
CREATE INDEX idx_journey_completed     ON request_journey.journey(order_completed_at) WHERE order_completed_at IS NOT NULL;
CREATE INDEX idx_journey_city_slot     ON request_journey.journey(city_code, slot_at DESC);
CREATE INDEX idx_journey_patient       ON request_journey.journey(patient_id) WHERE patient_id IS NOT NULL;
CREATE INDEX idx_journey_request_num   ON request_journey.journey(request_id_numeric);
CREATE INDEX idx_journey_breach        ON request_journey.journey(report_tat_breach_minutes) WHERE report_tat_breach_minutes > 0;

-- ===========================================================================
-- GRANTs — single-writer (voc_request_journey) + reader fan-out
-- ===========================================================================

GRANT USAGE ON SCHEMA request_journey TO voc_request_journey;
GRANT ALL ON ALL TABLES IN SCHEMA request_journey TO voc_request_journey;
GRANT ALL ON ALL SEQUENCES IN SCHEMA request_journey TO voc_request_journey;
ALTER DEFAULT PRIVILEGES IN SCHEMA request_journey GRANT ALL ON TABLES TO voc_request_journey;
ALTER DEFAULT PRIVILEGES IN SCHEMA request_journey GRANT ALL ON SEQUENCES TO voc_request_journey;

GRANT USAGE ON SCHEMA request_journey TO
  voc_orchestrator, voc_llm_extract, voc_case_summary, voc_specialist_sync,
  voc_sheet_sync, voc_freshdesk_webhook, voc_pattern_detect, voc_stt_worker,
  voc_cdr_import, voc_email_dispatch, voc_specialist_360, voc_coc_catalog, voc_hub_org;

GRANT SELECT ON ALL TABLES IN SCHEMA request_journey TO
  voc_orchestrator, voc_llm_extract, voc_case_summary, voc_specialist_sync,
  voc_sheet_sync, voc_freshdesk_webhook, voc_pattern_detect, voc_stt_worker,
  voc_cdr_import, voc_email_dispatch, voc_specialist_360, voc_coc_catalog, voc_hub_org;

ALTER DEFAULT PRIVILEGES FOR ROLE voc_request_journey IN SCHEMA request_journey
  GRANT SELECT ON TABLES TO
    voc_orchestrator, voc_llm_extract, voc_case_summary, voc_specialist_sync,
    voc_sheet_sync, voc_freshdesk_webhook, voc_pattern_detect, voc_stt_worker,
    voc_cdr_import, voc_email_dispatch, voc_specialist_360, voc_coc_catalog, voc_hub_org;

REVOKE ALL ON SCHEMA request_journey FROM PUBLIC;
REVOKE ALL ON ALL TABLES IN SCHEMA request_journey FROM PUBLIC;

INSERT INTO migrations.applied(name) VALUES ('046_request_journey_init') ON CONFLICT DO NOTHING;

COMMIT;
