-- 126_specialist_person_link_conflicts.down.sql
-- Roll back the conflict sidecar table.
--
-- Safe to run: table is sole-written by tools/rebuild_person_link.py
-- (a one-shot reseed tool); nothing in the hot read path reads from it.
-- Data loss on drop = the (until-then-unresolved) PAN conflict records.
-- Re-running 126 + the rebuild tool will repopulate.

DROP TABLE IF EXISTS specialist.person_link_conflicts;

DELETE FROM migrations.applied WHERE name = '126_specialist_person_link_conflicts';
