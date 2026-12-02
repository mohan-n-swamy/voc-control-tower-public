-- 114_voc_case_signals.sql
-- 2026-05-18 — VOC case-page §7 failure-signal substrate.
--
-- Source-of-truth doc: docs/plans/case-failure-signals.md
-- Worker:              src/workers/case_signals_sync.py (backfill + hourly poll)
-- Shared puller lib:   src/lib/case_signals.py
--
-- Holds the canonical sched+actual milestone map per voc.complaint.request_id.
-- Surfaces the customer-promise model: every milestone declared at booking
-- becomes a promise; actual drift = broken-promise magnitude (delta).
--
-- Source map (locked per docs/plans/case-failure-signals.md):
--   booked           — actual = OMS.LOGS "Request #X Created" / ORDERS.CREATED_ON
--   payment captured — actual = OMS.LOGS "Payment against link.*received from customer"
--   arrival          — sched = scorecard.SLOT_TIME    actual = SCHEDULER TASK_ASSIGNEE_ARRIVAL
--   sample collected — sched = scorecard.SLOT_TIME    actual = OMS.ORDERS.SAMPLE_COLLECTED_ON
--   lab received     — sched = SLOT_TIME + budget     actual = OMS.ORDERS.SAMPLE_RECEIVED_ON
--   first report     — sched = min(OMS.TESTS.REPORT_TAT)   actual = min(OMS.TESTS.REPORT_RELEASED_AT where STATUS='6')
--   final report     — sched = max(OMS.TESTS.REPORT_TAT)   actual = max(OMS.TESTS.REPORT_RELEASED_AT where STATUS='6')
--
-- UCID list, reschedule counts (internal vs customer), payment_captured boolean,
-- lab_id distribution all carried per-row.

BEGIN;

CREATE TABLE IF NOT EXISTS voc.case_signals (
  request_id              TEXT PRIMARY KEY,                         -- 'BLR1009915'
  request_id_numeric      BIGINT NOT NULL,                          -- 1009915 (OMS join key)
  city                    TEXT,                                     -- 'BLR' / 'MUM' / ...

  -- Identity / classification
  specialist_id               BIGINT,
  specialist_name             TEXT,
  nps                     INTEGER,                                  -- 0-5 (5-point scale)

  -- Scheduled milestones (the promise)
  sched_slot              TIMESTAMPTZ,                              -- scorecard.SLOT_TIME → IST
  sched_first_report      TIMESTAMPTZ,                              -- min(OMS.TESTS.REPORT_TAT)
  sched_final_report      TIMESTAMPTZ,                              -- max(OMS.TESTS.REPORT_TAT)

  -- Actual milestones (what happened)
  actual_booked           TIMESTAMPTZ,                              -- OMS.LOGS Request#Created OR ORDERS.CREATED_ON
  actual_payment_captured TIMESTAMPTZ,                              -- OMS.LOGS Payment received
  actual_arrival          TIMESTAMPTZ,                              -- SCHEDULER TASK_ASSIGNEE_ARRIVAL
  actual_sample           TIMESTAMPTZ,                              -- OMS.ORDERS.SAMPLE_COLLECTED_ON
  actual_lab_received     TIMESTAMPTZ,                              -- OMS.ORDERS.SAMPLE_RECEIVED_ON
  actual_first_report     TIMESTAMPTZ,                              -- min OMS.TESTS.REPORT_RELEASED_AT (status=6)
  actual_final_report     TIMESTAMPTZ,                              -- max OMS.TESTS.REPORT_RELEASED_AT (status=6)

  -- Deltas (broken-promise magnitude — generated cols for index-friendly queries)
  delta_arrival_min       INTEGER,
  delta_sample_min        INTEGER,
  delta_first_report_min  INTEGER,
  delta_final_report_min  INTEGER,

  -- Anxiety amplifiers
  reschedules_internal      INTEGER NOT NULL DEFAULT 0,
  reschedules_customer    INTEGER NOT NULL DEFAULT 0,

  -- Call-attempt signals
  ucid_count              INTEGER NOT NULL DEFAULT 0,
  payment_captured        BOOLEAN NOT NULL DEFAULT FALSE,

  -- Operational counts
  orders_count            INTEGER NOT NULL DEFAULT 0,
  tests_count             INTEGER NOT NULL DEFAULT 0,
  tests_status_6_count    INTEGER NOT NULL DEFAULT 0,
  lab_ids                 TEXT[],                                   -- e.g. ['1','141']

  -- Arrays + meta
  ucids                       JSONB,                                -- [{at, ucid, caller}]
  reschedule_events_internal    JSONB,                                -- [{at, key}]
  reschedule_events_customer  JSONB,                                -- [{at, key}]
  meta                        JSONB,                                -- feedback_comment, grooming, prick, etc.

  -- Audit
  synced_at               TIMESTAMPTZ NOT NULL DEFAULT NOW(),       -- last refresh attempt
  last_actual_change_at   TIMESTAMPTZ,                              -- last time any actual_* col changed
  source_doc              TEXT NOT NULL DEFAULT 'docs/plans/case-failure-signals.md',

  CONSTRAINT case_signals_numeric_pos CHECK (request_id_numeric > 0)
);

