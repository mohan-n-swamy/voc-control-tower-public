-- 056_request_journey_event_resched_split.sql
-- 2026-05-13  M3 Phase 1B + M9 — split slot_rescheduled into system / customer
--
-- Problem: original event_type enum collapsed both KEY_NAMEs into one
-- slot_rescheduled. That makes "what % of reschedules were patient-initiated"
-- unanswerable from the event log alone.
--
-- Fix: extend CHECK constraint to allow:
--   - slot_rescheduled_system   (KEY_NAME = 'rescheduled On')
--   - slot_rescheduled_customer (KEY_NAME = 'Customer requested for reschedule on')
-- Keep old slot_rescheduled in the constraint for backward-compat during cutover.
-- After re-ingest, slot_rescheduled rows will be gone — no clean-up DDL needed.

BEGIN;

ALTER TABLE request_journey.event DROP CONSTRAINT event_event_type_check;

ALTER TABLE request_journey.event ADD CONSTRAINT event_event_type_check
    CHECK (event_type IN (
        -- Anchor events
        'appointment_scheduled',
        'appointment_rescheduled',
        'appointment_final',
        -- Task lifecycle
        'task_assigned',
        'task_force_assigned',
        'address_requested',
        'address_received',
        'task_started',
        'task_arrived',
        'task_completed',
        -- Request lifecycle
        'request_created',
        'request_completed',
        -- Reschedule split (M9 2026-05-13)
        'slot_rescheduled',           -- kept for back-compat; will become empty post re-ingest
        'slot_rescheduled_system',
        'slot_rescheduled_customer',
        'address_changed',
        -- Communication
        'communication_sent',
        -- Report
        'report_published'
    ));

INSERT INTO migrations.applied(name) VALUES ('056_request_journey_event_resched_split') ON CONFLICT DO NOTHING;

COMMIT;
