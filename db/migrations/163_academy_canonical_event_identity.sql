-- 163_academy_canonical_event_identity.sql
-- Normalize legacy name-key module events onto the current positional
-- curriculum without an OR join. Ambiguous duplicate names deliberately keep
-- their legacy identity and therefore fail closed instead of duplicating rows.

BEGIN;

CREATE OR REPLACE VIEW training.academy_module_event_v AS
WITH unique_current_names AS (
    SELECT training_name,
           module_name,
           MIN(module_identity) AS canonical_module_identity
      FROM training.current_curriculum_module_v
     GROUP BY training_name, module_name
    HAVING COUNT(*) = 1
)
SELECT event.*,
       COALESCE(
           CASE
               WHEN event.module_position IS NULL
               THEN names.canonical_module_identity
           END,
           event.module_identity
       ) AS canonical_module_identity
  FROM training.mple_module_event event
  LEFT JOIN unique_current_names names
    ON names.training_name = event.training_name
   AND names.module_name = event.module_name;

ALTER VIEW training.academy_module_event_v OWNER TO voc_training;

GRANT SELECT ON training.academy_module_event_v TO
    voc_orchestrator, voc_llm_extract, voc_case_summary, voc_specialist_sync,
    voc_sheet_sync, voc_freshdesk_webhook, voc_pattern_detect, voc_stt_worker,
    voc_cdr_import, voc_email_dispatch, voc_coc_catalog, voc_hub_org,
    voc_request_journey, voc_penalty, voc_roster, voc_nps, voc_specialist_360,
    voc_customer_360;

REVOKE ALL ON training.academy_module_event_v FROM PUBLIC;

COMMENT ON VIEW training.academy_module_event_v IS
    'Mple module events with legacy names normalized to an unambiguous current curriculum identity; duplicate names fail closed.';
COMMENT ON COLUMN training.academy_module_event_v.canonical_module_identity IS
    'Current positional identity, exact legacy-name identity, or unmatched legacy identity when the current name is ambiguous.';

INSERT INTO migrations.applied(name)
VALUES ('163_academy_canonical_event_identity')
    ON CONFLICT DO NOTHING;

COMMIT;
