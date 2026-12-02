-- 197_people_profile_badges.down.sql — rollback spec 214 achievements.
--
-- Drops the three badge tables. Grants live only here: pg_dump first if
-- real rows exist. An older people_api image does not read these tables,
-- so reverting the SERVICE is the usual rollback; this file undoes the
-- schema itself.

BEGIN;

ALTER TABLE people_profile.badge_type
  DROP CONSTRAINT IF EXISTS badge_type_from_request_fk;

DROP TABLE IF EXISTS people_profile.badge_grant;
DROP TABLE IF EXISTS people_profile.badge_request;
DROP TABLE IF EXISTS people_profile.badge_type;

DELETE FROM migrations.applied WHERE name = '197_people_profile_badges';

COMMIT;
