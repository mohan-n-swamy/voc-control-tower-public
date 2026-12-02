-- R60 validity uses IST calendar months for both streams, independent of the
-- database session timezone. Preserve the existing expiry-instant cutoff.
-- CREATE OR REPLACE retains this view's ownership, grants and dependants.
CREATE OR REPLACE VIEW specialist_wbr.certification_due_v AS
WITH mandatory AS (
  SELECT tm.designation_code, tm.course_name, cc.validity_months
    FROM TrainingAcademy.training_matrix tm
    JOIN TrainingAcademy.course_config cc ON cc.course_name = tm.course_name
   WHERE tm.mandatory IS TRUE
),
mple AS (
  SELECT DISTINCT ON (s.employee_code, s.training_name)
         s.employee_code, s.training_name AS course_name,
         s.completed_at, s.ladder_level,
         'mple'::text AS stream
    FROM TrainingAcademy.learner_course_snapshot s
   ORDER BY s.employee_code, s.training_name, s.assigned_at DESC
   -- NEVER filter is_latest_wave (ENTITY-MODEL C4 / RF-16)
),
offline AS (
  SELECT DISTINCT ON (a.specialist_id, sess.course_name)
         a.specialist_id, sess.course_name,
         sess.occurred_at AS completed_at,
         a.result, a.score,
         'in_person'::text AS stream
    FROM training_offline.attendance a
    JOIN training_offline.session sess ON sess.session_id = a.session_id
   WHERE a.attended = true
     AND a.state_code = 4220
     AND sess.state_code = 4120
     AND a.superseded_by_id IS NULL
     AND sess.superseded_by_id IS NULL
   ORDER BY a.specialist_id, sess.course_name, sess.occurred_at DESC
),
joined AS (
  SELECT i.specialist_id, i.emp_id, m.designation_code, m.course_name, m.validity_months,
         COALESCE(o.stream, p.stream) AS stream,
         COALESCE(o.completed_at, p.completed_at) AS last_completed_at,
         o.result AS last_offline_result,
         p.ladder_level AS last_mple_level
    FROM specialist_360.identity i
    JOIN people.employee pe ON pe.specialist_id = i.specialist_id
    JOIN mandatory m ON m.designation_code = pe.designation_code
    LEFT JOIN offline o ON o.specialist_id = i.specialist_id AND o.course_name = m.course_name
    LEFT JOIN mple p ON p.employee_code = i.emp_id AND p.course_name = m.course_name
   WHERE i.status = 'active' AND i.is_deleted = FALSE
),
expiration AS (
  SELECT joined.*,
         CASE WHEN validity_months IS NOT NULL AND last_completed_at IS NOT NULL
              THEN ((last_completed_at AT TIME ZONE 'Asia/Kolkata')
                     + (validity_months || ' months')::interval)
                     AT TIME ZONE 'Asia/Kolkata'
              ELSE NULL END AS expires_at
    FROM joined
)
SELECT
  specialist_id, emp_id, course_name, stream,
  last_completed_at,
  CASE
    WHEN last_offline_result = 'fail' THEN 'failed'
    WHEN last_completed_at IS NULL
         AND (last_mple_level IS NULL
              OR last_mple_level NOT IN ('completed','expert_certified')) THEN 'never'
    WHEN expires_at < now() THEN 'due'
    ELSE 'valid'
  END AS due_state,
  (expires_at AT TIME ZONE 'Asia/Kolkata')::date AS expires_on,
  last_offline_result, last_mple_level, validity_months
FROM expiration;

INSERT INTO migrations.applied(name) VALUES ('229_certification_due_ist')
  ON CONFLICT DO NOTHING;
