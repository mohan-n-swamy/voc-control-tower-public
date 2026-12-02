-- Native TIMESTAMP_NTZ values bypass string formatting to retain nanoseconds.
-- String/VARIANT-string sources retain safe parsing; invalid strings become NULL.
-- Snapshot evidence for Golden Flow: one JSON array per request, independent source rows.
-- Template parameters: {request_ids}, a validated comma-separated numeric ID list, and
-- {connector_drop_from}, the IST logistics clock switch (CONNECTOR_DROP_FROM_IST in src/lib/golden_flow_evidence.py).
-- GOLD.LOGISTICS.LOGISTICS_SLA and LOGISTICS_ARRIVAL_OT stamps are IST (probe 2026-10-17): no +330.
-- No late-only, deleted-row, task-status or sample-status filters: exclusions stay auditable.
-- OMS/Citadel and raw feedback stamps are UTC; NEW_LABPROCESSING is already IST.
-- 2026-09-21 live probe: lab collection minus OMS task completion = 330m in 239,574 rows.
-- Lab optional unverified deleted/rejected/schedule stamps omitted; sample_metadata supplies UTC rejection.
-- Scorecard scheduled_on is IST; survey stamps match raw FEEDBACK.FEEDBACKS UTC stamps.
-- Survey UTC convention: src/workers/scorecard_sync.py _to_dt (HYD1002036 case study).
-- No audit history is invented: request reschedule reason is the source's current snapshot.
WITH requests AS (
 SELECT * FROM STAGING.PROD_ORDER_DB.REQUESTS WHERE ID IN ({request_ids})
), orders AS (
 SELECT o.* FROM STAGING.PROD_ORDER_DB.ORDERS o WHERE o.REQUEST_ID IN ({request_ids})
), lab AS (
 SELECT * FROM GOLD.LAB.NEW_LABPROCESSING WHERE REQUEST_ID IN ({request_ids})
), accession AS (
 SELECT ALNUM_ORDER_ID, ALNUM_TEST_ID, MIN(DEPARTMENT_ENTRY) AS accession,
  MIN(DEPARTMENT_ENTRY) = MAX(DEPARTMENT_ENTRY)
   AND SUM(IFF(DEPARTMENT_ENTRY IS NULL, 1, 0)) = 0 AS accession_valid
 FROM lab GROUP BY ALNUM_ORDER_ID, ALNUM_TEST_ID
), logistics AS (
 SELECT * FROM GOLD.LOGISTICS.LOGISTICS_SLA WHERE REQUEST_ID IN ({request_ids})
), events AS (
SELECT r.ID AS REQUEST_ID, OBJECT_CONSTRUCT_KEEP_NULL(
   'row_kind', 'request',
   'source_table', 'STAGING.PROD_ORDER_DB.REQUESTS',
   'source_id', TO_VARCHAR(r.ID),
   'source_alnum_request_id', r.ALNUM_REQUEST_ID,
   'status', r.STATUS,
   'source', r.SOURCE,
   'reschedule_reason', r.RESCHEDULE_REASON,
   'cancellation_reason', r.CANCELLATION_REASON,
   'source_collection_type_code', r.COLLECTION_TYPE,
   'created_on_ist', TO_CHAR(DATEADD('minute',330,COALESCE(AS_TIMESTAMP_NTZ(TO_VARIANT(r.CREATED_ON)), TRY_TO_TIMESTAMP_NTZ(TO_VARCHAR(r.CREATED_ON)))), 'YYYY-MM-DD"T"HH24:MI:SS.FF9') || '+05:30',
   'scheduled_on_ist', TO_CHAR(DATEADD('minute',330,COALESCE(AS_TIMESTAMP_NTZ(TO_VARIANT(r.SCHEDULED_ON)), TRY_TO_TIMESTAMP_NTZ(TO_VARCHAR(r.SCHEDULED_ON)))), 'YYYY-MM-DD"T"HH24:MI:SS.FF9') || '+05:30',
   'completed_on_ist', TO_CHAR(DATEADD('minute',330,COALESCE(AS_TIMESTAMP_NTZ(TO_VARIANT(r.COMPLETED_ON)), TRY_TO_TIMESTAMP_NTZ(TO_VARCHAR(r.COMPLETED_ON)))), 'YYYY-MM-DD"T"HH24:MI:SS.FF9') || '+05:30',
   'cancelled_on_ist', TO_CHAR(DATEADD('minute',330,COALESCE(AS_TIMESTAMP_NTZ(TO_VARIANT(r.CANCELLED_ON)), TRY_TO_TIMESTAMP_NTZ(TO_VARCHAR(r.CANCELLED_ON)))), 'YYYY-MM-DD"T"HH24:MI:SS.FF9') || '+05:30',
   'paid_on_ist', TO_CHAR(DATEADD('minute',330,COALESCE(AS_TIMESTAMP_NTZ(TO_VARIANT(r.PAID_ON)), TRY_TO_TIMESTAMP_NTZ(TO_VARCHAR(r.PAID_ON)))), 'YYYY-MM-DD"T"HH24:MI:SS.FF9') || '+05:30',
   'deleted_on_ist', TO_CHAR(DATEADD('minute',330,COALESCE(AS_TIMESTAMP_NTZ(TO_VARIANT(r.DELETED_ON)), TRY_TO_TIMESTAMP_NTZ(TO_VARCHAR(r.DELETED_ON)))), 'YYYY-MM-DD"T"HH24:MI:SS.FF9') || '+05:30',
   'reschedule_history_scope', 'current request snapshot; task rows retain schedule attempts',
   'g1_reschedule', COALESCE((TRIM(r.RESCHEDULE_REASON) <> ''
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
             AND r.SOURCE NOT IN ('Patient App', 'Patient Public Form', 'camp_qr_code', 'Trf App')))),FALSE)
 ) AS evidence
 FROM requests r
