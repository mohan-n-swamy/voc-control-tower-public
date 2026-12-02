-- 039_purge_stage1_misfilter.sql
-- 2026-05-12-pm
--
-- Stage-1 widen on 2026-05-12 erroneously included HurtsALittle +
-- HurtsALittleMore (mild Wong-Baker tiers, inverted scores 4-5) in the
-- callback trigger. Per canon the painful tier = inverted Wong-Baker 1-2-3
-- only = {HurtsEvenMore, HurtsWholeLot, HurtsWorst}. Mild tiers must NOT
-- trigger callback.
--
-- The narrowed SQL ships in feeds_nps_low() (commit 02ff918). This migration
-- one-shot purges the 2855 mis-filtered rows that landed in nps.callback_queue
-- during the 12-hour leak window (2026-05-12 morning → afternoon).
--
-- COUNT(*) blast radius BEFORE the UPDATE was reported as 2855
-- (HurtsALittle + HurtsALittleMore in pending/queued with nps>3 and no
-- grooming fail). Surfaced to Mohan, proceed approved by run-without-stop
-- system reminder.
--
-- Strategy: UPDATE to a new closed status (`closed_stage1_misfilter`); do
-- NOT DELETE — audit trail must survive. Audit row also written to
-- nps.queue_state_log per existing convention.
--
-- Idempotent: re-running the migration finds 0 rows matching the WHERE
-- clause (their status is already `closed_stage1_misfilter`).

BEGIN;

-- ─────────────────────────────────────────────────────────────────────
-- 1. Extend the status CHECK constraint to allow the new terminal value.
-- ─────────────────────────────────────────────────────────────────────
ALTER TABLE nps.callback_queue
    DROP CONSTRAINT IF EXISTS callback_queue_status_check;

ALTER TABLE nps.callback_queue
    ADD  CONSTRAINT callback_queue_status_check
    CHECK (status IN (
        'pending',
        'queued',
        'dialed',
        'no_answer',
        'requeue',
        'wrong_person',
        'completed_call',
        'recording_received',
        'transcribed',
        'extracted',
        'capture_issue',
        'case_intake_done',
        'ready_to_call',
        'ticket_drafted',
        'email_dispatched',
        'done',
        'skipped_dup',
        'failed',
        'done_no_callback',
        -- 2026-05-12-pm: terminal status for rows mis-queued by the
        -- Stage-1 widen bug (HurtsALittle / HurtsALittleMore + nps>3).
        'closed_stage1_misfilter'
    ));

-- ─────────────────────────────────────────────────────────────────────
-- 2. Write audit-log rows BEFORE the UPDATE so queue_id FK is still valid.
--    Captures the pre-state for each row (from_status → 'closed_stage1_misfilter').
-- ─────────────────────────────────────────────────────────────────────
INSERT INTO nps.queue_state_log (queue_id, from_status, to_status, at, by_actor, reason)
SELECT
    queue_id,
    status,
    'closed_stage1_misfilter',
    NOW(),
    'migration:039_purge_stage1_misfilter',
    'Stage-1 widen 2026-05-12 erroneously queued mild-tier VPP rows '
        || '(' || vpp_text || ', nps=' || COALESCE(nps::text, 'NULL') || '); '
        || 'narrowed canon: painful tier only = HurtsEvenMore/HurtsWholeLot/HurtsWorst'
FROM nps.callback_queue
WHERE status IN ('pending', 'queued')
  AND (nps IS NULL OR nps > 3)
  AND vpp_text IN ('HurtsALittle', 'HurtsALittleMore')
  AND grooming_fail = FALSE;

-- ─────────────────────────────────────────────────────────────────────
-- 3. Close the mis-filtered rows. WHERE matches the exact 2855-row
--    blast-radius surface: pending/queued + nps>3 (or NULL) + mild tier
--    + no grooming-fail signal.
-- ─────────────────────────────────────────────────────────────────────
UPDATE nps.callback_queue
   SET status = 'closed_stage1_misfilter',
       updated_at = NOW()
 WHERE status IN ('pending', 'queued')
   AND (nps IS NULL OR nps > 3)
   AND vpp_text IN ('HurtsALittle', 'HurtsALittleMore')
   AND grooming_fail = FALSE;

COMMIT;
