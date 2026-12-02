-- A session belongs to a wave even when every member is absent. Do not infer
-- historical membership from course names or training dates.
ALTER TABLE training_offline.session
  ADD COLUMN wave_id BIGINT REFERENCES specialist_wbr.cohort_wave,
  ADD COLUMN request_fingerprint TEXT;
ALTER TABLE training_offline.attendance
  ADD COLUMN logged_by TEXT,
  ADD COLUMN logged_at TIMESTAMPTZ;
-- Historical correction times are unknown; only future records get a default.
ALTER TABLE training_offline.attendance ALTER COLUMN logged_at SET DEFAULT now();
CREATE INDEX session_wave ON training_offline.session (wave_id)
  WHERE wave_id IS NOT NULL;

-- Corrections insert a replacement before linking the old attendance to it.
-- Keep exactly one current row, checked at transaction end instead of mid-write.
DROP INDEX training_offline.attendance_natkey;
ALTER TABLE training_offline.attendance
  ADD CONSTRAINT attendance_natkey
  UNIQUE NULLS NOT DISTINCT (session_id, specialist_id, superseded_by_id)
  DEFERRABLE INITIALLY DEFERRED;

INSERT INTO migrations.applied(name) VALUES ('228_training_session_wave_links')
  ON CONFLICT DO NOTHING;
