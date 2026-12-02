-- 182_seed_missing_course_config.sql
--
-- Seed TrainingAcademy.course_config for two courses that live learners are assigned to
-- but which have no config row, so they have no completion window.
--
-- Why this matters: the compliance report's overdue % is derived from
-- assigned_at + completion_window_days. With no row, due_date is NULL, so every
-- learner on these courses reports 0% overdue no matter how long they stay
-- pending. On a card that names managers, a silent 0% understates exactly the
-- people the report exists to name.
--
-- Probed 2026-07-27 against prod:
--   Needle Recapping: The One-Hand Scoop Technique, Testing, Long-Term Risks
--     647 learners, all assigned 2026-07-20
--   Objection Handling Techniques
--     186 learners, all assigned 2026-07-20
-- Both were assigned 7 days ago, so nothing is actually late yet and the
-- figures published before this migration were sound. The silence would have
-- begun the moment the window elapsed.
--
-- completion_window_days = 15 for both (Mohan, 2026-07-27). Deliberately NOT
-- defaulted to 30: the window drives an accountability metric, so the value is
-- a decision, never a guess.
--
-- tier/dept_mandatory/role_mandatory take the conservative defaults —
-- 'Specialised' with empty mandatory arrays. Seeding a completion window must
-- not silently make a course mandatory for a department or role; that is a
-- separate policy decision, editable in Course Config once these rows exist.

BEGIN;

INSERT INTO TrainingAcademy.course_config (
    course_name,
    completion_window_days,
    validity_months,
    tier,
    dept_mandatory,
    role_mandatory,
    last_edited_by,
    last_edited_at
)
VALUES
    (
        'Needle Recapping: The One-Hand Scoop Technique, Testing, Long-Term Risks',
        15,
        NULL,
        'Specialised',
        '{}',
        '{}',
        'migration-182',
        NOW()
    ),
    (
        'Objection Handling Techniques',
        15,
        NULL,
        'Specialised',
        '{}',
        '{}',
        'migration-182',
        NOW()
    )
-- Idempotent: re-running must not clobber a window an admin has since edited
-- through Course Config.
ON CONFLICT (course_name) DO NOTHING;

-- Guard: both rows must now exist with a non-null window, or the compliance
-- report keeps reporting an unmeasurable 0% overdue for them.
DO $$
DECLARE
    missing INT;
BEGIN
    SELECT COUNT(*)
      INTO missing
      FROM (VALUES
          ('Needle Recapping: The One-Hand Scoop Technique, Testing, Long-Term Risks'),
          ('Objection Handling Techniques')
      ) AS expected(course_name)
      LEFT JOIN TrainingAcademy.course_config cc
        ON cc.course_name = expected.course_name
       AND cc.completion_window_days IS NOT NULL
     WHERE cc.course_name IS NULL;

    IF missing > 0 THEN
        RAISE EXCEPTION
            'migration 182: % expected course_config row(s) missing or without a completion window',
            missing;
    END IF;
END $$;

-- Ledger row: every migration records its own application (CI enforces this).
INSERT INTO migrations.applied(name)
VALUES ('182_seed_missing_course_config')
ON CONFLICT DO NOTHING;

COMMIT;
