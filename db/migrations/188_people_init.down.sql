-- 188_people_init.down.sql — rollback spec 207 people substrate.
BEGIN;
DROP VIEW IF EXISTS people.leavers_v;
DROP VIEW IF EXISTS people.joiners_v;
DROP VIEW IF EXISTS people.hierarchy_v;
DROP TABLE IF EXISTS people.resolution_conflict;
DROP TABLE IF EXISTS people.movement_event;
DROP TABLE IF EXISTS people.employee_history;
DROP TABLE IF EXISTS people.employee;
DROP SCHEMA IF EXISTS people;
-- role voc_darwinbox_sync intentionally kept (may own future objects; harmless NOLOGIN)
DELETE FROM migrations.applied WHERE name = '188_people_init';
COMMIT;
