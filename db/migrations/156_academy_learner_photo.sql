-- 156_academy_learner_photo.sql — F36 durable learner-photo metadata.
-- The image bytes live on the named Docker volume; this table is the durable
-- employee_code -> immutable storage-key reference used by every TrainingAcademy read.

BEGIN;

CREATE TABLE IF NOT EXISTS TrainingAcademy.learner_photo (
    employee_code TEXT PRIMARY KEY
        REFERENCES training.user_registry(employee_code)
        ON UPDATE CASCADE
        ON DELETE CASCADE,
    storage_key TEXT NOT NULL UNIQUE
        CHECK (storage_key ~ '^[0-9a-f]{32}\.(jpg|png)$'),
    content_type TEXT NOT NULL
        CHECK (content_type IN ('image/jpeg', 'image/png')),
    size_bytes INTEGER NOT NULL
        CHECK (size_bytes > 0 AND size_bytes <= 2097152),
    uploaded_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    uploaded_by TEXT NOT NULL
);

COMMENT ON TABLE TrainingAcademy.learner_photo IS
    'F36 learner photo metadata; bytes live in the academy-photo-data volume.';
COMMENT ON COLUMN TrainingAcademy.learner_photo.storage_key IS
    'Opaque immutable filename; never derived from caller input.';

ALTER TABLE TrainingAcademy.learner_photo OWNER TO voc_academy;

GRANT SELECT, INSERT, UPDATE
    ON TrainingAcademy.learner_photo
    TO voc_orchestrator;

REVOKE DELETE
    ON TrainingAcademy.learner_photo
    FROM voc_orchestrator;

INSERT INTO migrations.applied(name)
VALUES ('156_academy_learner_photo')
ON CONFLICT DO NOTHING;

COMMIT;