UNION ALL
SELECT t.REQUEST_ID AS REQUEST_ID, OBJECT_CONSTRUCT_KEEP_NULL(
   'row_kind', 'task',
   'source_table', 'STAGING.PROD_ORDER_DB.TASKS',
   'source_id', TO_VARCHAR(t.ID),
   'external_task_id', t.EXTERNAL_TASK_ID,
   'specialist_id', t.SPECIALIST_ID,
   'task_status', t.TASK_STATUS,
   'is_current_task', t.IS_CURRENT_TASK,
   'is_additional_task', t.IS_ADDITIONAL_TASK,
   'reassignment_reason', t.REASSIGNMENT_REASON,
   'hub_name', t.HUB_NAME,
   'created_on_ist', TO_CHAR(DATEADD('minute',330,COALESCE(AS_TIMESTAMP_NTZ(TO_VARIANT(t.CREATED_ON)), TRY_TO_TIMESTAMP_NTZ(TO_VARCHAR(t.CREATED_ON)))), 'YYYY-MM-DD"T"HH24:MI:SS.FF9') || '+05:30',
   'scheduled_on_ist', TO_CHAR(DATEADD('minute',330,COALESCE(AS_TIMESTAMP_NTZ(TO_VARIANT(t.SCHEDULED_ON)), TRY_TO_TIMESTAMP_NTZ(TO_VARCHAR(t.SCHEDULED_ON)))), 'YYYY-MM-DD"T"HH24:MI:SS.FF9') || '+05:30',
   'task_arrived_date_time_ist', TO_CHAR(DATEADD('minute',330,COALESCE(AS_TIMESTAMP_NTZ(TO_VARIANT(t.TASK_ARRIVED_DATE_TIME)), TRY_TO_TIMESTAMP_NTZ(TO_VARCHAR(t.TASK_ARRIVED_DATE_TIME)))), 'YYYY-MM-DD"T"HH24:MI:SS.FF9') || '+05:30',
   'task_started_date_time_ist', TO_CHAR(DATEADD('minute',330,COALESCE(AS_TIMESTAMP_NTZ(TO_VARIANT(t.TASK_STARTED_DATE_TIME)), TRY_TO_TIMESTAMP_NTZ(TO_VARCHAR(t.TASK_STARTED_DATE_TIME)))), 'YYYY-MM-DD"T"HH24:MI:SS.FF9') || '+05:30',
   'task_acknowledged_date_time_ist', TO_CHAR(DATEADD('minute',330,COALESCE(AS_TIMESTAMP_NTZ(TO_VARIANT(t.TASK_ACKNOWLEDGED_DATE_TIME)), TRY_TO_TIMESTAMP_NTZ(TO_VARCHAR(t.TASK_ACKNOWLEDGED_DATE_TIME)))), 'YYYY-MM-DD"T"HH24:MI:SS.FF9') || '+05:30',
   'task_completed_date_time_ist', TO_CHAR(DATEADD('minute',330,COALESCE(AS_TIMESTAMP_NTZ(TO_VARIANT(t.TASK_COMPLETED_DATE_TIME)), TRY_TO_TIMESTAMP_NTZ(TO_VARCHAR(t.TASK_COMPLETED_DATE_TIME)))), 'YYYY-MM-DD"T"HH24:MI:SS.FF9') || '+05:30',
   'task_marked_descheduled_time_ist', TO_CHAR(DATEADD('minute',330,COALESCE(AS_TIMESTAMP_NTZ(TO_VARIANT(t.TASK_MARKED_DESCHEDULED_TIME)), TRY_TO_TIMESTAMP_NTZ(TO_VARCHAR(t.TASK_MARKED_DESCHEDULED_TIME)))), 'YYYY-MM-DD"T"HH24:MI:SS.FF9') || '+05:30',
   'deleted_on_ist', TO_CHAR(DATEADD('minute',330,COALESCE(AS_TIMESTAMP_NTZ(TO_VARIANT(t.DELETED_ON)), TRY_TO_TIMESTAMP_NTZ(TO_VARCHAR(t.DELETED_ON)))), 'YYYY-MM-DD"T"HH24:MI:SS.FF9') || '+05:30',
   'g2_cancel', COALESCE(t.TASK_MARKED_DESCHEDULED_TIME IS NOT NULL AND TRIM(t.REASSIGNMENT_REASON) <> '' AND t.REASSIGNMENT_REASON NOT ILIKE '%Customer%' AND t.REASSIGNMENT_REASON NOT ILIKE '%Patient%' AND t.REASSIGNMENT_REASON NOT ILIKE '%Walkin%',FALSE)
 ) AS evidence
 FROM STAGING.PROD_ORDER_DB.TASKS t
 WHERE t.REQUEST_ID IN ({request_ids})
