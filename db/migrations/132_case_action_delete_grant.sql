-- 132_case_action_delete_grant.sql
--
-- Grants voc_aggregator DELETE on voc_complaints.case_action.
--
-- Caught 2026-06-21 (spec 057 #10): the case_action TTL purge worker could
-- never run. voc_aggregator is the table's writer (mig 076 granted
-- INSERT/SELECT/REFERENCES/TRIGGER) and shows as tableowner, but DELETE was
-- never granted and the owner-implicit privilege does not apply here
-- (has_table_privilege(voc_aggregator, ..., 'DELETE') = false). Without DELETE
-- the purge failed 'permission denied', so the table grew unbounded to 17K rows
-- (> 12K data-quality threshold).
--
-- voc_aggregator is the canonical single-writer for case_action, so granting it
-- DELETE keeps the single-writer invariant intact (the writer role is exempt).
--
-- Idempotent: GRANT is a no-op if already granted.

GRANT DELETE ON voc_complaints.case_action TO voc_aggregator;

INSERT INTO migrations.applied(name)
VALUES ('132_case_action_delete_grant')
ON CONFLICT DO NOTHING;
