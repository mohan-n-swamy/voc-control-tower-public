-- 165_academy_course_first_indexes.sql
-- Fix the followups/capability 504s: course-scoped reads must drive the plan.
--
-- 1. idx_mme_course_user_assignment leads (training_name, mple_user_id,
--    assigned_at DESC) so a course filter turns assignment-wave discovery into
--    one index range scan instead of a full mple_module_event sweep.
--    Deliberately NOT partial on is_current_curriculum (unlike mig 164): the
--    same index must also serve the parameterized per-wave probes that
--    training.assignment_department_attribution_v (mig 154) runs against
--    mple_module_event — that view's internal assignment_waves CTE carries no
--    is_current_curriculum qual, so a partial index could never be used there,
--    and the planner would fall back to materializing attribution for every
--    course before the join discards all but the requested one. A full index
--    serves both paths: equality quals on all three leading columns cover the
--    wave probe; the training_name prefix covers course-first scans.
-- 2. idx_user_registry_lower_email backs the hot LOWER(email) = LOWER(:x)
--    lookups (me / my-team / trainer / cert name resolution) and the manager
--    name resolution that used to run as a per-row LATERAL with no index.
--
-- No new user_registry_history index: the only history probes on the
-- followups/capability path live inside assignment_department_attribution_v
-- and filter exactly field_changed IN ('department', 'designation') — already
-- covered by mig 164's idx_registry_history_attribution_lookup. Location and
-- manager attribution read current user_registry columns (head_qtr / zone /
-- region / reporting_manager_id), never user_registry_history, so an index on
-- ('location', 'zone', 'region', 'head_qtr', 'reporting_manager_id') would
-- index fields no query probes.
BEGIN;

CREATE INDEX IF NOT EXISTS idx_mme_course_user_assignment
    ON training.mple_module_event (training_name, mple_user_id, assigned_at DESC);

CREATE INDEX IF NOT EXISTS idx_user_registry_lower_email
    ON training.user_registry (LOWER(email));

INSERT INTO migrations.applied(name)
VALUES ('165_academy_course_first_indexes')
ON CONFLICT DO NOTHING;
COMMIT;
