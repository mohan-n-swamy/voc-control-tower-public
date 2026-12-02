"""Dashboard delivery panels derived from the summary's reconciled current waves.

This is intentionally a current-assignment view, not an all-history ledger.
Reuse the summary CTEs so filters, identities and curriculum agree with KPIs.
"""

# Scalar expression appended to the summary SELECT. No additional DB round trip.
DASHBOARD_METRICS_SELECT_SQL = r"""
(
 WITH coverage AS (
   SELECT al.employee_code,
          COUNT(w.training_name) FILTER (WHERE w.has_activity) AS course_count
     FROM active_learners al
     LEFT JOIN waves w USING (employee_code)
    GROUP BY al.employee_code
 ), completed_courses AS (
   SELECT employee_code, training_name,
          MAX(completed_at) AT TIME ZONE 'Asia/Kolkata' AS completed_on
     FROM reconciled_events
    GROUP BY employee_code, training_name
   HAVING BOOL_AND(completed)
      AND BOOL_AND(completed_at IS NOT NULL)
 ), completed_modules AS (
   SELECT DISTINCT employee_code,
          completed_at AT TIME ZONE 'Asia/Kolkata' AS completed_on
     FROM reconciled_events
    WHERE completed AND completed_at IS NOT NULL
 ), history_bounds AS (
   SELECT MIN(completed_on) AS first_completion
     FROM completed_modules
    WHERE completed_on <= CURRENT_TIMESTAMP AT TIME ZONE 'Asia/Kolkata'
 ), buckets AS (
   SELECT 'monthly' AS grain, s AS period_start, s + INTERVAL '1 month' AS period_end
     FROM generate_series(
       date_trunc('month', CURRENT_TIMESTAMP AT TIME ZONE 'Asia/Kolkata') - INTERVAL '11 months',
       date_trunc('month', CURRENT_TIMESTAMP AT TIME ZONE 'Asia/Kolkata'), INTERVAL '1 month'
     ) s
     CROSS JOIN history_bounds
    WHERE s >= date_trunc('month', first_completion)
   UNION ALL
   SELECT 'weekly', s, s + INTERVAL '1 week'
     FROM generate_series(
       date_trunc('week', CURRENT_TIMESTAMP AT TIME ZONE 'Asia/Kolkata') - INTERVAL '4 weeks',
       date_trunc('week', CURRENT_TIMESTAMP AT TIME ZONE 'Asia/Kolkata'), INTERVAL '1 week'
     ) s
     CROSS JOIN history_bounds
    WHERE s >= date_trunc('week', first_completion)
 ), delivery AS (
   SELECT grain, period_start,
          (SELECT COUNT(DISTINCT employee_code) FROM completed_modules m
            WHERE m.completed_on >= b.period_start AND m.completed_on < b.period_end
              AND m.completed_on <= CURRENT_TIMESTAMP AT TIME ZONE 'Asia/Kolkata') AS unique_people_trained,
          (SELECT COUNT(*) FROM completed_courses c
            WHERE c.completed_on >= b.period_start AND c.completed_on < b.period_end
              AND c.completed_on <= CURRENT_TIMESTAMP AT TIME ZONE 'Asia/Kolkata') AS courses_delivered
     FROM buckets b
 )
 SELECT jsonb_build_object(
   'course_takeups', (SELECT COALESCE(SUM(course_count), 0) FROM coverage),
   'courses_covered', (SELECT COALESCE(jsonb_agg(to_jsonb(c) ORDER BY course_count DESC), '[]'::jsonb)
                       FROM (SELECT course_count, COUNT(*) AS learners FROM coverage GROUP BY course_count) c),
   'delivery_monthly', (SELECT COALESCE(jsonb_agg(jsonb_build_object(
       'period_start', to_char(period_start, 'YYYY-MM-DD'),
       'unique_people_trained', unique_people_trained,
       'courses_delivered', courses_delivered) ORDER BY period_start), '[]'::jsonb) FROM delivery WHERE grain = 'monthly'),
   'delivery_weekly', (SELECT COALESCE(jsonb_agg(jsonb_build_object(
       'period_start', to_char(period_start, 'YYYY-MM-DD'),
       'unique_people_trained', unique_people_trained,
       'courses_delivered', courses_delivered) ORDER BY period_start), '[]'::jsonb) FROM delivery WHERE grain = 'weekly')
 )
)
"""


def normalize_dashboard_metrics(raw: dict | None) -> dict:
    """Preserve DB aggregate counts; absent payload stays unavailable, not zero."""
    if raw is None:
        return {}
    return {
        key: raw[key]
        for key in ("course_takeups", "courses_covered", "delivery_monthly", "delivery_weekly")
        if key in raw
    }
