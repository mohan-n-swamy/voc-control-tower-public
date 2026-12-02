-- 180_create_course_blocks_tables.down.sql

BEGIN;

DROP INDEX IF EXISTS idx_block_members_by_course;
DROP TABLE IF EXISTS TrainingAcademy.block_members;
DROP TABLE IF EXISTS TrainingAcademy.course_blocks;

INSERT INTO migrations.applied(name)
VALUES ('180_create_course_blocks_tables.down')
ON CONFLICT DO NOTHING;

COMMIT;
