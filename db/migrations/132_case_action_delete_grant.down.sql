-- 132_case_action_delete_grant.down.sql
REVOKE DELETE ON voc_complaints.case_action FROM voc_aggregator;