UNION ALL
SELECT o.REQUEST_ID AS REQUEST_ID, OBJECT_CONSTRUCT_KEEP_NULL(
   'row_kind', 'report_test',
   'source_table', 'STAGING.PROD_LIMS.TEST_DETAILS',
   'source_id', TO_VARCHAR(td.ID),
   'oms_order_id', td.OMS_ORDER_ID,
   'oms_test_id', td.OMS_TEST_ID,
   'central_oms_test_id', td.CENTRAL_OMS_TEST_ID,
   'master_test_id', td.MASTER_TEST_ID,
   'test_name', td.TEST_NAME,
   'status', td.STATUS,
   'report_status', td.REPORT_STATUS,
   'lab_id', td.LAB_ID,
   'processing_lab_id', td.PROCESSING_LAB_ID,
   'lab_tat', td.LAB_TAT,
   'is_duplicate', td.IS_DUPLICATE,
   'is_amended', td.IS_AMENDED,
   'report_eta_ist', TO_CHAR(DATEADD('minute',330,COALESCE(AS_TIMESTAMP_NTZ(TO_VARIANT(td.REPORT_ETA)), TRY_TO_TIMESTAMP_NTZ(TO_VARCHAR(td.REPORT_ETA)))), 'YYYY-MM-DD"T"HH24:MI:SS.FF9') || '+05:30',
   'report_sent_at_ist', TO_CHAR(DATEADD('minute',330,COALESCE(AS_TIMESTAMP_NTZ(TO_VARIANT(td.REPORT_SENT_AT)), TRY_TO_TIMESTAMP_NTZ(TO_VARCHAR(td.REPORT_SENT_AT)))), 'YYYY-MM-DD"T"HH24:MI:SS.FF9') || '+05:30',
   'lab_eta_ist', TO_CHAR(DATEADD('minute',330,COALESCE(AS_TIMESTAMP_NTZ(TO_VARIANT(td.LAB_ETA)), TRY_TO_TIMESTAMP_NTZ(TO_VARCHAR(td.LAB_ETA)))), 'YYYY-MM-DD"T"HH24:MI:SS.FF9') || '+05:30',
   'created_at_ist', TO_CHAR(DATEADD('minute',330,COALESCE(AS_TIMESTAMP_NTZ(TO_VARIANT(td.CREATED_AT)), TRY_TO_TIMESTAMP_NTZ(TO_VARCHAR(td.CREATED_AT)))), 'YYYY-MM-DD"T"HH24:MI:SS.FF9') || '+05:30',
   'updated_at_ist', TO_CHAR(DATEADD('minute',330,COALESCE(AS_TIMESTAMP_NTZ(TO_VARIANT(td.UPDATED_AT)), TRY_TO_TIMESTAMP_NTZ(TO_VARCHAR(td.UPDATED_AT)))), 'YYYY-MM-DD"T"HH24:MI:SS.FF9') || '+05:30',
   'deleted_at_ist', TO_CHAR(DATEADD('minute',330,COALESCE(AS_TIMESTAMP_NTZ(TO_VARIANT(td.DELETED_AT)), TRY_TO_TIMESTAMP_NTZ(TO_VARCHAR(td.DELETED_AT)))), 'YYYY-MM-DD"T"HH24:MI:SS.FF9') || '+05:30',
   'order_status', o.STATUS,
   'processing_lab_name', lm.LAB_NAME,
   'processing_lab_inhouse', lm.INHOUSE,
   'processing_lab_type', CASE WHEN lm.INHOUSE=1 THEN 'In-house' WHEN lm.LAB_NAME='Central Reference Lab' AND lm.INHOUSE<>1 THEN 'National Referral' WHEN lm.ID IS NOT NULL AND lm.INHOUSE<>1 AND lm.LAB_NAME<>'Central Reference Lab' THEN 'Outsourced' END,
   'accession_ist', TO_CHAR(COALESCE(AS_TIMESTAMP_NTZ(TO_VARIANT(a.accession)), TRY_TO_TIMESTAMP_NTZ(TO_VARCHAR(a.accession))), 'YYYY-MM-DD"T"HH24:MI:SS.FF9') || '+05:30',
   'accession_valid', COALESCE(a.accession_valid AND a.accession IS NOT NULL AND (td.REPORT_SENT_AT IS NULL OR DATEADD('minute',330,td.REPORT_SENT_AT)>=a.accession),FALSE),
   'accession_source_consistent', a.accession_valid,
   'lab_arrival_cutoff_ist', TO_CHAR(COALESCE(AS_TIMESTAMP_NTZ(TO_VARIANT(DATEADD('hour',-3,DATEADD('minute',330,td.REPORT_ETA)))), TRY_TO_TIMESTAMP_NTZ(TO_VARCHAR(DATEADD('hour',-3,DATEADD('minute',330,td.REPORT_ETA))))), 'YYYY-MM-DD"T"HH24:MI:SS.FF9') || '+05:30',
   'lab_processing_deadline_ist', TO_CHAR(COALESCE(AS_TIMESTAMP_NTZ(TO_VARIANT(DATEADD('hour',3,a.accession))), TRY_TO_TIMESTAMP_NTZ(TO_VARCHAR(DATEADD('hour',3,a.accession)))), 'YYYY-MM-DD"T"HH24:MI:SS.FF9') || '+05:30',
   'lab_processing_threshold_minutes', 180,
   'report_delay_seconds', DATEDIFF('second',td.REPORT_ETA,td.REPORT_SENT_AT),
   'report_delay_minutes', DATEDIFF('minute',td.REPORT_ETA,td.REPORT_SENT_AT),
   'accession_delay_seconds', DATEDIFF('nanosecond',DATEADD('hour',-3,DATEADD('minute',330,td.REPORT_ETA)),a.accession) / 1000000000.0,
   'accession_to_report_seconds', DATEDIFF('nanosecond',a.accession,DATEADD('minute',330,td.REPORT_SENT_AT)) / 1000000000.0,
   'accession_to_report_minutes', DATEDIFF('minute',a.accession,DATEADD('minute',330,td.REPORT_SENT_AT)),
   'g4_report_late', COALESCE(td.REPORT_SENT_AT>td.REPORT_ETA,FALSE)
 ) AS evidence
 FROM orders o JOIN STAGING.PROD_LIMS.TEST_DETAILS td ON o.ALNUM_ORDER_ID=td.OMS_ORDER_ID
 LEFT JOIN accession a ON a.ALNUM_ORDER_ID=td.OMS_ORDER_ID AND a.ALNUM_TEST_ID=td.CENTRAL_OMS_TEST_ID
 LEFT JOIN STAGING.CDS.LAB_MASTERS lm ON lm.ID=td.PROCESSING_LAB_ID
