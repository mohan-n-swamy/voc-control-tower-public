-- golden_flow_excluded_no_report.sql — orders excluded from the Golden Flow denominator (spec 063)
-- Template params (Python str.format): {start_date}, {end_date} = 'YYYY-MM-DD';
-- {as_of_ist} = the run-start timestamp shared with golden_flow_order_grain.sql.
--
-- Counts orders that COMPLETED (status=6) in the window but have NO report-sent timestamp.
-- Spec 063 requires report-sent for denominator membership, so golden_flow_order_grain.sql
-- filters these out entirely and the worker never sees them. This query counts them separately
-- so the UI footnote can NAME what was left out instead of letting it vanish silently — the
-- exact failure mode spec 063 exists to fix (Mohan 2026-07-28: "call out the flows which have
-- missing timestamps and which timestamps ... as a footnote below the golden flow").
--
-- Bucketed by COMPLETED_ON, not report-sent: these orders have no report date, by definition.
-- IST convention: +330 min, same as the order-grain spine.
--
-- Alias case: CITY / N are UPPERCASE per the Snowflake-alias guard (ops/lint-snowflake-aliases.sh)
-- — Snowflake auto-uppercases unquoted identifiers, so lowercase aliases read back as None.

SELECT
  COALESCE(NULLIF(TRIM(MAX(o.CITY)),''), NULLIF(TRIM(MAX(r.SERVICING_CITY_CODE)),''),
           NULLIF(TRIM(MAX(r.CUSTOMER_ADDRESS_CITY)),''), 'UNKNOWN') AS CITY,
  COUNT(*) AS N
FROM STAGING.PROD_ORDER_DB.ORDERS o
JOIN STAGING.PROD_ORDER_DB.REQUESTS r ON o.REQUEST_ID = r.ID
LEFT JOIN (
  SELECT o2.REQUEST_ID
  FROM STAGING.PROD_ORDER_DB.ORDERS o2
  JOIN STAGING.PROD_LIMS.TEST_DETAILS td ON o2.ALNUM_ORDER_ID = td.OMS_ORDER_ID
  WHERE td.REPORT_SENT_AT IS NOT NULL
  GROUP BY o2.REQUEST_ID
) rs ON o.REQUEST_ID = rs.REQUEST_ID
WHERE o.STATUS = 6
  AND o.COMPLETED_ON IS NOT NULL
  AND rs.REQUEST_ID IS NULL
  AND DATEADD('minute', 330, TO_TIMESTAMP_NTZ(o.COMPLETED_ON)) >= '{start_date}'::TIMESTAMP_NTZ
  AND DATEADD('minute', 330, TO_TIMESTAMP_NTZ(o.COMPLETED_ON)) <  '{end_date}'::TIMESTAMP_NTZ
  AND DATEADD('minute', 330, TO_TIMESTAMP_NTZ(o.COMPLETED_ON)) <  '{as_of_ist}'::TIMESTAMP_NTZ
GROUP BY o.REQUEST_ID
