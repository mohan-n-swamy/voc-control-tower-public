-- 186 down — restore the pre-175-expansion view shape is not reproducible
-- (the * re-expands against the CURRENT base table either way). Down keeps
-- the recreated view; only the migration record is removed.
DELETE FROM migrations.applied
 WHERE name = '186_academy_event_view_expose_175_columns';