UNION ALL
SELECT n.REQUEST_ID AS REQUEST_ID, OBJECT_CONSTRUCT_KEEP_NULL(
   'row_kind', 'lab_sample_attempt',
   'source_table', 'GOLD.LAB.NEW_LABPROCESSING',
   'source_id', TO_VARCHAR(CONCAT_WS(':',COALESCE(TO_VARCHAR(n.ORDER_ID),''),COALESCE(TO_VARCHAR(n.TEST_ID),''),COALESCE(TO_VARCHAR(n.SAMPLE_ID),''),COALESCE(TO_VARCHAR(n.COLLECTION_SEQ),''),COALESCE(TO_VARCHAR(n.TASK_ID),''))),
   'order_id', n.ORDER_ID,
   'alnum_order_id', n.ALNUM_ORDER_ID,
   'test_id', n.TEST_ID,
   'alnum_test_id', n.ALNUM_TEST_ID,
   'test_name', n.TEST_NAME,
   'master_test_id', n.MASTER_TEST_ID,
   'collection_seq', n.COLLECTION_SEQ,
   'sample_id', n.SAMPLE_ID,
   'citadel_sample_id', n.CITADEL_SAMPLE_ID,
   'parent_sample_id', n.PARENT_SAMPLE_ID,
   'sample_number', n.SAMPLE_NUMBER,
   'sample_status', n.SAMPLE_STATUS,
   'source_deleted', n.DELETED_AT IS NOT NULL,
   'task_id', n.TASK_ID,
   'sched_task_id', n.SCHED_TASK_ID,
   'external_task_id', n.EXTERNAL_TASK_ID,
   'lab_name', n.LAB_NAME,
   'lab_type', n.LAB_TYPE,
   'lab_type_categories', n.LAB_TYPE_CATEGORIES,
   'servicing_lab_id', n.SERVICING_LAB_ID,
   'destination_lab_id', n.DESTINATION_LAB_ID,
   'hub_name', n.HUB_NAME,
   'city_code', n.CITY_CODE,
   'source_collection_type', n.COLLECTION_TYPE,
   'partner_id', n.PARTNER_ID,
   'partner_name', n.PARTNER_NAME,
   'department', n.DEPARTMENT,
   'status', n.STATUS,
   'accession_tat', n.ACCESSION_TAT,
   'logistic_tat', n.LOGISTIC_TAT,
   'processing_tat', n.PROCESSING_TAT,
   'lab_tat', n.LAB_TAT,
   'doctor_tat', n.DOCTOR_TAT,
   'report_completion_tat', n.REPORT_COMPLETION_TAT,
   'processing_time', n.PROCESSING_TIME,
   'lab_time', n.LAB_TIME,
   'logistic_time', n.LOGISTIC_TIME,
   'sample_collected_on_ist', TO_CHAR(COALESCE(AS_TIMESTAMP_NTZ(TO_VARIANT(n.SAMPLE_COLLECTED_ON)), TRY_TO_TIMESTAMP_NTZ(TO_VARCHAR(n.SAMPLE_COLLECTED_ON))), 'YYYY-MM-DD"T"HH24:MI:SS.FF9') || '+05:30',
   'specialist_dropped_at_ist', TO_CHAR(COALESCE(AS_TIMESTAMP_NTZ(TO_VARIANT(n.SPECIALIST_DROPPED_AT)), TRY_TO_TIMESTAMP_NTZ(TO_VARCHAR(n.SPECIALIST_DROPPED_AT))), 'YYYY-MM-DD"T"HH24:MI:SS.FF9') || '+05:30',
   'connector_pickup_at_ist', TO_CHAR(COALESCE(AS_TIMESTAMP_NTZ(TO_VARIANT(n.CONNECTOR_PICKUP_AT)), TRY_TO_TIMESTAMP_NTZ(TO_VARCHAR(n.CONNECTOR_PICKUP_AT))), 'YYYY-MM-DD"T"HH24:MI:SS.FF9') || '+05:30',
   'connector_drop_time_fd_ist', TO_CHAR(COALESCE(AS_TIMESTAMP_NTZ(TO_VARIANT(n.CONNECTOR_DROP_TIME_FD)), TRY_TO_TIMESTAMP_NTZ(TO_VARCHAR(n.CONNECTOR_DROP_TIME_FD))), 'YYYY-MM-DD"T"HH24:MI:SS.FF9') || '+05:30',
   'sample_received_time_ist', TO_CHAR(COALESCE(AS_TIMESTAMP_NTZ(TO_VARIANT(n.SAMPLE_RECEIVED_TIME)), TRY_TO_TIMESTAMP_NTZ(TO_VARCHAR(n.SAMPLE_RECEIVED_TIME))), 'YYYY-MM-DD"T"HH24:MI:SS.FF9') || '+05:30',
   'min_received_time_ist', TO_CHAR(COALESCE(AS_TIMESTAMP_NTZ(TO_VARIANT(n.MIN_RECEIVED_TIME)), TRY_TO_TIMESTAMP_NTZ(TO_VARCHAR(n.MIN_RECEIVED_TIME))), 'YYYY-MM-DD"T"HH24:MI:SS.FF9') || '+05:30',
   'department_entry_ist', TO_CHAR(COALESCE(AS_TIMESTAMP_NTZ(TO_VARIANT(n.DEPARTMENT_ENTRY)), TRY_TO_TIMESTAMP_NTZ(TO_VARCHAR(n.DEPARTMENT_ENTRY))), 'YYYY-MM-DD"T"HH24:MI:SS.FF9') || '+05:30',
   'tech_first_saved_at_ist', TO_CHAR(COALESCE(AS_TIMESTAMP_NTZ(TO_VARIANT(n.TECH_FIRST_SAVED_AT)), TRY_TO_TIMESTAMP_NTZ(TO_VARCHAR(n.TECH_FIRST_SAVED_AT))), 'YYYY-MM-DD"T"HH24:MI:SS.FF9') || '+05:30',
   'doctor_approved_at_ist', TO_CHAR(COALESCE(AS_TIMESTAMP_NTZ(TO_VARIANT(n.DOCTOR_APPROVED_AT)), TRY_TO_TIMESTAMP_NTZ(TO_VARCHAR(n.DOCTOR_APPROVED_AT))), 'YYYY-MM-DD"T"HH24:MI:SS.FF9') || '+05:30',
   'order_completion_time_ist', TO_CHAR(COALESCE(AS_TIMESTAMP_NTZ(TO_VARIANT(n.ORDER_COMPLETION_TIME)), TRY_TO_TIMESTAMP_NTZ(TO_VARCHAR(n.ORDER_COMPLETION_TIME))), 'YYYY-MM-DD"T"HH24:MI:SS.FF9') || '+05:30',
   'completed_on_ist', TO_CHAR(COALESCE(AS_TIMESTAMP_NTZ(TO_VARIANT(n.COMPLETED_ON)), TRY_TO_TIMESTAMP_NTZ(TO_VARCHAR(n.COMPLETED_ON))), 'YYYY-MM-DD"T"HH24:MI:SS.FF9') || '+05:30',
   'sample_transferred_time_ist', TO_CHAR(COALESCE(AS_TIMESTAMP_NTZ(TO_VARIANT(n.SAMPLE_TRANSFERRED_TIME)), TRY_TO_TIMESTAMP_NTZ(TO_VARCHAR(n.SAMPLE_TRANSFERRED_TIME))), 'YYYY-MM-DD"T"HH24:MI:SS.FF9') || '+05:30',
   'lab_processing_elapsed_minutes', DATEDIFF('nanosecond',n.DEPARTMENT_ENTRY,n.TECH_FIRST_SAVED_AT) / 60000000000.0,
   'approval_elapsed_minutes', DATEDIFF('nanosecond',n.TECH_FIRST_SAVED_AT,n.DOCTOR_APPROVED_AT) / 60000000000.0,
   'lab_to_report_minutes', DATEDIFF('minute',n.MIN_RECEIVED_TIME,COALESCE(n.DOCTOR_APPROVED_AT,n.TECH_FIRST_SAVED_AT)),
   'lab_to_report_threshold_minutes', 180,
   'd3_lab_to_report', COALESCE(DATEDIFF('minute',n.MIN_RECEIVED_TIME,COALESCE(n.DOCTOR_APPROVED_AT,n.TECH_FIRST_SAVED_AT))>180,FALSE)
 ) AS evidence
 FROM lab n
