-- 127_llm_extract_callback_queue_grant.sql
--
-- Grants voc_llm_extract SELECT + UPDATE on nps.callback_queue.
--
-- Caught 2026-05-26 investigating a 100%-failing pipeline sweeper. Two bugs
-- stacked in llm_extract_worker:
--   1. messages.create() enabled extended thinking AND forced tool use
--      (tool_choice:any) → Anthropic 400 on every call (UPSTREAM, exit 1).
--   2. The worker connected as voc_orchestrator (read-only on nps.extraction)
--      instead of its designated writer role voc_llm_extract. Fixing the role
--      revealed voc_llm_extract had no grant on nps.callback_queue, which the
--      worker reads (dequeue) and updates (state: transcribed → extracted).
--
-- voc_orchestrator owned callback_queue access historically, which is why the
-- worker was (wrongly) using that role. The correct fix is least-privilege:
-- the extraction writer gets exactly the queue access it needs.
--
-- Idempotent: GRANT is a no-op if already granted.

GRANT SELECT, UPDATE ON nps.callback_queue TO voc_llm_extract;
