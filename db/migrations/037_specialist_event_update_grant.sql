-- 037_specialist_event_update_grant.sql
--
-- Grants UPDATE on specialist.event to voc_orchestrator + voc_llm_extract + voc_pattern_detect.
--
-- Why this exists (2026-05-12 A1 fix):
--   nps_comment_extract worker switched from INSERT … ON CONFLICT DO NOTHING to
--   INSERT … ON CONFLICT DO UPDATE so partial baseline rows get merged with new
--   enrichment keys (summary_text, matched_coc_ids, sentiment, theme). The
--   ON CONFLICT DO UPDATE clause requires UPDATE privilege; previous migrations
--   008 + 016 only granted INSERT + SELECT.
--
-- Agent-override invariant (NON-NEGOTIABLE):
--   The UPDATE clause in _insert_event() includes a WHERE filter that excludes
--   rows with payload->>'agent_override' = 'true'. This means even with UPDATE
--   privilege, the worker CANNOT overwrite human VoC-associate edits. The guard
--   is in the SQL, not in the grant — defense in depth.

GRANT UPDATE ON specialist.event TO voc_orchestrator;
GRANT UPDATE ON specialist.event TO voc_llm_extract;
GRANT UPDATE ON specialist.event TO voc_pattern_detect;