UNION ALL
SELECT o.REQUEST_ID AS REQUEST_ID, OBJECT_CONSTRUCT_KEEP_NULL(
   'row_kind', 'sample_metadata',
   'source_table', 'STAGING.PROD_LIMS.SAMPLE_METADATA',
   'source_id', TO_VARCHAR(s.ID),
   'oms_order_id', s.OMS_ORDER_ID,
   'sample_id', s.SAMPLE_ID,
   'collection_sequence_number', s.COLLECTION_SEQUENCE_NUMBER,
   'task_sequence', s.TASK_SEQUENCE,
   'rejecting_lab', s.REJECTING_LAB,
   'not_received_reason', s.NOT_RECEIVED_REASON,
   'collect_later_reason', s.COLLECT_LATER_REASON,
   'collected_at_ist', TO_CHAR(DATEADD('minute',330,COALESCE(AS_TIMESTAMP_NTZ(TO_VARIANT(s.COLLECTED_AT)), TRY_TO_TIMESTAMP_NTZ(TO_VARCHAR(s.COLLECTED_AT)))), 'YYYY-MM-DD"T"HH24:MI:SS.FF9') || '+05:30',
   'received_at_ist', TO_CHAR(DATEADD('minute',330,COALESCE(AS_TIMESTAMP_NTZ(TO_VARIANT(s.RECEIVED_AT)), TRY_TO_TIMESTAMP_NTZ(TO_VARCHAR(s.RECEIVED_AT)))), 'YYYY-MM-DD"T"HH24:MI:SS.FF9') || '+05:30',
   'accessioned_at_ist', TO_CHAR(DATEADD('minute',330,COALESCE(AS_TIMESTAMP_NTZ(TO_VARIANT(s.ACCESSIONED_AT)), TRY_TO_TIMESTAMP_NTZ(TO_VARCHAR(s.ACCESSIONED_AT)))), 'YYYY-MM-DD"T"HH24:MI:SS.FF9') || '+05:30',
   'rejected_at_ist', TO_CHAR(DATEADD('minute',330,COALESCE(AS_TIMESTAMP_NTZ(TO_VARIANT(s.REJECTED_AT)), TRY_TO_TIMESTAMP_NTZ(TO_VARCHAR(s.REJECTED_AT)))), 'YYYY-MM-DD"T"HH24:MI:SS.FF9') || '+05:30',
   'not_received_at_ist', TO_CHAR(DATEADD('minute',330,COALESCE(AS_TIMESTAMP_NTZ(TO_VARIANT(s.NOT_RECEIVED_AT)), TRY_TO_TIMESTAMP_NTZ(TO_VARCHAR(s.NOT_RECEIVED_AT)))), 'YYYY-MM-DD"T"HH24:MI:SS.FF9') || '+05:30',
   'transferred_at_ist', TO_CHAR(DATEADD('minute',330,COALESCE(AS_TIMESTAMP_NTZ(TO_VARIANT(s.TRANSFERRED_AT)), TRY_TO_TIMESTAMP_NTZ(TO_VARCHAR(s.TRANSFERRED_AT)))), 'YYYY-MM-DD"T"HH24:MI:SS.FF9') || '+05:30',
   'outsourced_at_ist', TO_CHAR(DATEADD('minute',330,COALESCE(AS_TIMESTAMP_NTZ(TO_VARIANT(s.OUTSOURCED_AT)), TRY_TO_TIMESTAMP_NTZ(TO_VARCHAR(s.OUTSOURCED_AT)))), 'YYYY-MM-DD"T"HH24:MI:SS.FF9') || '+05:30',
   'created_at_ist', TO_CHAR(DATEADD('minute',330,COALESCE(AS_TIMESTAMP_NTZ(TO_VARIANT(s.CREATED_AT)), TRY_TO_TIMESTAMP_NTZ(TO_VARCHAR(s.CREATED_AT)))), 'YYYY-MM-DD"T"HH24:MI:SS.FF9') || '+05:30',
   'updated_at_ist', TO_CHAR(DATEADD('minute',330,COALESCE(AS_TIMESTAMP_NTZ(TO_VARIANT(s.UPDATED_AT)), TRY_TO_TIMESTAMP_NTZ(TO_VARCHAR(s.UPDATED_AT)))), 'YYYY-MM-DD"T"HH24:MI:SS.FF9') || '+05:30',
   'deleted_at_ist', TO_CHAR(DATEADD('minute',330,COALESCE(AS_TIMESTAMP_NTZ(TO_VARIANT(s.DELETED_AT)), TRY_TO_TIMESTAMP_NTZ(TO_VARCHAR(s.DELETED_AT)))), 'YYYY-MM-DD"T"HH24:MI:SS.FF9') || '+05:30',
   'g5_sample_reject', s.REJECTED_AT IS NOT NULL AND s.DELETED_AT IS NULL
 ) AS evidence
 FROM orders o JOIN STAGING.PROD_LIMS.SAMPLE_METADATA s ON s.OMS_ORDER_ID=o.ALNUM_ORDER_ID
