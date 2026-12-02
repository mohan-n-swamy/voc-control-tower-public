-- 186_academy_event_view_expose_175_columns.sql
--
-- 2026-07-30 — recreate training.academy_module_event_v so it exposes the
-- mig-175 base-table columns (time_spent_seconds, max_attempts).
--
-- Why: the view is `SELECT event.*` (mig 163) — the * expands at CREATE
-- time, so a view created before mig 175 never picked up the new columns.
-- learner_service._SCORES_SQL reads ev.time_spent_seconds / ev.max_attempts
-- → UndefinedColumn 500 on GET /v1/TrainingAcademy/learner/{code} (found 2026-07-30
-- while fixing the PR-#120 wave-ladder drift on the same endpoint).
--
-- DROP + CREATE (not CREATE OR REPLACE): the re-expanded * inserts the new
-- columns before canonical_module_identity — a column-order change REPLACE
-- rejects. Probe 2026-07-30: zero dependent views on prod, drop is safe.
-- Definition below is mig 163 verbatim; only the expansion changes.

BEGIN;

DROP VIEW IF EXISTS training.academy_module_event_v;

CREATE VIEW training.academy_module_event_v AS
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
VALUES ('186_academy_event_view_expose_175_columns')
    ON CONFLICT DO NOTHING;

COMMIT;