COMMENT ON TABLE voc.case_signals IS
  'Per-VOC-complaint canonical milestone map: sched + actual + delta + reschedule counts + UCID list + payment status. Source-of-truth doc: docs/plans/case-failure-signals.md';

-- Indexes
CREATE INDEX IF NOT EXISTS idx_case_signals_synced
  ON voc.case_signals (synced_at);

CREATE INDEX IF NOT EXISTS idx_case_signals_request_numeric
  ON voc.case_signals (request_id_numeric);

CREATE INDEX IF NOT EXISTS idx_case_signals_specialist
  ON voc.case_signals (specialist_id) WHERE specialist_id IS NOT NULL;

-- Partial: rows still in-flight (no final report yet) — used by poll subcommand
CREATE INDEX IF NOT EXISTS idx_case_signals_in_flight
  ON voc.case_signals (request_id)
  WHERE actual_final_report IS NULL;

-- Severity-band lookups for dashboards
CREATE INDEX IF NOT EXISTS idx_case_signals_delta_arrival
  ON voc.case_signals (delta_arrival_min) WHERE delta_arrival_min IS NOT NULL;

-- Trigger: bump last_actual_change_at whenever any actual_* changes
CREATE OR REPLACE FUNCTION voc.case_signals_set_change_at()
RETURNS TRIGGER LANGUAGE plpgsql AS $$
BEGIN
  IF TG_OP = 'INSERT' OR
     NEW.actual_booked           IS DISTINCT FROM OLD.actual_booked OR
     NEW.actual_payment_captured IS DISTINCT FROM OLD.actual_payment_captured OR
     NEW.actual_arrival          IS DISTINCT FROM OLD.actual_arrival OR
     NEW.actual_sample           IS DISTINCT FROM OLD.actual_sample OR
     NEW.actual_lab_received     IS DISTINCT FROM OLD.actual_lab_received OR
     NEW.actual_first_report     IS DISTINCT FROM OLD.actual_first_report OR
     NEW.actual_final_report     IS DISTINCT FROM OLD.actual_final_report
  THEN
    NEW.last_actual_change_at := NOW();
  END IF;
  RETURN NEW;
END$$;

DROP TRIGGER IF EXISTS trg_case_signals_change_at ON voc.case_signals;
CREATE TRIGGER trg_case_signals_change_at
  BEFORE INSERT OR UPDATE ON voc.case_signals
  FOR EACH ROW EXECUTE FUNCTION voc.case_signals_set_change_at();

-- Grants per the column-level GRANT default (feedback_column_level_grant_default.md)
GRANT SELECT ON voc.case_signals TO voc_orchestrator;
GRANT SELECT, INSERT, UPDATE ON voc.case_signals TO voc_aggregator;

ALTER TABLE voc.case_signals SET (autovacuum_analyze_scale_factor = 0.02);

INSERT INTO migrations.applied (name, applied_at)
VALUES ('114_voc_case_signals', NOW())
ON CONFLICT (name) DO NOTHING;

COMMIT;
