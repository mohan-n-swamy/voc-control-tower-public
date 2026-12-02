DROP VIEW IF EXISTS specialist_wbr.latest_course_wave;
DROP TABLE IF EXISTS specialist_wbr.intervention;
DROP TABLE IF EXISTS specialist_wbr.cohort_member;
DROP TABLE IF EXISTS specialist_wbr.cohort_wave;
DROP TABLE IF EXISTS specialist_wbr.cohort;
DROP TABLE IF EXISTS specialist_wbr.state_code;
DROP SCHEMA IF EXISTS specialist_wbr;
DELETE FROM migrations.applied WHERE name = '200_specialist_wbr_cohorts';