UNION ALL
SELECT o.REQUEST_ID AS REQUEST_ID, OBJECT_CONSTRUCT_KEEP_NULL(
   'row_kind', 'sample',
   'source_table', 'STAGING.PROD_LIMS.SAMPLES',
   'source_id', TO_VARCHAR(s.ID),
   'oms_order_id', s.OMS_ORDER_ID,
   'status', s.STATUS,
   'lab_id', s.LAB_ID,
   'destination_lab_id', s.DESTINATION_LAB_ID,
   'rejection_reason', s.REJECTION_REASON,
   'parent_sample_id', s.PARENT_SAMPLE_ID,
   'sample_number', s.SAMPLE_NUMBER,
   'sample_id', s.ID,
   'created_at_ist', TO_CHAR(DATEADD('minute',330,COALESCE(AS_TIMESTAMP_NTZ(TO_VARIANT(s.CREATED_AT)), TRY_TO_TIMESTAMP_NTZ(TO_VARCHAR(s.CREATED_AT)))), 'YYYY-MM-DD"T"HH24:MI:SS.FF9') || '+05:30',
   'updated_at_ist', TO_CHAR(DATEADD('minute',330,COALESCE(AS_TIMESTAMP_NTZ(TO_VARIANT(s.UPDATED_AT)), TRY_TO_TIMESTAMP_NTZ(TO_VARCHAR(s.UPDATED_AT)))), 'YYYY-MM-DD"T"HH24:MI:SS.FF9') || '+05:30',
   'deleted_at_ist', TO_CHAR(DATEADD('minute',330,COALESCE(AS_TIMESTAMP_NTZ(TO_VARIANT(s.DELETED_AT)), TRY_TO_TIMESTAMP_NTZ(TO_VARCHAR(s.DELETED_AT)))), 'YYYY-MM-DD"T"HH24:MI:SS.FF9') || '+05:30'
 ) AS evidence
 FROM orders o JOIN STAGING.PROD_LIMS.SAMPLES s ON s.OMS_ORDER_ID=o.ALNUM_ORDER_ID
UNION ALL
SELECT o.REQUEST_ID AS REQUEST_ID, OBJECT_CONSTRUCT_KEEP_NULL(
   'row_kind', 'test_sample_mapping',
   'source_table', 'STAGING.PROD_LIMS.TEST_SAMPLE_MAPPING',
   'source_id', TO_VARCHAR(s.ID),
   'oms_order_id', s.OMS_ORDER_ID,
   'oms_test_id', s.OMS_TEST_ID,
   'sample_id', s.SAMPLE_ID,
   'sample_number', s.SAMPLE_NUMBER,
   'recollection_pending', s.RECOLLECTION_PENDING,
   'is_rejected', s.IS_REJECTED,
   'rejection_reason', s.REJECTION_REASON,
   'created_at_ist', TO_CHAR(DATEADD('minute',330,COALESCE(AS_TIMESTAMP_NTZ(TO_VARIANT(s.CREATED_AT)), TRY_TO_TIMESTAMP_NTZ(TO_VARCHAR(s.CREATED_AT)))), 'YYYY-MM-DD"T"HH24:MI:SS.FF9') || '+05:30',
   'updated_at_ist', TO_CHAR(DATEADD('minute',330,COALESCE(AS_TIMESTAMP_NTZ(TO_VARIANT(s.UPDATED_AT)), TRY_TO_TIMESTAMP_NTZ(TO_VARCHAR(s.UPDATED_AT)))), 'YYYY-MM-DD"T"HH24:MI:SS.FF9') || '+05:30',
   'deleted_at_ist', TO_CHAR(DATEADD('minute',330,COALESCE(AS_TIMESTAMP_NTZ(TO_VARIANT(s.DELETED_AT)), TRY_TO_TIMESTAMP_NTZ(TO_VARCHAR(s.DELETED_AT)))), 'YYYY-MM-DD"T"HH24:MI:SS.FF9') || '+05:30'
 ) AS evidence
 FROM orders o JOIN STAGING.PROD_LIMS.TEST_SAMPLE_MAPPING s ON s.OMS_ORDER_ID=o.ALNUM_ORDER_ID
