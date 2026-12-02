-- Migration 096: add call metadata columns to cdr.import_row
--
-- Enables filtering by answered status, call date/time, and duration
-- when linking CDR recordings to VOC complaints. Without these fields,
-- we cannot distinguish answered calls from unanswered ring attempts,
-- and cannot order multiple calls to the same customer chronologically.
--
-- Idempotent: IF NOT EXISTS guards on each ADD COLUMN.

ALTER TABLE cdr.import_row
  ADD COLUMN IF NOT EXISTS call_status    TEXT,        -- 'Answered' | 'Unanswered' | 'Unknown'
  ADD COLUMN IF NOT EXISTS call_started_at TIMESTAMPTZ, -- combined Call Date + Start Time (IST)
  ADD COLUMN IF NOT EXISTS talk_time_s    INTEGER,     -- talk duration in seconds (0 for unanswered)
  ADD COLUMN IF NOT EXISTS agent_name     TEXT,        -- e.g. 'SupportLead VOC', 'support agent a'
  ADD COLUMN IF NOT EXISTS agent_email    TEXT;        -- mapped from agent_name (populated by worker)

-- Index to find all answered calls for a phone, ordered by time
CREATE INDEX IF NOT EXISTS idx_cdr_row_phone_answered
  ON cdr.import_row (customer_phone, call_started_at DESC)
  WHERE call_status = 'Answered' AND talk_time_s > 0;

-- Grant voc_orchestrator read access (API role for /call-attempts endpoint)
GRANT USAGE ON SCHEMA cdr TO voc_orchestrator;
GRANT SELECT ON cdr.import_row, cdr.import_file TO voc_orchestrator;
