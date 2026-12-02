-- Reverts to the mig 034 definition (NULLS FIRST + CURRENT_DATE window).
-- Re-run 034_specialist_peer_percentile_30d.sql to restore it.
DELETE FROM migrations.applied WHERE name = '226_peer_percentile_null_honesty';
