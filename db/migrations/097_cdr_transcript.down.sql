-- Reverses 097_cdr_transcript.sql
-- Drops cdr.call_summary_llm and cdr.call_transcript (in dependency order),
-- including their indexes and sequences.
-- Revokes the voc_orchestrator grants added by this migration.
-- Safe to re-run: DROP ... IF EXISTS throughout.
--
-- Dependency order: call_summary_llm references call_transcript via FK,
-- so call_summary_llm must be dropped first.
--
-- Data note: this permanently destroys any STT transcripts and LLM summaries
-- stored in these tables. Only apply in a rollback drill on a non-production
-- database.
--
-- Rollback ordering: run this (097.down) before 096.down.sql, since
-- 097 grants USAGE on cdr schema to voc_orchestrator (which 096.down revokes).

BEGIN;

-- 1. Revoke grants added by 097
REVOKE SELECT, INSERT, UPDATE ON cdr.call_summary_llm FROM voc_orchestrator;
REVOKE SELECT, INSERT, UPDATE ON cdr.call_transcript FROM voc_orchestrator;
REVOKE USAGE, SELECT ON SEQUENCE cdr.call_summary_llm_summary_id_seq FROM voc_orchestrator;
REVOKE USAGE, SELECT ON SEQUENCE cdr.call_transcript_transcript_id_seq FROM voc_orchestrator;
-- Do NOT revoke USAGE on schema cdr here; 096 granted it too. 096.down handles that.

-- 2. Drop cdr.call_summary_llm first (it FK-references cdr.call_transcript)
DROP TABLE IF EXISTS cdr.call_summary_llm CASCADE;

-- 3. Drop cdr.call_transcript
DROP TABLE IF EXISTS cdr.call_transcript CASCADE;

COMMIT;
