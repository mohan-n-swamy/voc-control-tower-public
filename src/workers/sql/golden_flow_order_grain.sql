-- golden_flow_order_grain.sql — Golden Flow v2 order-grain signal extract (spec 061)
-- Template params (Python str.format): {start_date}, {end_date} = 'YYYY-MM-DD';
-- {as_of_ist} = run-start cutoff for weekly mode; fresh period-start cutoff for backfill.
-- Lineage: spine/city/F1/F2/F3/F7/F8/F9 CTEs lifted verbatim-in-logic from
-- golden-flow-measure/specs/001-golden-flow/golden-flow-metric-v1.sql (verified 2026-06-25);
-- channel CASE lifted from docs/channel-source-classification.sql (canonical);
-- G4/G5/G7/G8 sources probe-verified 2026-07-07.
-- IST convention: CREATED_ON treated as UTC, +330 min => IST (WBR canonical).
-- IST PROBE 2026-07-07 (this session): raw CREATED_ON booking hours cluster 02:00-17:00 (UTC-like),
-- so +330 offset RETAINED. See GF1 precondition 4.

-- Spec 063 (2026-07-28, Mohan): report-sent is the completion event. This CTE moved ABOVE
-- orders_with_city (was below, after milestone_arrival_sample) because the spine now WINDOWS on
-- it — you cannot filter a period by a column produced in a downstream CTE.
WITH report_sent AS (
  SELECT o.REQUEST_ID, MAX(td.REPORT_SENT_AT) AS actual_final_report
  FROM STAGING.PROD_ORDER_DB.ORDERS o
  JOIN STAGING.PROD_LIMS.TEST_DETAILS td ON o.ALNUM_ORDER_ID = td.OMS_ORDER_ID
  WHERE td.REPORT_SENT_AT IS NOT NULL
  GROUP BY o.REQUEST_ID
),

