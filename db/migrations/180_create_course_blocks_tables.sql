-- 180_create_course_blocks_tables.up.sql
-- 2026-07-26  TrainingAcademy LMS v3 — create course_blocks and block_members tables
--
-- BACKGROUND:
-- v1.1+ organizes courses into teachable blocks (modules, lessons, or thematic groups).
-- This migration creates the schema to support course block definitions and membership.
--
-- TrainingAcademy.course_blocks:
--   Defines a named block (e.g. "Phlebotomy Module 1", "Safety Induction Part A").
--   Each block has a tier (Mandatory, Specialised, Mastery) and target audience
--   (At-home, ServiceHub, Both).
--   Actively managed by admins; initially empty, rows added via academy_api admin UI.
--
-- TrainingAcademy.block_members:
--   Maps courses to blocks with a position (order) within the block.
--   Course → Block relationship is many-to-many (a course can belong to multiple blocks).
--   Position enforces ordering within a block (e.g. "Safety" is block position 1,
--   "Phlebotomy" is position 2).
--
-- Rollback: 180_create_course_blocks_tables.down.sql

BEGIN;

-- ===========================================================================
-- TrainingAcademy.course_blocks — block definitions (v1.1+ schema)
-- ===========================================================================

CREATE TABLE TrainingAcademy.course_blocks (
  block_id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  block_name TEXT NOT NULL UNIQUE,
  description TEXT,
  audience TEXT NOT NULL CHECK (audience IN ('At-home', 'ServiceHub', 'Both')),
  tier TEXT NOT NULL CHECK (tier IN ('Mandatory', 'Specialised', 'Mastery')),
  active BOOLEAN NOT NULL DEFAULT TRUE,
  created_at TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT NOW(),
  created_by TEXT NOT NULL,
  last_edited_at TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT NOW(),
  last_edited_by TEXT NOT NULL
);

COMMENT ON TABLE TrainingAcademy.course_blocks IS
  'Named teachable blocks (e.g. "Safety Induction Part A"). '
  'Grain: one row per block. Audience and tier determine applicability. '
  'Active flag soft-deletes blocks from UI without data loss.';

-- ===========================================================================
-- TrainingAcademy.block_members — course membership in blocks (v1.1+ schema)
-- ===========================================================================

CREATE TABLE TrainingAcademy.block_members (
  block_id UUID NOT NULL REFERENCES TrainingAcademy.course_blocks(block_id) ON DELETE CASCADE,
  course_name TEXT NOT NULL REFERENCES TrainingAcademy.course_config(course_name) ON DELETE CASCADE,
  position INT NOT NULL,
  added_at TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT NOW(),
  PRIMARY KEY (block_id, course_name),
  UNIQUE (block_id, position)
);

COMMENT ON TABLE TrainingAcademy.block_members IS
  'Maps courses into blocks with an order. '
  'Grain: one row per (block, course) pair. '
  'Position is unique within a block (enforces ordering). '
  'Cascading deletes preserve referential integrity.';

CREATE INDEX idx_block_members_by_course ON TrainingAcademy.block_members(course_name);

-- ===========================================================================
-- GRANTs — single-writer canon (writer = voc_academy via admin UI)
-- ===========================================================================

GRANT SELECT, INSERT, UPDATE, DELETE ON TrainingAcademy.course_blocks TO voc_academy;
GRANT SELECT, INSERT, UPDATE, DELETE ON TrainingAcademy.block_members TO voc_academy;

-- Reader fan-out (all voc_* services can read block definitions)
GRANT SELECT ON TrainingAcademy.course_blocks TO
    voc_orchestrator, voc_llm_extract, voc_case_summary, voc_specialist_sync,
    voc_sheet_sync, voc_freshdesk_webhook, voc_pattern_detect, voc_stt_worker,
    voc_cdr_import, voc_email_dispatch, voc_coc_catalog, voc_hub_org,
    voc_request_journey, voc_penalty, voc_roster, voc_nps, voc_specialist_360,
    voc_customer_360;

GRANT SELECT ON TrainingAcademy.block_members TO
    voc_orchestrator, voc_llm_extract, voc_case_summary, voc_specialist_sync,
    voc_sheet_sync, voc_freshdesk_webhook, voc_pattern_detect, voc_stt_worker,
    voc_cdr_import, voc_email_dispatch, voc_coc_catalog, voc_hub_org,
    voc_request_journey, voc_penalty, voc_roster, voc_nps, voc_specialist_360,
    voc_customer_360;

INSERT INTO migrations.applied(name)
VALUES ('180_create_course_blocks_tables')
ON CONFLICT DO NOTHING;

COMMIT;
