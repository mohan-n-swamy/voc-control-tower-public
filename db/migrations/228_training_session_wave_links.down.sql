ALTER TABLE training_offline.attendance DROP CONSTRAINT attendance_natkey;
CREATE UNIQUE INDEX attendance_natkey ON training_offline.attendance (session_id, specialist_id)
  WHERE superseded_by_id IS NULL;
ALTER TABLE training_offline.attendance DROP COLUMN logged_by, DROP COLUMN logged_at;
ALTER TABLE training_offline.session DROP COLUMN wave_id, DROP COLUMN request_fingerprint;
DELETE FROM migrations.applied WHERE name = '228_training_session_wave_links';