UNION ALL
SELECT r.ID AS REQUEST_ID, OBJECT_CONSTRUCT_KEEP_NULL(
   'row_kind', 'survey',
   'source_table', 'GOLD.LOGISTICS.SPECIALIST_SCORECARD',
   'source_id', TO_VARCHAR(e.ID),
   'survey_id', e.SURVEY_ID,
   'task_id', e.TASK_ID,
   'specialist_id', e.SPECIALIST_ID,
   'task_status', e.TASK_STATUS,
   'status', e.STATUS,
   'specialist_nps', e.SPECIALIST_NPS,
   'specialist_prick_count', e.SPECIALIST_PRICK_COUNT,
   'specialist_single_needle_prick', e.SPECIALIST_SINGLE_NEEDLE_PRICK,
   'specialist_needle_prick_experience', e.SPECIALIST_NEEDLE_PRICK_EXPERIENCE,
   'created_at_ist', TO_CHAR(DATEADD('minute',330,COALESCE(AS_TIMESTAMP_NTZ(TO_VARIANT(e.CREATED_AT)), TRY_TO_TIMESTAMP_NTZ(TO_VARCHAR(e.CREATED_AT)))), 'YYYY-MM-DD"T"HH24:MI:SS.FF9') || '+05:30',
   'opened_at_ist', TO_CHAR(DATEADD('minute',330,COALESCE(AS_TIMESTAMP_NTZ(TO_VARIANT(e.OPENED_AT)), TRY_TO_TIMESTAMP_NTZ(TO_VARCHAR(e.OPENED_AT)))), 'YYYY-MM-DD"T"HH24:MI:SS.FF9') || '+05:30',
   'completed_at_ist', TO_CHAR(DATEADD('minute',330,COALESCE(AS_TIMESTAMP_NTZ(TO_VARIANT(e.COMPLETED_AT)), TRY_TO_TIMESTAMP_NTZ(TO_VARCHAR(e.COMPLETED_AT)))), 'YYYY-MM-DD"T"HH24:MI:SS.FF9') || '+05:30',
   'deleted_at_ist', TO_CHAR(DATEADD('minute',330,COALESCE(AS_TIMESTAMP_NTZ(TO_VARIANT(e.DELETED_AT)), TRY_TO_TIMESTAMP_NTZ(TO_VARCHAR(e.DELETED_AT)))), 'YYYY-MM-DD"T"HH24:MI:SS.FF9') || '+05:30',
   'scheduled_on_ist', TO_CHAR(COALESCE(AS_TIMESTAMP_NTZ(TO_VARIANT(e.SCHEDULED_ON)), TRY_TO_TIMESTAMP_NTZ(TO_VARCHAR(e.SCHEDULED_ON))), 'YYYY-MM-DD"T"HH24:MI:SS.FF9') || '+05:30',
   'survey_eligible', COALESCE(e.TASK_STATUS=3 AND e.DELETED_AT IS NULL,FALSE),
   'nps_responded', e.TASK_STATUS=3 AND e.DELETED_AT IS NULL AND e.SPECIALIST_NPS IS NOT NULL,
   'g8_responded', e.TASK_STATUS=3 AND e.DELETED_AT IS NULL AND (e.SPECIALIST_NEEDLE_PRICK_EXPERIENCE IS NOT NULL OR e.SPECIALIST_PRICK_COUNT IS NOT NULL),
   'g7_nps_detractor', COALESCE(e.TASK_STATUS=3 AND e.DELETED_AT IS NULL AND e.SPECIALIST_NPS<=3,FALSE),
   'g8_painful_prick', COALESCE(e.TASK_STATUS=3 AND e.DELETED_AT IS NULL AND (e.SPECIALIST_NEEDLE_PRICK_EXPERIENCE IN ('HurtsEvenMore','HurtsWholeLot','HurtsWorst') OR e.SPECIALIST_PRICK_COUNT='MoreThanTwo'),FALSE)
 ) AS evidence
 FROM requests r JOIN GOLD.LOGISTICS.SPECIALIST_SCORECARD e ON e.REQUEST_ID=r.ALNUM_REQUEST_ID
UNION ALL
SELECT r.ID AS REQUEST_ID, OBJECT_CONSTRUCT_KEEP_NULL(
   'row_kind', 'arrival_ot_task',
   'source_table', 'GOLD.LOGISTICS.LOGISTICS_ARRIVAL_OT',
   'source_id', TO_VARCHAR(CONCAT_WS(':',COALESCE(TO_VARCHAR(ao.TID1),''),COALESCE(TO_VARCHAR(ao.EXTERNAL_TASK_ID),''))),
   'task_id', ao.TID1,
   'external_task_id', ao.EXTERNAL_TASK_ID,
   'task_type', ao.TASK_TYPE,
   'task_category', ao.TASK_CATEGORY,
   'task_status', ao.TASK_STATUS,
   'hub_name', ao.HUB_NAME,
   'city_code', ao.CITY,
   'final_slot_ist', TO_CHAR(COALESCE(AS_TIMESTAMP_NTZ(TO_VARIANT(ao.FINAL_SLOT)), TRY_TO_TIMESTAMP_NTZ(TO_VARCHAR(ao.FINAL_SLOT))), 'YYYY-MM-DD"T"HH24:MI:SS.FF9') || '+05:30',
   'cx_slot_ist', TO_CHAR(COALESCE(AS_TIMESTAMP_NTZ(TO_VARIANT(ao.CX_SLOT)), TRY_TO_TIMESTAMP_NTZ(TO_VARCHAR(ao.CX_SLOT))), 'YYYY-MM-DD"T"HH24:MI:SS.FF9') || '+05:30',
   'arrived_at_ist', TO_CHAR(COALESCE(AS_TIMESTAMP_NTZ(TO_VARIANT(ao.ARRIVED_AT)), TRY_TO_TIMESTAMP_NTZ(TO_VARCHAR(ao.ARRIVED_AT))), 'YYYY-MM-DD"T"HH24:MI:SS.FF9') || '+05:30',
   'completed_at_ist', TO_CHAR(COALESCE(AS_TIMESTAMP_NTZ(TO_VARIANT(ao.COMPLETED_AT)), TRY_TO_TIMESTAMP_NTZ(TO_VARCHAR(ao.COMPLETED_AT))), 'YYYY-MM-DD"T"HH24:MI:SS.FF9') || '+05:30',
   'is_otp_validated', ao.IS_OTP_VALIDATED,
   'swipe_location_validation', ao.SWIPE_LOCATION_VALIDATION,
   'task_cancellation_reason', ao.TASK_CANCELLATION_REASON,
   'task_reschedule_reason', ao.TASK_RESCHEDULE_REASON,
   'mins_after_time', ao.MINS_AFTER_TIME,
   'ot_bucket', ao.OT_BUCKET,
   'cx_ot_flag', ao.CX_OT_FLAG,
   'g3_arrival_late', COALESCE(ao.CX_OT_FLAG = 0,FALSE)
 ) AS evidence
 FROM requests r JOIN GOLD.LOGISTICS.LOGISTICS_ARRIVAL_OT ao ON ao.REQUEST_ID=r.ALNUM_REQUEST_ID
