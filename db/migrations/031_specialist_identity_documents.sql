-- 031_specialist_identity_documents.sql
-- FieldSpecialist identity-document store — Aadhaar (Phase 1), PAN / Driving Licence / Passport (future).
-- Placeholder: table created empty; loader + data drop later.
--
-- Sole writers:
--   tools/import_aadhaar_oneshot.py        : ONE-SHOT seed from standalone CSV (emp_id + aadhaar)
--   future: tools/import_<doc_type>_oneshot.py for PAN/DL/passport when added
--
-- Sole readers:
--   specialist-360-api `/v1/specialist/{id}/reveal-pii` endpoint (role-gated + audit row in audit.pii_access)
--
-- Privacy posture (Mohan 2026-05-12 — Option B locked):
--   - SEPARATE table from specialist.master to keep high-sensitivity PII out of the hot read path.
--   - aadhaar_full stored plain (cleartext) per phone-number precedent (LLD §4.1).
--     pgcrypto-encrypted variant deferred — would add KMS dep + ops burden, not yet warranted.
--   - aadhaar_last_4 derived column for masked display + last-4 search (audit-friendly).
--   - PII reveal requires audit.pii_access row written FIRST (enforced by service, not DB).
--
-- 360 page render policy:
--   - If row absent → display "Aadhaar: not yet on file" placeholder.
--   - If row present, role ≠ {quality_lead, hr, training} → display 'XXXX-XXXX-<last_4>'.
--   - Role with PII grant + 'reveal' click → display full + write audit.pii_access.
--
-- See docs/plans/specialist-360-service.md §15 OV1 for design rationale.

CREATE TABLE IF NOT EXISTS specialist.identity_documents (
    document_id     BIGSERIAL PRIMARY KEY,
    specialist_id       BIGINT NOT NULL REFERENCES specialist.master(specialist_id) ON DELETE CASCADE,
    document_type   TEXT NOT NULL,                -- 'aadhaar' | 'pan' | 'driving_licence' | 'passport'
    document_full   TEXT NOT NULL,                -- cleartext; reveal-gated by service
    document_last_4 TEXT,                         -- derived; for masked display + last-4 search
    issued_at       DATE,                         -- optional; doc-type-dependent
    expires_at      DATE,                         -- optional; for DL/passport
    source          TEXT NOT NULL,                -- 'csv:aadhaar_seed' | 'hr_roster' | 'manual'
    source_natural_id TEXT,                       -- e.g. row number in source CSV
    raw_payload     JSONB DEFAULT '{}'::jsonb,    -- original row preserved
    inserted_at     TIMESTAMPTZ DEFAULT NOW(),
    updated_at      TIMESTAMPTZ DEFAULT NOW(),
    -- Enforce one active document per (specialist, document_type).
    -- A new ingest for an specialist+type UPDATES rather than inserts (loader uses ON CONFLICT).
    UNIQUE (specialist_id, document_type)
);

CREATE INDEX IF NOT EXISTS idx_identity_docs_specialist
    ON specialist.identity_documents(specialist_id);

CREATE INDEX IF NOT EXISTS idx_identity_docs_type
    ON specialist.identity_documents(document_type);

CREATE INDEX IF NOT EXISTS idx_identity_docs_last4
    ON specialist.identity_documents(document_last_4)
    WHERE document_last_4 IS NOT NULL;

-- V-gate: SELECT COUNT(*) FROM specialist.identity_documents → 0 immediately after this migration.
-- V-gate: after Aadhaar CSV ingest, SELECT COUNT(*) FROM specialist.identity_documents
--         WHERE document_type='aadhaar' → matches CSV row count (±5% for unresolved emp_ids).

INSERT INTO migrations.applied(name) VALUES ('031_specialist_identity_documents') ON CONFLICT DO NOTHING;
