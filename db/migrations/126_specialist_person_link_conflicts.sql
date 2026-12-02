-- 126_specialist_person_link_conflicts.sql
--
-- Sidecar table for the Phase B PAN-signature corroboration check.
--
-- Phase B promotes PAN to a person_link signature (linked_via='pan_verified').
-- BUT — pure PAN-match is risky: if two genuinely-different humans share a
-- PAN (twin / fraud / HR data-entry typo), pure-PAN would merge them and
-- poison all downstream FieldSpecialist-360 metrics (VPP avg, NPS roll-up, cumulative
-- penalty thresholds, leaderboard).
--
-- The corroboration rule (locked 2026-05-20 stress-test iter 2):
--   Auto-merge ONLY when the PAN-match group has:
--     name_canonical similarity OR same mobile_number across the group.
--   If neither holds → write a row HERE, leave the specialist_ids pre-merge.
--   QA reviews this table to resolve (or override) the conflict.
--
-- Pre-existing reference: out of 542 PANs ingested 2026-05-20,
-- 16 surfaced name-disagreement in the dry-run. 1 of those (ABCDE1234F —
-- 'person alpha' vs 'person beta') is a textbook bad-merge case;
-- the other 15 look like name-format variants and Phase B will likely
-- merge them after normalisation.
--
-- Sole writer: tools/rebuild_person_link.py (PAN-signature pass).
-- Sole reader (today): humans via psql / future specialist-360 QA UI.
--
-- Idempotent: UNIQUE on (signature, signature_value) so re-runs UPSERT.

CREATE TABLE IF NOT EXISTS specialist.person_link_conflicts (
    conflict_id       BIGSERIAL PRIMARY KEY,
    signature         TEXT NOT NULL,        -- 'pan' (future: 'aadhaar', 'driving_licence', 'passport')
    signature_value   TEXT NOT NULL,        -- the actual PAN (e.g. 'ABCDE1234F')
    specialist_ids        BIGINT[] NOT NULL,    -- the set of specialist_ids that share the signature
    reason            TEXT NOT NULL,        -- 'name_mismatch' | 'mobile_mismatch' | 'name_and_mobile_mismatch'
    details           JSONB NOT NULL,       -- {names:['x','y'], mobiles:['a','b'], ...}
    detected_at       TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    resolved_at       TIMESTAMPTZ,          -- NULL while pending QA
    resolution        TEXT,                 -- 'merge_accepted' | 'split_kept' | 'investigate' | free-text
    resolver          TEXT,                 -- QA user email/handle
    UNIQUE (signature, signature_value)
);

CREATE INDEX IF NOT EXISTS person_link_conflicts_unresolved_idx
    ON specialist.person_link_conflicts (detected_at DESC)
    WHERE resolved_at IS NULL;

COMMENT ON TABLE specialist.person_link_conflicts IS
  'Phase B safety net: PAN-match groups that failed the name/mobile corroboration check. Sole writer is tools/rebuild_person_link.py; humans resolve via specialist-360 QA (UI TBD).';
COMMENT ON COLUMN specialist.person_link_conflicts.signature IS
  'Identity signature class. Today: pan. Future: aadhaar, driving_licence, passport.';
COMMENT ON COLUMN specialist.person_link_conflicts.reason IS
  'Why corroboration failed. name_mismatch: names diverge after normalisation. mobile_mismatch: mobiles diverge. name_and_mobile_mismatch: both.';

GRANT SELECT, INSERT, UPDATE, DELETE ON specialist.person_link_conflicts TO voc_ct_admin;
GRANT USAGE ON SEQUENCE specialist.person_link_conflicts_conflict_id_seq TO voc_ct_admin;
GRANT SELECT ON specialist.person_link_conflicts TO voc_specialist_360;

-- V-gate: SELECT COUNT(*) FROM specialist.person_link_conflicts → 0 immediately after migration.
-- V-gate post-Phase-B: after tools/rebuild_person_link.py runs, COUNT(*) > 0
--   reflects the corroboration-failed groups (expected ≤ a handful for the
--   2026-05-20 PAN seed; tracks ABCDE1234F-style cases).

INSERT INTO migrations.applied(name) VALUES ('126_specialist_person_link_conflicts') ON CONFLICT DO NOTHING;
