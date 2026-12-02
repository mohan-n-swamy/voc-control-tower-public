-- 043_coc_catalog_label_uniqueness_fix.down.sql
-- Restores the stricter UNIQUE constraint from 042. Will FAIL if duplicate
-- labels across domains exist (which is why we relaxed it forward).

BEGIN;

ALTER TABLE coc_catalog.violation_rule
  DROP CONSTRAINT IF EXISTS uq_violation_context_version_domain_label;

ALTER TABLE coc_catalog.violation_rule
  ADD CONSTRAINT uq_violation_context_version_label
    UNIQUE (context, version, label_normalized);

COMMIT;
