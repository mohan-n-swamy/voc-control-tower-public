-- 040_callback_queue_feedback_created_at.sql
-- 2026-05-12-pm
--
-- Add nps.callback_queue.feedback_created_at — the TIMESTAMPTZ of when the
-- customer submitted the NPS / VPP / grooming feedback in the FieldSpecialist app.
-- Sourced from GOLD.LOGISTICS.SPECIALIST_FEEDBACK_RESPONSES.CREATED_AT.
--
-- Surfaced on the reviewer-queue card (Screen 04) as "Survey · 8 May 2026"
-- so the associate sees when the customer's feedback was actually captured.
-- The existing `scheduled_at` / `inserted_at` columns are queued-at, not
-- feedback-at.
--
-- Nullable: legacy rows pre-2026-05-12-pm and rows whose Snowflake CREATED_AT
-- failed to parse remain NULL. A backfill tool
-- (tools/backfill_feedback_created_at.py) populates historical rows from
-- Snowflake.

ALTER TABLE nps.callback_queue
    ADD COLUMN IF NOT EXISTS feedback_created_at TIMESTAMPTZ;

COMMENT ON COLUMN nps.callback_queue.feedback_created_at IS
    'When the customer submitted the NPS/VPP/grooming feedback in the FieldSpecialist '
    'app (SPECIALIST_FEEDBACK_RESPONSES.CREATED_AT). Distinct from scheduled_at '
    '(queued-at) and inserted_at (queued-at). Nullable for legacy rows.';