orders_with_city AS (
  -- Spec 063 (2026-07-28, Mohan: "where report has been sent out as the denominator ... that way
  -- we don't miss anything"): universe = orders whose REPORT WAS SENT, windowed + bucketed by
  -- REPORT-SENT week/month. Supersedes spec 062's status=6 / COMPLETED_ON bucketing.
  --
  -- WHY (probe 2026-07-28, week 2026-07-20): of 23,921 status=6 orders, 364 had NO report
  -- timestamp — they were in the denominator but could never be golden, and the worker drained
  -- them at no stage, so 376 defect-free orders silently vanished between golden_count (18,882 /
  -- 78.9%) and golden_staged (19,258 / 80.5%). Both numbers rendered in the same card. Requiring
  -- report-sent removes that class entirely: an order in the denominator provably finished.
  --
  -- COST accepted (Mohan 2026-07-28): this BREAKS the spec-062 WBR reconciliation. Probe: 750
  -- orders report in an EARLIER week than they completed, 25 in a LATER one → ~3.3% weekly drift vs
  -- WBR's ~2-order match on COMPLETED_ON. WBR sheet itself is unchanged; only Golden Flow moves.
  -- Only 25/23,921 land later, so settling lag is small — trailing-8-week recompute covers it.
  --
  -- STATUS=6 RETAINED as a guard: report-sent without status=6 would admit orders still in flight.
  -- REPORT_SENT_AT is UTC like the other OMS timestamps → +330 => IST (same convention as
  -- COMPLETED_ON, see file header IST PROBE note).
  SELECT
    o.REQUEST_ID,
    MAX(o.STATUS) AS status,
    DATE(DATEADD('minute', 330, MAX(rs.actual_final_report))) AS completed_ist,
    COALESCE(NULLIF(TRIM(MAX(o.CITY)),''), NULLIF(TRIM(MAX(r.SERVICING_CITY_CODE)),''),
             NULLIF(TRIM(MAX(r.CUSTOMER_ADDRESS_CITY)),''), 'UNKNOWN') AS city,
    TRY_TO_TIMESTAMP_NTZ(MAX(r.CREATED_ON)) AS actual_booked,
    MAX(r.PAID_ON) AS actual_payment_captured,
    CAST(MAX(r.ALNUM_REQUEST_ID) AS VARCHAR) AS alnum_request_id,
    -- Collection mode (spec 063b, Mohan 2026-07-28). Canonical int map from
    -- docs/channel-source-classification.md — LOCKED, never re-derive:
    --   0=At-Home · 1,2=In-Clinic · 3=Camps · 4=ServiceHub
    -- Probe (week 2026-07-20, 23,002 orders): 0→17,821 · 4→2,265 · 2→2,219 · 3→697.
    -- Zero NULLs and value 1 never observed, but 1 stays mapped per canon. No ELSE: an
    -- unmapped future int yields NULL, which the CHECK constraint in mig 184 permits and
    -- the export renders blank — better than silently bucketing it as At-Home.
    CASE MAX(r.COLLECTION_TYPE)
      WHEN 0 THEN 'At-Home'
      WHEN 1 THEN 'In-Clinic'
      WHEN 2 THEN 'In-Clinic'
      WHEN 3 THEN 'Camps'
      WHEN 4 THEN 'ServiceHub'
    END AS collection_typev
  FROM STAGING.PROD_ORDER_DB.ORDERS o
  JOIN STAGING.PROD_ORDER_DB.REQUESTS r ON o.REQUEST_ID = r.ID
  JOIN report_sent rs ON o.REQUEST_ID = rs.REQUEST_ID
  WHERE o.STATUS = 6
    AND DATEADD('minute', 330, rs.actual_final_report) >= '{start_date}'::TIMESTAMP_NTZ
    AND DATEADD('minute', 330, rs.actual_final_report) <  '{end_date}'::TIMESTAMP_NTZ
    AND DATEADD('minute', 330, rs.actual_final_report) <  '{as_of_ist}'::TIMESTAMP_NTZ
  GROUP BY o.REQUEST_ID
),

milestone_arrival_sample AS (
  -- Grain: one collection task per request (request_id + specialist unique in collections).
  -- A reassigned request (FieldSpecialist A descheduled -> B) has >1 task row. task_rank=1 must
  -- be the task that ACTUALLY arrived/completed, NOT the earliest-scheduled one (which
  -- may be the descheduled A with NULL arrival -> would wrongly drop the order from the
  -- denominator). Rank arrived+completed first, then latest arrival. (Mohan grain rule 2026-07-07)
  SELECT
    REQUEST_ID,
    TASK_ARRIVED_DATE_TIME AS actual_arrival,
    TASK_COMPLETED_DATE_TIME AS actual_sample,
    ROW_NUMBER() OVER (
      PARTITION BY REQUEST_ID
      ORDER BY
        CASE WHEN TASK_ARRIVED_DATE_TIME IS NOT NULL
              AND TASK_COMPLETED_DATE_TIME IS NOT NULL THEN 0
             WHEN TASK_ARRIVED_DATE_TIME IS NOT NULL THEN 1
             ELSE 2 END,
        TASK_ARRIVED_DATE_TIME DESC NULLS LAST,
        SCHEDULED_ON DESC
    ) AS task_rank
  FROM STAGING.PROD_ORDER_DB.TASKS
  WHERE TASK_ARRIVED_DATE_TIME IS NOT NULL OR TASK_COMPLETED_DATE_TIME IS NOT NULL
),

-- (spec 062) milestone_lab_received CTE REMOVED — GOLD.LAB.NEW_LABPROCESSING lagged + had a
-- cross-period attribution bug, and report_sent already proves the lab received the sample. It
-- no longer gates golden and nothing else reads it, so the 10-join scan is dropped (YAGNI).

-- (spec 063) milestone_report_sent CTE REMOVED — hoisted to `report_sent` at the top of the file
-- because orders_with_city now WINDOWS on it. Same query, same grain; the final SELECT reads
-- `report_sent rs` directly instead of a second identical scan.

-- Lab-type flags per ORDER (spec 063b, Mohan 2026-07-28). THREE booleans, not one label.
--
-- GRAIN IS THE WHOLE POINT: transaction_logs is LINE-ITEM grain (probe 2026-07-20: max 242 line
-- items on a single order). Joining it raw to the order spine would multiply one order into up to
-- 242 rows and silently inflate every count downstream. This CTE collapses to one row per
-- alnum_request_id BEFORE the join, so the spine's grain is preserved.
--
-- WHY FLAGS, NOT A LABEL: orders genuinely span lab types — 4,327 of 24,034 (18.0%) touch >1
-- distinct lab, and 1,744 (7.3%) touch >1 lab TYPE. Collapsing to a single precedence-ordered
-- label would misrepresent those 1,744 (an order 90% in-house with one outsourced test would
-- read simply "Outsourced"). Mohan chose flags explicitly: "some will have all three or one type".
--
-- Lab-type definition lifted verbatim-in-logic from docs/channel-source-classification.sql:14-18.
-- MAX(CASE...) is the boolean-OR idiom: 1 if ANY line item matched that type.
--
-- ALL THREE FALSE / no row = no transaction_logs match for that order in the window (236 orders,
-- 1.0% in the probe week). That is "no lab data", NOT "in-house". The final SELECT emits NULL for
-- a missing row so the export can tell the two apart.
lab_rollup AS (
  SELECT
    tl.oms_alnum_request_id AS alnum_request_id,
    MAX(CASE WHEN lm.inhouse = 1 THEN 1 ELSE 0 END)                               AS has_inhouse,
    MAX(CASE WHEN lm.lab_name = 'Central Reference Lab' AND lm.inhouse <> 1
             THEN 1 ELSE 0 END)                                                   AS has_national_referral,
    MAX(CASE WHEN lm.id IS NOT NULL AND lm.inhouse <> 1
             AND lm.lab_name <> 'Central Reference Lab'
             THEN 1 ELSE 0 END)                                                   AS has_outsourced
  FROM STAGING.REVENUE_REGISTER.TRANSACTION_LOGS tl
  LEFT JOIN staging.cds.lab_masters lm ON lm.id = tl.lab_id
  -- DATE-BASIS MISMATCH GUARD (adversarial-verify catch, 2026-07-28). This CTE filters on
  -- tl.completion_date, but the spine windows on REPORT_SENT_AT — two different dates on two
  -- different tables. Spec 063 explicitly accepts that ~750 orders/week report in a LATER week
  -- than they completed; with a same-width window those orders fall outside this filter, the
  -- LEFT JOIN yields no row, and they render with NULL lab flags despite counting in the rollup.
  --
  -- Measured before this fix: NULL-lab-flag rate swung 1.07% -> 8.30% across weeks (383 orders
  -- lost lab context in week 2026-07-13) — volatility that a genuine "no lab data" population
  -- would not show. A stable ~1% floor is the real no-lab-row rate (236 orders, probe 2026-07-20).
  --
  -- Fix: widen the lookback so an order whose report lands in-window still finds its line items,
  -- whenever they completed. 30 days matches the settling window the worker already assumes for
  -- late reports/complaints/surveys. The GROUP BY keeps grain at one row per order regardless of
  -- window width, so widening cannot fan out — only the JOIN key decides which orders match.
  -- NO DATE FILTER AT ALL — deliberate, and the second fix to this CTE.
  --
  -- Fix 1 (30-day lookback on tl.completion_date) only half-worked: NULL-lab rate fell from
  -- 8.30% to 8.06% on week 2026-07-13. Probing why revealed the real defect: TRANSACTION_LOGS
  -- .completion_date is EPOCH SECONDS (e.g. 1783077237), not a DATE. Comparing it to
  -- '2026-07-13'::DATE is a type-mismatched comparison that filtered out nearly everything —
  -- the same trap COMPLETED_ON poses elsewhere in this file, where it is correctly wrapped in
  -- TO_TIMESTAMP_NTZ. Probe proof: of 31,727 orders reporting in that week, 31,727 (ALL of them)
  -- exist in TRANSACTION_LOGS; ZERO are genuinely absent. The gap was entirely self-inflicted.
  --
  -- Rather than re-derive the epoch conversion and re-introduce a date-basis mismatch against the
  -- spine's REPORT_SENT_AT window, drop the date predicate. Justification:
  --   • The JOIN key (oms_alnum_request_id) already restricts this CTE's effective scope to the
  --     orders the spine selected — an unmatched TL row costs nothing but a GROUP BY slot.
  --   • Lab identity per order is time-invariant: which lab ran a test does not change by week,
  --     so windowing adds no correctness, only the risk of dropping late/early line items.
  --   • The GROUP BY holds grain at one row per order no matter how many rows are scanned, so
  --     removing the filter CANNOT fan out. Verified below.
  -- Cost: a wider TL scan per period. Acceptable — correctness of the flag beats scan bytes, and
  -- the alternative (epoch math duplicated in two places) is the bug that caused this.
  GROUP BY tl.oms_alnum_request_id
),

g1_reschedule AS (
  SELECT r.ID AS REQUEST_ID, TRUE AS g1
  FROM STAGING.PROD_ORDER_DB.REQUESTS r
  WHERE TRIM(r.RESCHEDULE_REASON) <> ''
    AND r.RESCHEDULE_REASON NOT ILIKE '%Customer initiated%'
    AND r.RESCHEDULE_REASON NOT ILIKE '%Wanted a different time%'
    AND r.RESCHEDULE_REASON NOT ILIKE '%Patient rescheduled%'
    AND r.RESCHEDULE_REASON NOT ILIKE '%Patient request%'
    AND r.RESCHEDULE_REASON NOT ILIKE '%Patient not available%'
    AND r.RESCHEDULE_REASON NOT ILIKE '%PPBS%'
    AND r.RESCHEDULE_REASON NOT ILIKE '%Customer not available%'
    AND r.RESCHEDULE_REASON NOT ILIKE '%Customer Rescheduled%'
    AND r.RESCHEDULE_REASON NOT ILIKE '%Walkin- Directly customer%'
    AND (r.RESCHEDULE_REASON <> 'Order Edit'
         OR (r.RESCHEDULE_REASON = 'Order Edit'
             AND r.SOURCE NOT IN ('Patient App', 'Patient Public Form', 'camp_qr_code', 'Trf App')))
),

g2_cancel AS (
  SELECT DISTINCT t.REQUEST_ID, TRUE AS g2
  FROM STAGING.PROD_ORDER_DB.TASKS t
  WHERE t.TASK_MARKED_DESCHEDULED_TIME IS NOT NULL
    AND TRIM(t.REASSIGNMENT_REASON) <> ''
    AND t.REASSIGNMENT_REASON NOT ILIKE '%Customer%'
    AND t.REASSIGNMENT_REASON NOT ILIKE '%Patient%'
    AND t.REASSIGNMENT_REASON NOT ILIKE '%Walkin%'
),

-- G3 = the company CX arrival OT verdict (Mohan 2026-10-17: "WBR rule, all"). A request is late
-- when ANY of its tasks has CX_OT_FLAG = 0 in GOLD.LOGISTICS.LOGISTICS_ARRIVAL_OT, the table the WBR
-- "Cx Arrival OT% (Inc Cancelled)" row reads (rebuilt within 0.4 pt from 28 Sep). Rules (AnalyticsOwner
-- 2026-10-07): on-demand slot + 5 min, scheduled slot + 10 min, OTP-validated tasks must complete
-- within 30 min, cancelled/rescheduled tasks are scored by bucket; tasks cancelled before assignment
-- (non-DO) carry no flag and never count. Read the numeric flag, never the table's text verdict
-- column: that text contradicts the flag on thousands of rows (probe 2026-10-17). The table is At-Home only, so G3 is FALSE for
-- In-Clinic / Camps / ServiceHub. Keyed on the alnum request id.
g3_arrival_late AS (
  SELECT DISTINCT ao.REQUEST_ID AS alnum_request_id, TRUE AS g3
  FROM GOLD.LOGISTICS.LOGISTICS_ARRIVAL_OT ao
  WHERE ao.CX_OT_FLAG = 0
    AND ao.REQUEST_ID IN (SELECT alnum_request_id FROM orders_with_city)
),

g4_report_late AS (
  SELECT DISTINCT o.REQUEST_ID, TRUE AS g4
  FROM STAGING.PROD_ORDER_DB.ORDERS o
  JOIN STAGING.PROD_LIMS.TEST_DETAILS td ON o.ALNUM_ORDER_ID = td.OMS_ORDER_ID
  WHERE td.REPORT_SENT_AT IS NOT NULL
    AND td.REPORT_ETA IS NOT NULL
    -- G4 late = ETA crossed, NO grace buffer (Mohan 2026-07-07: "just eta crossed").
    AND td.REPORT_SENT_AT > td.REPORT_ETA
),

-- Accession timestamps in NEW_LABPROCESSING are IST; Citadel report stamps are UTC.
-- Collapse duplicate lab rows before joining test details. Conflicting/missing accessions
-- remain unknown, never guessed from report status or another test's timestamp.
lab_accession AS (
  SELECT nlp.ALNUM_ORDER_ID, nlp.ALNUM_TEST_ID,
         MIN(nlp.DEPARTMENT_ENTRY) AS accession,
         MIN(nlp.DEPARTMENT_ENTRY) = MAX(nlp.DEPARTMENT_ENTRY)
           AND SUM(IFF(nlp.DEPARTMENT_ENTRY IS NULL, 1, 0)) = 0 AS accession_valid
  FROM GOLD.LAB.NEW_LABPROCESSING nlp
  WHERE nlp.REQUEST_ID IN (SELECT REQUEST_ID FROM orders_with_city)
  GROUP BY nlp.ALNUM_ORDER_ID, nlp.ALNUM_TEST_ID
),
-- Logistics late per REQUEST (2026-10-17). Source = GOLD.LOGISTICS.LOGISTICS_SLA, the table
-- the WBR "Logistics OT% - At-Home" rows read (rebuilt at request grain, mean diff 0.3 pt). Every
-- sample row carries the data platform's own verdict against its LOGISTIC_TAT:
--   DELAY_FLAG              collected -> lab accession scan (SAMPLE_RECEIVED_TIME)
--   DELAY_FLAG_ON_CONNECTOR collected -> RL connector drop (the source falls back to receipt
--                           when no drop is recorded)
-- Ops moved logistics to the connector drop once RL was live on all routes (FieldOpsDirector 2026-09-23; drop
-- coverage 88-95% from 16 Oct), so each sample's clock is chosen by its own collection time against
-- {connector_drop_from}. Replaces the NEW_LABPROCESSING per-test calc, which also timed onward
-- transfers to referral/outsourced labs. Stamps here are IST (collections peak 06-08h): no +330.
-- Any late sample => late; else unknown if any sample has no collection time or no flag, or the
-- request has no row at all (LEFT JOIN below); else on time. Missing data is never on time.
logistics_flag AS (
  SELECT lp.REQUEST_ID,
    CASE
      WHEN COUNT_IF(CASE WHEN lp.SAMPLE_COLLECTED_ON IS NULL THEN NULL
                         WHEN lp.SAMPLE_COLLECTED_ON >= '{connector_drop_from}'::TIMESTAMP_NTZ
                           THEN lp.DELAY_FLAG_ON_CONNECTOR
                         ELSE lp.DELAY_FLAG END = 1) > 0 THEN TRUE
      WHEN COUNT_IF(CASE WHEN lp.SAMPLE_COLLECTED_ON IS NULL THEN NULL
                         WHEN lp.SAMPLE_COLLECTED_ON >= '{connector_drop_from}'::TIMESTAMP_NTZ
                           THEN lp.DELAY_FLAG_ON_CONNECTOR
                         ELSE lp.DELAY_FLAG END IS NULL) > 0 THEN NULL
      ELSE FALSE
    END AS logistics_late,
    -- D1/D2 diagnostics (Mohan 2026-10-17: "replace d1 d2"): the two legs of the RL chain, measured
    -- only where the connector drop is recorded, each against the sample's own allowance.
    --   D1 transport late: collected -> RL connector drop over LOGISTIC_TAT
    --   D2 accession TAT over ACCESSION_TAT (30 min; Camps 5 h). Collected on/after {accession_dept_from}:
    --      DEPARTMENT_ENTRY - COALESCE(SAMPLE_RECEIVED_TIME, RL_CONNECTOR_DROP_TIME), the data platform's
    --      definition (AnalyticsOwner 2026-10-19, adopted by Mohan 2026-10-26). Earlier samples keep
    --      RL connector drop -> accession scan, measured only where the drop is recorded.
    -- Equality is on time, compared as timestamps so sub-second breaches count (Codex 2026-10-17);
    -- a receipt stamped before the drop is never a wait. Replaces sample->hub /
    -- hub->lab on the FieldSpecialist hub-drop stamp, which stopped being recorded outside Bengaluru in early Oct.
    COUNT_IF(lp.RL_CONNECTOR_DROP_TIME IS NOT NULL AND lp.LOGISTIC_TAT > 0
             AND lp.RL_CONNECTOR_DROP_TIME >= lp.SAMPLE_COLLECTED_ON
             AND lp.RL_CONNECTOR_DROP_TIME > DATEADD('millisecond', lp.LOGISTIC_TAT * 3600000, lp.SAMPLE_COLLECTED_ON)) > 0
      AS d1_transport_late,
    COUNT_IF(CASE WHEN lp.SAMPLE_COLLECTED_ON >= '{accession_dept_from}'::TIMESTAMP_NTZ
                    THEN lp.ACCESSION_TAT > 0
                     AND lp.DEPARTMENT_ENTRY >= COALESCE(lp.SAMPLE_RECEIVED_TIME, lp.RL_CONNECTOR_DROP_TIME)
                     AND lp.DEPARTMENT_ENTRY > DATEADD('millisecond', lp.ACCESSION_TAT * 3600000,
                                                       COALESCE(lp.SAMPLE_RECEIVED_TIME, lp.RL_CONNECTOR_DROP_TIME))
                  ELSE lp.RL_CONNECTOR_DROP_TIME IS NOT NULL AND lp.ACCESSION_TAT > 0
                     AND lp.SAMPLE_RECEIVED_TIME >= lp.RL_CONNECTOR_DROP_TIME
                     AND lp.SAMPLE_RECEIVED_TIME > DATEADD('millisecond', lp.ACCESSION_TAT * 3600000, lp.RL_CONNECTOR_DROP_TIME)
             END) > 0
      AS d2_accession_wait
  FROM GOLD.LOGISTICS.LOGISTICS_SLA lp
  WHERE lp.DELETED_AT IS NULL
    AND lp.REQUEST_ID IN (SELECT REQUEST_ID FROM orders_with_city)
  GROUP BY lp.REQUEST_ID
),
-- DEPARTMENT_ENTRY is TIMESTAMP_TZ (+0530). Report sent/eta after +330 are TIMESTAMP_NTZ IST
-- wall clocks. Comparing NTZ to TZ makes Snowflake shift accession toward UTC and falsely inflate
-- accession→sent past the 3h lab-delay gate (probe 2026-11-30: ~92 min real vs ~902 min grain).
-- Cast accession to Asia/Kolkata NTZ so grain matches evidence/Python IST strings.
lab_test_timing AS (
  SELECT o.REQUEST_ID,
         DATEADD('minute', 330, td.REPORT_SENT_AT) AS sent,
         DATEADD('minute', 330, td.REPORT_ETA) AS eta,
         CONVERT_TIMEZONE('Asia/Kolkata', la.accession)::TIMESTAMP_NTZ AS accession,
         COALESCE(la.accession_valid AND la.accession IS NOT NULL
           AND (td.REPORT_SENT_AT IS NULL
                OR DATEADD('minute', 330, td.REPORT_SENT_AT)
                   >= CONVERT_TIMEZONE('Asia/Kolkata', la.accession)::TIMESTAMP_NTZ), FALSE) AS valid
  FROM STAGING.PROD_ORDER_DB.ORDERS o
  JOIN STAGING.PROD_LIMS.TEST_DETAILS td ON td.OMS_ORDER_ID = o.ALNUM_ORDER_ID
  LEFT JOIN lab_accession la ON la.ALNUM_ORDER_ID = td.OMS_ORDER_ID
                            AND la.ALNUM_TEST_ID = td.CENTRAL_OMS_TEST_ID
  WHERE o.REQUEST_ID IN (SELECT REQUEST_ID FROM orders_with_city)
),
lab_timing_counts AS (
  SELECT REQUEST_ID,
    COALESCE(COUNT_IF(sent IS NULL OR eta IS NULL), 0) AS outcome_unknown,
    COALESCE(COUNT_IF(sent > eta), 0) AS report_late,
    COALESCE(COUNT_IF(sent > eta AND valid AND sent > DATEADD('hour', 3, accession)), 0) AS lab_late,
    COALESCE(COUNT_IF(sent > eta AND valid AND sent <= DATEADD('hour', 3, accession)), 0) AS delivery_late
  FROM lab_test_timing
  GROUP BY REQUEST_ID
),
lab_timing AS (
  SELECT c.REQUEST_ID,
    lf.logistics_late AS late_arrival_lab,
    c.lab_late > 0 AS lab_delay,
    c.report_late > 0 AND c.lab_late = 0 AND c.delivery_late = c.report_late AS delivery_delay,
    c.report_late > 0 AND c.lab_late = 0 AND c.delivery_late <> c.report_late AS timing_unknown,
    COALESCE(lf.logistics_late, FALSE) AND c.report_late = 0 AND c.outcome_unknown = 0 AS saved_by_lab,
    c.lab_late > 0 AND COALESCE(lf.logistics_late, FALSE) AS mixed_delay
  FROM lab_timing_counts c
  LEFT JOIN logistics_flag lf ON lf.REQUEST_ID = c.REQUEST_ID
),

g5_sample_reject AS (
  SELECT DISTINCT o.REQUEST_ID, TRUE AS g5
  FROM STAGING.PROD_ORDER_DB.ORDERS o
  JOIN STAGING.PROD_LIMS.SAMPLE_METADATA sm ON o.ALNUM_ORDER_ID = sm.OMS_ORDER_ID
  WHERE sm.REJECTED_AT IS NOT NULL
    AND sm.DELETED_AT IS NULL
),

scorecard AS (
  -- SPECIALIST_SCORECARD.REQUEST_ID is ALNUM TEXT (v1 F5 lesson) — join on alnum_request_id.
  -- SPECIALIST_NPS scale 1–5 (probe 2026-07-07). Per-metric completion gates per WBR canon
  -- (locked 2026-07-01): prick metrics need only their own question answered.
  SELECT
    es.REQUEST_ID AS alnum_request_id,
    MAX(CASE WHEN es.SPECIALIST_NPS IS NOT NULL THEN 1 ELSE 0 END) AS nps_responded,
    MAX(CASE WHEN es.SPECIALIST_NPS <= 3 THEN 1 ELSE 0 END) AS g7,
    -- g8 has its OWN completion gate (WBR canon 2026-07-01: "prick metrics need only
    -- their own question answered") — its DPMO responder base is g8_responded (prick
    -- question answered), NOT nps_responded. Counting a g8 hit against the NPS base
    -- gives a numerator with rows the denominator lacks (Codex adversarial 2026-07-07).
    MAX(CASE WHEN es.SPECIALIST_NEEDLE_PRICK_EXPERIENCE IS NOT NULL
              OR es.SPECIALIST_PRICK_COUNT IS NOT NULL THEN 1 ELSE 0 END) AS g8_responded,
    MAX(CASE WHEN es.SPECIALIST_NEEDLE_PRICK_EXPERIENCE IN ('HurtsEvenMore','HurtsWholeLot','HurtsWorst')
              OR es.SPECIALIST_PRICK_COUNT = 'MoreThanTwo' THEN 1 ELSE 0 END) AS g8
  FROM GOLD.LOGISTICS.SPECIALIST_SCORECARD es
  WHERE es.TASK_STATUS = 3 AND es.DELETED_AT IS NULL
  GROUP BY es.REQUEST_ID
),

d3_lab_to_report AS (
  SELECT DISTINCT nlp.REQUEST_ID, TRUE AS d3
  FROM GOLD.LAB.NEW_LABPROCESSING nlp
  WHERE nlp.MIN_RECEIVED_TIME IS NOT NULL
    AND (nlp.DOCTOR_APPROVED_AT IS NOT NULL OR nlp.TECH_FIRST_SAVED_AT IS NOT NULL)
    AND DATEDIFF('MINUTE', nlp.MIN_RECEIVED_TIME,
                 COALESCE(nlp.DOCTOR_APPROVED_AT, nlp.TECH_FIRST_SAVED_AT)) > 180
),

channel_base AS (
  -- Spec 062 (2026-07-07): WBR 5-bucket channel (Camp/ServiceHub/Partner/D2C/eClinic), matching
  -- scripts/build_wbr_channel.py:84-100 exactly, so GF channel rows tie to the FieldSpecialist WBR sheet.
  -- Built in two layers: (a) `src` = the canonical docs/channel-source-classification.sql `source`
  -- CASE + collection_typev (collection_type map 4→ServiceHub) + partner_name; (b) the WBR collapse of
  -- those into the 5 buckets. Window bounded to the reporting period by COMPLETION (o.COMPLETED_ON),
  -- matching the spine, not booking.
  SELECT
    src.oms_alnum_request_id AS alnum_request_id,
    CASE
      WHEN src.source = 'Camp' THEN 'Camp'
      WHEN src.collection_typev = 'ServiceHub' OR src.partner_name ILIKE 'ServiceHub%' THEN 'ServiceHub'
      WHEN src.source IN ('Partner','B2B Partner','Pharmacy') THEN 'Partner'
      WHEN src.source = 'D2C' THEN 'D2C'
      ELSE 'eClinic'
    END AS channel
  FROM (
    SELECT
      tl.oms_alnum_request_id,
      p.partner_name,
      CASE r.collection_type
        WHEN 4 THEN 'ServiceHub' WHEN 3 THEN 'Camps' WHEN 2 THEN 'In-Clinic'
        WHEN 1 THEN 'In-Clinic' WHEN 0 THEN 'At-Home' END AS collection_typev,
      CASE
        WHEN r.camp_id != 0 THEN 'Camp'
        WHEN p.id = 250 AND r.servicing_city_code = 'BLR' THEN 'Camp'
        WHEN LOWER(p.partner_name) LIKE '%standard%' THEN 'D2C'
        WHEN (p.id, p.changed_city) IN (
          (2240,'GGN'), (1047,'NOA'), (749,'BLR'), (1514,'NDM'),
          (2248,'GGN'), (1055,'NOA'), (1503,'NDM'), (1551,'NDM'), (1195,'HYD')
        ) THEN 'Affiliate Marketing'
        WHEN (p.id, p.changed_city) IN (
          (2261,'GGN'), (726,'BLR'), (1064,'NOA'), (1541,'NDM'), (1197,'HYD')
        ) THEN 'D2C'
        WHEN p.id != 0 AND p.category = 'partner' AND p.sub_category = 'pharmacy' THEN 'Pharmacy'
        WHEN p.id != 0 AND p.category IN ('partner', 'internal') THEN 'Partner'
        WHEN p.id != 0 AND r.source = 'partner_api' THEN 'Partner'
        WHEN p.id != 0 AND p.category = 'b2c' THEN 'B2C'
        WHEN p.id != 0 AND p.category = 'b2b' THEN 'B2B Partner'
        WHEN d.is_consultant = TRUE THEN 'Consultant'
        WHEN (tl.doctor_id IS NOT NULL AND tl.doctor_id != 0) OR r.source = 'Doctor App' THEN 'B2C Not tagged'
        ELSE 'D2C'
      END AS source
    FROM (
      SELECT * FROM STAGING.REVENUE_REGISTER.TRANSACTION_LOGS
      WHERE transaction_type != 'interlab_transfer'
    ) tl
    INNER JOIN STAGING.PROD_ORDER_DB.ORDERS o ON o.alnum_order_id = tl.oms_alnum_order_id AND o.status = 6
    INNER JOIN STAGING.PROD_ORDER_DB.REQUESTS r ON r.alnum_request_id = tl.oms_alnum_request_id
    LEFT JOIN (
      SELECT *, CASE WHEN home_city = 'DEL' THEN 'GGN' ELSE home_city END AS changed_city
      FROM STAGING.PROD_PARTNER_API.PARTNERS
    ) p ON p.id = tl.partner_id
    LEFT JOIN STAGING.PROD_HEALTH_API.DOCTORS d ON d.id = tl.doctor_id
    WHERE o.COMPLETED_ON IS NOT NULL
      AND DATEADD('minute', 330, TO_TIMESTAMP_NTZ(o.COMPLETED_ON)) >= '{start_date}'::TIMESTAMP_NTZ
      AND DATEADD('minute', 330, TO_TIMESTAMP_NTZ(o.COMPLETED_ON)) <  '{end_date}'::TIMESTAMP_NTZ
  ) src
),

channel_map AS (
  -- One channel per request_id via WBR priority collapse (Camp>ServiceHub>Partner>D2C>eClinic) —
  -- a request producing rows in >1 bucket resolves to the highest-priority one.
  SELECT alnum_request_id, channel
  FROM channel_base
  QUALIFY ROW_NUMBER() OVER (
    PARTITION BY alnum_request_id
    ORDER BY CASE channel WHEN 'Camp' THEN 1 WHEN 'ServiceHub' THEN 2
                          WHEN 'Partner' THEN 3 WHEN 'D2C' THEN 4 ELSE 5 END
  ) = 1
)

SELECT
  owc.REQUEST_ID,
  owc.alnum_request_id                                    AS ALNUM_REQUEST_ID,
  owc.completed_ist                                       AS COMPLETED_IST,
  owc.city                                                AS CITY,
  COALESCE(cm.channel, 'eClinic')                         AS CHANNEL,
  -- Spec 063: denominator = every order whose REPORT WAS SENT. The spine filters status=6 AND
  -- joins report_sent, so IS_DENOMINATOR is unconditionally TRUE for every row that survives.
  TRUE                                                    AS IS_DENOMINATOR,
  -- ALL_MILESTONES is now TRUE BY CONSTRUCTION: the only surviving gate is report-sent, and the
  -- spine already requires it. Kept as an explicit column so the worker contract, order_detail
  -- schema, and _G_ORDER_COLS positional zip are unchanged (GF V-16 alias-order guard).
  --
  -- FOUR milestones deliberately EXCLUDED from the golden gate — all four are DATA-CAPTURE gaps,
  -- not customer-experience failures. Failing an order on a missing internal timestamp punishes
  -- the ops-logging pipeline, not the customer's journey:
  --   • PAYMENT (PAID_ON) [spec 062]: NULL for ~23% of completed orders — Partner/ServiceHub/Camp are
  --     paid-by-group, no per-order timestamp. (Dragged June golden 75%→61%.)
  --   • LAB-RECEIVED (mlr) [spec 062]: GOLD.LAB.NEW_LABPROCESSING LAGS (39% NULL on the current
  --     week while 98% already have a report) + cross-period-attribution bug. report_sent is the
  --     downstream PROOF the lab received the sample. (Dragged provisional week to 48% golden.)
  --   • ARRIVAL (TASK_ARRIVED_DATE_TIME) [spec 063]: NULL for 125 of 23,921 in the 2026-07-20
  --     probe, concentrated in group-collection flows (Camp logs the group, not the per-order
  --     journey — Camp is 6/6 arrival+sample NULL on the same orders yet 0/501 missing a report).
  --   • SAMPLE (TASK_COMPLETED_DATE_TIME) [spec 063]: NULL for 38 of 23,921, same group-collection
  --     cause (ServiceHub skews highest at 15 of its 48 gaps).
  -- Together arrival+sample would fail ~163 orders/week on logging gaps alone. Same reasoning that
  -- retired payment + lab-received; report_sent subsumes all four (you cannot send a report
  -- without having arrived, collected, and processed the sample).
  TRUE                                                    AS ALL_MILESTONES,
  COALESCE(g1.g1, FALSE)                                  AS G1_RESCHEDULE,
  COALESCE(g2.g2, FALSE)                                  AS G2_CANCEL,
  COALESCE(g3.g3, FALSE)                                  AS G3_ARRIVAL_LATE,
  COALESCE(g4.g4, FALSE)                                  AS G4_REPORT_LATE,
  COALESCE(g5.g5, FALSE)                                  AS G5_SAMPLE_REJECT,
  COALESCE(sc.g7, 0) = 1                                  AS G7_NPS_DETRACTOR,
  COALESCE(sc.g8, 0) = 1                                  AS G8_PAINFUL_PRICK,
  COALESCE(sc.nps_responded, 0) = 1                       AS NPS_RESPONDED,
  COALESCE(sc.g8_responded, 0) = 1                        AS G8_RESPONDED,
  COALESCE(lfd.d1_transport_late, FALSE)                 AS D1_TRANSPORT_LATE,
  COALESCE(lfd.d2_accession_wait, FALSE)                 AS D2_ACCESSION_WAIT,
  COALESCE(d3.d3, FALSE)                                  AS D3_LAB_TO_REPORT,
  -- Spec 063b drilldown columns. APPENDED AT THE END — _G_ORDER_COLS in golden_flow_sync.py is a
  -- POSITIONAL zip over these aliases (GF V-16, feedback_positional_zip_needs_alias_guard), so
  -- inserting anywhere else silently shifts every downstream field. New columns go last, always.
  owc.collection_typev                                    AS COLLECTION_TYPE,
  -- NULL (not FALSE) when the order has no transaction_logs row: "no lab data" is a distinct
  -- state from "no in-house lab involved", and the export must not conflate them.
  CASE WHEN lr.alnum_request_id IS NULL THEN NULL ELSE lr.has_inhouse = 1 END
                                                          AS HAS_INHOUSE,
  CASE WHEN lr.alnum_request_id IS NULL THEN NULL ELSE lr.has_national_referral = 1 END
                                                          AS HAS_NATIONAL_REFERRAL,
  CASE WHEN lr.alnum_request_id IS NULL THEN NULL ELSE lr.has_outsourced = 1 END
                                                          AS HAS_OUTSOURCED,
  lt.late_arrival_lab AS LATE_ARRIVAL_LAB,
  lt.lab_delay AS LAB_DELAY,
  lt.delivery_delay AS DELIVERY_DELAY,
  lt.saved_by_lab AS SAVED_BY_LAB,
  lt.timing_unknown AS TIMING_UNKNOWN,
  lt.mixed_delay AS MIXED_DELAY
FROM orders_with_city owc
LEFT JOIN lab_timing lt ON owc.REQUEST_ID = lt.REQUEST_ID
LEFT JOIN lab_rollup lr ON owc.alnum_request_id = lr.alnum_request_id
-- (spec 063) milestone_arrival_sample + milestone_report_sent joins REMOVED. ALL_MILESTONES no
-- longer reads arrival/sample (retired from the golden gate — see the column comment above), and
-- report-sent is enforced in the spine via `report_sent`. The milestone_arrival_sample CTE is
-- retained (unreferenced here; nothing reads TASKS arrival any more). Deleting it belongs to a
-- separate change, not this one.
LEFT JOIN g1_reschedule  g1 ON owc.REQUEST_ID = g1.REQUEST_ID
LEFT JOIN g2_cancel      g2 ON owc.REQUEST_ID = g2.REQUEST_ID
LEFT JOIN g3_arrival_late g3 ON owc.alnum_request_id = g3.alnum_request_id
LEFT JOIN g4_report_late g4 ON owc.REQUEST_ID = g4.REQUEST_ID
LEFT JOIN g5_sample_reject g5 ON owc.REQUEST_ID = g5.REQUEST_ID
LEFT JOIN scorecard      sc ON owc.alnum_request_id = sc.alnum_request_id
LEFT JOIN channel_map    cm ON owc.alnum_request_id = cm.alnum_request_id
LEFT JOIN logistics_flag lfd ON owc.REQUEST_ID = lfd.REQUEST_ID
LEFT JOIN d3_lab_to_report d3 ON owc.REQUEST_ID = d3.REQUEST_ID
