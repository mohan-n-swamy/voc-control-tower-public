-- Reverses 163_academy_canonical_event_identity.sql. The view owns no data.

BEGIN;

DROP VIEW IF EXISTS training.academy_module_event_v;

DELETE FROM migrations.applied
 WHERE name = '163_academy_canonical_event_identity';

COMMIT;
