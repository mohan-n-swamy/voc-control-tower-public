-- Reverses 094_grant_fixes.sql (NEUTRALISED).
--
-- The forward mig is now a ledger-only no-op (see 094_grant_fixes.sql
-- header for the full rationale). The down-mig therefore just removes the
-- ledger row so a roll-forward + rollback drill returns to the pre-094
-- ledger state.
--
-- IMPORTANT: do NOT re-grant `SELECT ON customer_360.customer` to
-- voc_orchestrator or voc_freshdesk_recent here. The canonical state on
-- those roles is the column-level grant established by migs 098 + 099.
-- Restoring whole-table SELECT would defeat the PII safe-view boundary the
-- column-level grants enforce.

BEGIN;

DELETE FROM migrations.applied WHERE name = '094_grant_fixes';

COMMIT;
