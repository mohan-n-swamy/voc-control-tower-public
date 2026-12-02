-- 199_merge_training_into_training_and_development.sql
-- Mohan, 2026-08-28: "merge training into training and development".
-- One alias row; every reader goes through training.canonical_department()
-- (mig 198), so the registry, the attribution view, the policy arrays and the
-- sync worker all follow. Snapshot picks it up on the next module sync.

BEGIN;

INSERT INTO training.department_alias (raw_name, canonical_name, source)
VALUES ('Training', 'Training & Development', 'manual')
ON CONFLICT (raw_name) DO UPDATE
   SET canonical_name = EXCLUDED.canonical_name, source = 'manual', updated_at = NOW();

UPDATE training.user_registry
   SET department_canonical = training.canonical_department(department)
 WHERE department IS NOT NULL
   AND department_canonical IS DISTINCT FROM training.canonical_department(department);

UPDATE TrainingAcademy.course_config cc
   SET dept_mandatory = sub.depts
  FROM (
        SELECT course_name,
               ARRAY(SELECT DISTINCT training.canonical_department(d)
                       FROM unnest(dept_mandatory) AS d
                      WHERE training.canonical_department(d) IS NOT NULL
                      ORDER BY 1) AS depts
          FROM TrainingAcademy.course_config
         WHERE cardinality(dept_mandatory) > 0
       ) sub
 WHERE cc.course_name = sub.course_name
   AND cc.dept_mandatory IS DISTINCT FROM sub.depts;

DO $$
DECLARE leftover INT;
BEGIN
    SELECT COUNT(*) INTO leftover FROM training.user_registry WHERE department_canonical = 'Training';
    IF leftover > 0 THEN
        RAISE EXCEPTION '% registry rows still canonicalise to "Training"', leftover;
    END IF;
END
$$;

INSERT INTO migrations.applied(name)
VALUES ('199_merge_training_into_training_and_development')
    ON CONFLICT DO NOTHING;

COMMIT;
