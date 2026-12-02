-- backfill_voc_complaints_from_nps.sql
-- One-shot backfill: insert voc_complaints.case rows for NPS ≤3 callback_queue
-- orphans whose nps.response rows fell outside the aggregator's 24h rolling window.
--
-- ROOT CAUSE (2026-05-16):
--   The voc_complaints_aggregator `refresh` subcommand queries nps.response WHERE
--   completed_at > last_received_at - INTERVAL '24h'. The 308 orphan rows in
--   nps.response (from 392 callback_queue NPS≤3 orphans) have completed_at between
--   2026-02-12 and 2026-05-15 05:00 UTC — all outside the 24h window by the time
--   M16 was shipped and the aggregator first ran. They will NEVER be picked up by
--   the rolling refresh.
--   (84 of the 392 have no nps.response row yet — Snowflake sync lag — those
--   will be picked up automatically once nps_response_sync adds them and they
--   fall within the next 24h window.)
--
-- WHAT THIS SCRIPT DOES:
--   Inserts voc_complaints.case rows for every nps.response row that:
--     - matches a nps.callback_queue entry with request_id NOT NULL and nps <= 3
--     - has is_bad_nps = TRUE (definitive NPS ≤3 flag)
--     - does NOT already have a voc_complaints.case row (any source, by request_id)
--   Uses DO NOTHING on UNIQUE(source, source_pk) — fully idempotent.
--
-- SCOPE: 308 rows expected on first run. Re-running is safe (DO NOTHING).
--
-- EXECUTION: Run as voc_aggregator role (sole writer on voc_complaints.*).
--   docker exec voc-ct-db psql -U voc_aggregator voc_control_tower \
--     -f /opt/voc-control-tower/db/scripts/backfill_voc_complaints_from_nps.sql
--
-- DO NOT EXECUTE until Opus reviews and approves.
-- Probe-verified: 2026-05-16 per investigate C2 (Sonnet worker).

BEGIN;

-- Step 1: dry-run count — verify scope before INSERT
SELECT
    COUNT(*) AS rows_to_backfill,
    MIN(r.completed_at) AS earliest,
    MAX(r.completed_at) AS latest
FROM nps.response r
JOIN nps.callback_queue q ON q.request_id = r.request_id
WHERE q.nps <= 3
  AND q.request_id IS NOT NULL
  AND r.is_bad_nps = TRUE
  -- De-duplicate: one response per request_id (latest completed_at wins)
  AND r.feedback_uuid = (
      SELECT r2.feedback_uuid
      FROM nps.response r2
      WHERE r2.request_id = r.request_id
        AND r2.is_bad_nps = TRUE
      ORDER BY r2.completed_at DESC
      LIMIT 1
  )
  AND NOT EXISTS (
      SELECT 1 FROM voc_complaints.case c WHERE c.request_id = r.request_id
  );

-- Step 2: INSERT with UPSERT semantics matching _LIVE_UPSERT_SQL in aggregator.
-- pipeline_status NOT set here — defaults to 'new' per column DEFAULT.
-- sticky-edit columns (summary, voc_category, sentiment) use DO NOTHING
-- since these are net-new rows — no conflict expected.

INSERT INTO voc_complaints.case (
    source,
    source_pk,
    request_id,
    specialist_id,
    received_at,
    voc_category,
    voc_subcategory,
    voc_category_source,
    voc_category_confidence,
    sentiment,
    summary,
    fatal_flag,
    error_flag,
    flagged_reasons,
    channel,
    complaint_source_label
)
SELECT
    'nps_flagged'                                           AS source,
    r.feedback_uuid                                         AS source_pk,
    r.request_id,
    r.specialist_id,
    r.completed_at                                          AS received_at,
    -- voc_category: NULL (no extraction row exists for these old rows; unclassified)
    NULL                                                    AS voc_category,
    NULL                                                    AS voc_subcategory,
    'unclassified'                                          AS voc_category_source,
    NULL                                                    AS voc_category_confidence,
    'negative'                                              AS sentiment,  -- is_bad_nps = TRUE
    r.feedback_comments                                     AS summary,
    NULL                                                    AS fatal_flag,
    NULL                                                    AS error_flag,
    ARRAY['bad_nps']                                        AS flagged_reasons,
    'B2C'                                                   AS channel,
    'FieldSpecialist NPS'                                            AS complaint_source_label
FROM nps.response r
JOIN nps.callback_queue q ON q.request_id = r.request_id
WHERE q.nps <= 3
  AND q.request_id IS NOT NULL
  AND r.is_bad_nps = TRUE
  -- De-duplicate: one case per request_id (latest completed_at wins)
  AND r.feedback_uuid = (
      SELECT r2.feedback_uuid
      FROM nps.response r2
      WHERE r2.request_id = r.request_id
        AND r2.is_bad_nps = TRUE
      ORDER BY r2.completed_at DESC
      LIMIT 1
  )
  AND NOT EXISTS (
      SELECT 1 FROM voc_complaints.case c WHERE c.request_id = r.request_id
  )
ON CONFLICT (source, source_pk) DO NOTHING
RETURNING voc_case_id, source_pk, request_id, received_at;

-- Step 3: post-insert count for verification
SELECT
    COUNT(*) AS nps_flagged_total,
    COUNT(*) FILTER (WHERE inserted_at >= NOW() - INTERVAL '1 minute') AS just_inserted
FROM voc_complaints.case
WHERE source = 'nps_flagged';

-- ROLLBACK;  -- uncomment to dry-run the full script without committing
COMMIT;
