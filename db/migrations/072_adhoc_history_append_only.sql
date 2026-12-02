-- 072_adhoc_history_append_only.sql
-- 2026-05-14  M15 — enforce append-only on adhoc.complaint_history
--
-- Issue
-- -----
-- Mig 071 declared "no UPDATE/DELETE/TRUNCATE granted = append-only" but
-- voc_adhoc OWNS the table → owner-implicit privileges include all of
-- UPDATE/DELETE/TRUNCATE/SELECT/INSERT/REFERENCES/TRIGGER. The explicit
-- `GRANT SELECT, INSERT` was a no-op since the owner already has more.
--
-- Caught live by M15-G2 G-guard (data-quality-check.sh):
-- "3 non-admin UPDATE/DELETE/TRUNCATE grants on history (must be 0)".
--
-- Fix: REVOKE the dangerous owner-implicit privileges from voc_adhoc.
-- voc_adhoc retains SELECT + INSERT (the documented contract). REFERENCES
-- and TRIGGER are harmless to retain.
--
-- Result: the mig 071 spec's "INSERT-only enforced via GRANT" becomes TRUE
-- in mechanism, not just intent. Honor-system DNA → mechanism DNA.
--
-- Rollback: 072_adhoc_history_append_only.down.sql

BEGIN;

REVOKE UPDATE, DELETE, TRUNCATE ON adhoc.complaint_history FROM voc_adhoc;

-- Belt-and-suspenders: same REVOKE on extractor_log? No — extractor_log
-- gets ROW-level UPDATE (cost backfill / retry counters) on its own writer
-- ops. We REVOKE only on history where append-only is the canon invariant.

INSERT INTO migrations.applied(name)
    VALUES ('072_adhoc_history_append_only')
    ON CONFLICT DO NOTHING;

COMMIT;
