-- 100_voc_aggregator_request_journey_grant.sql
-- 2026-05-16  M16 voc_complaints aggregator INSERT-time customer_id resolution.
--
-- Why
-- ---
-- The aggregator (src/workers/voc_complaints_aggregator.py) inserts new cases
-- into voc_complaints.case from 5 live sources (nps_flagged / social / adhoc /
-- TelephonyProvider / freshdesk_webhook) + 1 backfill source (legacy_sheet).
--
-- Two sources do NOT carry customer_id at the source row (no surface to
-- pull it from):
--   - nps_flagged : nps.response has specialist_id + request_id but not customer_id
--   - legacy_sheet: voc.complaint has specialist_id + request_id but not customer_id
--
-- Pre-fix: these cases land with customer_id=NULL. Downstream consumers (e.g.
-- the case-full panel that fans out to customer_360) cannot read customer
-- context until a separate post-pass UPDATEs the column. No such post-pass
-- worker exists today. Result: an unbounded window where customer_id is NULL
-- on otherwise valid cases.
--
-- Post-fix: aggregator JOINs voc_complaints.case.request_id (TEXT, city-prefixed
-- e.g. 'BLR1001106') to request_journey.journey.request_id (TEXT PRIMARY KEY,
-- same city-prefixed shape) at INSERT time. journey.customer_id is the
-- canonical TEXT→customer_id resolver, populated by M10's customer_360_sync
-- worker via the request-journey-api PATCH endpoint.
--
-- Why not order_patient
-- ---------------------
-- customer_360.order_patient.request_id is BIGINT PK (no city prefix). JOINing
-- the spine's TEXT request_id to BIGINT requires regexp_replace strip + the
-- 'feedback_request_id_city_prefix_is_segment_key' tenet (37 real collisions
-- across BLR/MUM/HYD/DEL/NOA in prod). The dual-key safety net (request_id +
-- city) is not viable today because order_patient.city_code is only 0.004%
-- populated (per mig 076 line 21 probe-real-data note). request_journey.journey
-- is the safer + already-canonical text-to-text resolver — same column type +
-- prefix preserved end-to-end. No collision risk.
--
-- Probe-real-data tenet applied (per ~/.claude/rules/foundations.md):
--   1. SCHEMA SHAPE — request_journey.journey: request_id TEXT PK (mig 046
--      line 55); customer_id BIGINT (mig 057 line 348-349 — renamed from
--      patient_id). voc_complaints.case: request_id TEXT, customer_id BIGINT
--      (mig 076 lines 54-55). Types match.
--   2. DATA FORMAT — verified across the codebase: both columns store
--      city-prefixed TEXT (e.g. 'BLR1001106'). call_summary_worker.py:271
--      already uses this exact JOIN pattern in production.
--   3. GRANTS — voc_aggregator has NO grant on request_journey.* today. mig
--      076 + 080 + 082 do not include request_journey. This migration adds
--      the missing grant (column-level — request_id + customer_id only).
--   4. CARDINALITY — journey is populated by customer_360_sync worker; ~252K
--      rows backfilled per nps single-writer test. Coverage: any case whose
--      request_id appears in journey will resolve. Cases without a journey
--      row stay NULL until M10 catches up (or remain NULL if the request
--      itself never reached OMS — acceptable, reflector pattern).
--
-- Column-level SELECT (Postgres >= 9.0, we are on PG16) limits the surface to
-- exactly the two columns the aggregator JOIN needs. All other journey columns
-- (specialist_id, hub_id, slot timestamps, TAT delays, etc.) remain inaccessible
-- — keeps the trust gradient minimal.
--
-- DQ-check: ops/data-quality-check.sh adds M16-G8 — counter floor on the
-- new Prometheus metric voc_complaints_aggregator_new_case_null_customer_id_total.
--
-- Idempotent: GRANT is a no-op if already granted.

BEGIN;

GRANT SELECT (request_id, customer_id)
    ON request_journey.journey
    TO voc_aggregator;

INSERT INTO migrations.applied(name)
    VALUES ('100_voc_aggregator_request_journey_grant')
    ON CONFLICT DO NOTHING;

COMMIT;
