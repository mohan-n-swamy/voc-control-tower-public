-- 224 down — revoke the hub-register read grants this migration gave voc_people.
REVOKE SELECT ON hub_org.city FROM voc_people;
REVOKE SELECT ON hub_org.hub  FROM voc_people;
REVOKE USAGE ON SCHEMA hub_org FROM voc_people;

DELETE FROM migrations.applied WHERE name = '224_shell_context_hub_org_grants';
