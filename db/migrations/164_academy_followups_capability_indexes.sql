-- Speed the high-volume TrainingAcademy shortlist/follow-up joins.  Both endpoints
-- resolve assignment waves by learner/course/time and the attribution view
-- probes registry history by employee + field + changed_at.
BEGIN;

CREATE INDEX IF NOT EXISTS idx_mme_current_assignment_lookup
    ON training.mple_module_event (mple_user_id, training_name, assigned_at DESC)
    WHERE is_current_curriculum = TRUE;

CREATE INDEX IF NOT EXISTS idx_registry_history_attribution_lookup
    ON training.user_registry_history
       (employee_code, field_changed, changed_at ASC, history_id ASC)
    WHERE field_changed IN ('department', 'designation');

INSERT INTO migrations.applied(name)
VALUES ('164_academy_followups_capability_indexes')
    ON CONFLICT DO NOTHING;
COMMIT;
