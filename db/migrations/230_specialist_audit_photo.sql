-- Scheduler face-close-up portrait override. Existing identity/master URLs remain
-- owned by their syncs; immutable image bytes live in the specialist-photo-data volume.
BEGIN;

CREATE TABLE specialist_360.photo (
    specialist_id BIGINT PRIMARY KEY
        REFERENCES specialist_360.identity(specialist_id) ON DELETE CASCADE,
    storage_key TEXT NOT NULL UNIQUE
        CHECK (storage_key ~ '^[0-9a-f]{32}\.(jpg|png)$'),
    content_type TEXT NOT NULL
        CHECK (content_type IN ('image/jpeg', 'image/png')),
    size_bytes INTEGER NOT NULL
        CHECK (size_bytes > 0 AND size_bytes <= 2097152),
    content_sha256 TEXT NOT NULL
        CHECK (content_sha256 ~ '^[0-9a-f]{64}$'),
    source_audit_date DATE NOT NULL,
    source_doc_id TEXT NOT NULL
        CHECK (source_doc_id ~ '^[A-Za-z0-9][A-Za-z0-9._:-]{0,199}$'),
    imported_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    imported_by TEXT NOT NULL CHECK (btrim(imported_by) <> ''),
    CHECK ((content_type = 'image/jpeg' AND right(storage_key, 4) = '.jpg')
        OR (content_type = 'image/png' AND right(storage_key, 4) = '.png'))
);

COMMENT ON TABLE specialist_360.photo IS
    'Current validated Scheduler audit portrait; bytes retained separately for rollback.';
COMMENT ON COLUMN specialist_360.photo.source_doc_id IS
    'Stable non-secret Scheduler document reference; never a signed download URL.';

ALTER TABLE specialist_360.photo OWNER TO voc_specialist_360;
REVOKE ALL ON specialist_360.photo FROM PUBLIC;

INSERT INTO migrations.applied(name)
VALUES ('230_specialist_audit_photo') ON CONFLICT DO NOTHING;

COMMIT;
