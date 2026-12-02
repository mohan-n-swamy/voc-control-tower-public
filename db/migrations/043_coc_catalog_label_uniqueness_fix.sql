-- 043_coc_catalog_label_uniqueness_fix.sql
-- 2026-05-13  Fix-forward to 042: relax label uniqueness to include domain
--
-- Found during M1 Stage 5 bootstrap: at-home CoC has the same label
-- ("Using fraudulent bills for emergency leave") in BOTH collection_sop and
-- behavioural domains. That is legitimate — same offense, different
-- domains' rule rows. Original UNIQUE (context, version, label_normalized)
-- in 042 was too tight.
--
-- Replacement: UNIQUE (context, version, domain, label_normalized) — keeps
-- the "no dup label per (context, version, domain)" invariant while allowing
-- cross-domain duplication.
-- ----------------------------------------------------------------------------

BEGIN;

ALTER TABLE coc_catalog.violation_rule
  DROP CONSTRAINT IF EXISTS uq_violation_context_version_label;

ALTER TABLE coc_catalog.violation_rule
  ADD CONSTRAINT uq_violation_context_version_domain_label
    UNIQUE (context, version, domain, label_normalized);

INSERT INTO migrations.applied(name) VALUES ('043_coc_catalog_label_uniqueness_fix') ON CONFLICT DO NOTHING;

COMMIT;
