-- 077_voc_complaints_owner_fixup.sql
-- 2026-05-14  M16 Phase 1a fixup — reassign voc_complaints.* table ownership
--             from voc_ct_admin → voc_aggregator
--
-- Why: mig 076 set schema owner to voc_aggregator but tables created with
-- CREATE TABLE inherit current_user (voc_ct_admin) as owner. Single-writer
-- canon (M14/M15 pattern) requires the table-owning role to match the
-- single-writer role.
--
-- Caught live during Stage-4 verification: \dt showed voc_ct_admin as owner
-- vs voc_social_ingest/voc_adhoc patterns.
--
-- Sequences inherit table owner so they're reassigned automatically with
-- REASSIGN OWNED BY pattern.

BEGIN;

ALTER TABLE voc_complaints.case              OWNER TO voc_aggregator;
ALTER TABLE voc_complaints.case_action       OWNER TO voc_aggregator;
ALTER TABLE voc_complaints.sync_state        OWNER TO voc_aggregator;
ALTER TABLE voc_complaints.sheet_write_queue OWNER TO voc_aggregator;
ALTER TABLE voc_complaints.stakeholder       OWNER TO voc_aggregator;

ALTER SEQUENCE voc_complaints.case_voc_case_id_seq             OWNER TO voc_aggregator;
ALTER SEQUENCE voc_complaints.case_action_action_id_seq        OWNER TO voc_aggregator;
ALTER SEQUENCE voc_complaints.sheet_write_queue_queue_id_seq   OWNER TO voc_aggregator;
ALTER SEQUENCE voc_complaints.stakeholder_stakeholder_id_seq   OWNER TO voc_aggregator;

-- Re-assert REVOKE on case_action (mig 076 §8) — re-runs idempotently
-- now that ownership is voc_aggregator (owner-implicit privileges return)
REVOKE UPDATE, DELETE, TRUNCATE ON voc_complaints.case_action FROM voc_aggregator;

INSERT INTO migrations.applied(name)
    VALUES ('077_voc_complaints_owner_fixup')
    ON CONFLICT DO NOTHING;

COMMIT;
