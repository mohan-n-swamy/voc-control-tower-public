-- 077_voc_complaints_owner_fixup.down.sql
-- Reverse: hand ownership back to voc_ct_admin (breaks single-writer canon).
-- WARNING: re-introduces owner-implicit UPDATE/DELETE rights on case_action.

BEGIN;

ALTER TABLE voc_complaints.case              OWNER TO voc_ct_admin;
ALTER TABLE voc_complaints.case_action       OWNER TO voc_ct_admin;
ALTER TABLE voc_complaints.sync_state        OWNER TO voc_ct_admin;
ALTER TABLE voc_complaints.sheet_write_queue OWNER TO voc_ct_admin;
ALTER TABLE voc_complaints.stakeholder       OWNER TO voc_ct_admin;

ALTER SEQUENCE voc_complaints.case_voc_case_id_seq             OWNER TO voc_ct_admin;
ALTER SEQUENCE voc_complaints.case_action_action_id_seq        OWNER TO voc_ct_admin;
ALTER SEQUENCE voc_complaints.sheet_write_queue_queue_id_seq   OWNER TO voc_ct_admin;
ALTER SEQUENCE voc_complaints.stakeholder_stakeholder_id_seq   OWNER TO voc_ct_admin;

DELETE FROM migrations.applied WHERE name = '077_voc_complaints_owner_fixup';

COMMIT;