UNION ALL
SELECT lp.REQUEST_ID AS REQUEST_ID, OBJECT_CONSTRUCT_KEEP_NULL(
   'row_kind', 'logistics_sample',
   'source_table', 'GOLD.LOGISTICS.LOGISTICS_SLA',
   'source_id', TO_VARCHAR(CONCAT_WS(':',COALESCE(TO_VARCHAR(lp.ORDER_ID),''),COALESCE(TO_VARCHAR(lp.SAMPLE_ID),''),COALESCE(TO_VARCHAR(lp.COLLECTION_SEQ),''),COALESCE(TO_VARCHAR(lp.TASK_ID),''),COALESCE(TO_VARCHAR(lp.CITADEL_SAMPLE_ID),''))),
   'order_id', lp.ORDER_ID,
   'alnum_order_id', lp.ALNUM_ORDER_ID,
   'sample_id', lp.SAMPLE_ID,
   'citadel_sample_id', lp.CITADEL_SAMPLE_ID,
   'parent_sample_id', lp.PARENT_SAMPLE_ID,
   'collection_seq', lp.COLLECTION_SEQ,
   'task_id', lp.TASK_ID,
   'source_deleted', lp.DELETED_AT IS NOT NULL,
   'city_code', lp.CITY_CODE,
   'home_city', lp.HOME_CITY,
   'hub_name', lp.HUB_NAME,
   'source_collection_type', lp.COLLECTION_TYPE,
   'lab_type', lp.LAB_TYPE,
   'destination_lab_id', lp.DESTINATION_LAB_ID,
   'logistic_tat', lp.LOGISTIC_TAT,
   'sample_collected_on_ist', TO_CHAR(COALESCE(AS_TIMESTAMP_NTZ(TO_VARIANT(lp.SAMPLE_COLLECTED_ON)), TRY_TO_TIMESTAMP_NTZ(TO_VARCHAR(lp.SAMPLE_COLLECTED_ON))), 'YYYY-MM-DD"T"HH24:MI:SS.FF9') || '+05:30',
   'rl_connector_drop_time_ist', TO_CHAR(COALESCE(AS_TIMESTAMP_NTZ(TO_VARIANT(lp.RL_CONNECTOR_DROP_TIME)), TRY_TO_TIMESTAMP_NTZ(TO_VARCHAR(lp.RL_CONNECTOR_DROP_TIME))), 'YYYY-MM-DD"T"HH24:MI:SS.FF9') || '+05:30',
   'sample_received_time_ist', TO_CHAR(COALESCE(AS_TIMESTAMP_NTZ(TO_VARIANT(lp.SAMPLE_RECEIVED_TIME)), TRY_TO_TIMESTAMP_NTZ(TO_VARCHAR(lp.SAMPLE_RECEIVED_TIME))), 'YYYY-MM-DD"T"HH24:MI:SS.FF9') || '+05:30',
   'logistic_time_on_accession', lp.LOGISTIC_TIME_ON_ACCESSION,
   'logistic_time_on_connector', lp.LOGISTIC_TIME_ON_CONNECTOR,
   'delay_flag', lp.DELAY_FLAG,
   'delay_flag_on_connector', lp.DELAY_FLAG_ON_CONNECTOR,
   'accession_tat', lp.ACCESSION_TAT,
   'transport_minutes', CASE WHEN lp.RL_CONNECTOR_DROP_TIME IS NOT NULL THEN DATEDIFF('millisecond',lp.SAMPLE_COLLECTED_ON,lp.RL_CONNECTOR_DROP_TIME) / 60000.0 END,
   'accession_wait_minutes', CASE WHEN lp.SAMPLE_COLLECTED_ON >= '{accession_dept_from}'::TIMESTAMP_NTZ THEN DATEDIFF('millisecond',COALESCE(lp.SAMPLE_RECEIVED_TIME,lp.RL_CONNECTOR_DROP_TIME),lp.DEPARTMENT_ENTRY) / 60000.0 WHEN lp.RL_CONNECTOR_DROP_TIME IS NOT NULL THEN DATEDIFF('millisecond',lp.RL_CONNECTOR_DROP_TIME,lp.SAMPLE_RECEIVED_TIME) / 60000.0 END,
   'department_entry', lp.DEPARTMENT_ENTRY,
   'd1_transport_late', COALESCE(lp.DELETED_AT IS NULL AND lp.RL_CONNECTOR_DROP_TIME IS NOT NULL AND lp.LOGISTIC_TAT > 0 AND lp.RL_CONNECTOR_DROP_TIME >= lp.SAMPLE_COLLECTED_ON AND lp.RL_CONNECTOR_DROP_TIME > DATEADD('millisecond',lp.LOGISTIC_TAT * 3600000,lp.SAMPLE_COLLECTED_ON),FALSE),
   'd2_accession_wait', COALESCE(lp.DELETED_AT IS NULL AND lp.ACCESSION_TAT > 0 AND CASE WHEN lp.SAMPLE_COLLECTED_ON >= '{accession_dept_from}'::TIMESTAMP_NTZ THEN lp.DEPARTMENT_ENTRY >= COALESCE(lp.SAMPLE_RECEIVED_TIME,lp.RL_CONNECTOR_DROP_TIME) AND lp.DEPARTMENT_ENTRY > DATEADD('millisecond',lp.ACCESSION_TAT * 3600000,COALESCE(lp.SAMPLE_RECEIVED_TIME,lp.RL_CONNECTOR_DROP_TIME)) ELSE lp.RL_CONNECTOR_DROP_TIME IS NOT NULL AND lp.SAMPLE_RECEIVED_TIME >= lp.RL_CONNECTOR_DROP_TIME AND lp.SAMPLE_RECEIVED_TIME > DATEADD('millisecond',lp.ACCESSION_TAT * 3600000,lp.RL_CONNECTOR_DROP_TIME) END,FALSE),
   'logistics_clock', CASE WHEN lp.SAMPLE_COLLECTED_ON IS NULL THEN NULL WHEN lp.SAMPLE_COLLECTED_ON >= '{connector_drop_from}'::TIMESTAMP_NTZ THEN 'connector_drop' ELSE 'accession' END,
   'logistics_late', CASE WHEN lp.SAMPLE_COLLECTED_ON IS NULL THEN NULL WHEN lp.SAMPLE_COLLECTED_ON >= '{connector_drop_from}'::TIMESTAMP_NTZ THEN lp.DELAY_FLAG_ON_CONNECTOR = 1 ELSE lp.DELAY_FLAG = 1 END
 ) AS evidence
 FROM logistics lp
)
SELECT REQUEST_ID, TO_JSON(ARRAY_AGG(evidence) WITHIN GROUP (
 ORDER BY evidence:row_kind::VARCHAR, evidence:source_id::VARCHAR, TO_JSON(evidence)
)) AS EVIDENCE
FROM events GROUP BY REQUEST_ID ORDER BY REQUEST_ID
