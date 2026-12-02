-- 112_voc_aggregator_voc_complaint_grants.sql
-- 2026-05-17 (evening) — Bug D unblock.
--
-- M16 Phase 1c sheet-gap backfill (_voc_complaints_sheet_gap.py) reads the
-- Customer VOC Google Sheet and INSERTs rows into voc.complaint, which the
-- backfill-legacy subcommand then lifts into voc_complaints.case.
--
-- Probe 2026-05-17 evening: subcommand reported clear error:
--   "voc_aggregator lacks INSERT on voc.complaint —
--    Mig 080 candidate: GRANT INSERT, UPDATE ON voc.complaint TO voc_aggregator;"
-- Plus a separate sequence permission error:
--   "permission denied for sequence complaint_complaint_id_seq"
--
-- Mig 076 §8 (per spec) granted SELECT only. The sheet-gap pipeline requires
-- INSERT (new rows) + sequence usage (PK default). UPDATE is included to
-- support future re-runs / dedupe-on-conflict semantics.
--
-- Probe context: Bug D root cause is incomplete migration — only nps_flagged
-- of the 5 _LIVE_SOURCES in voc_complaints.case is producing data. The
-- sheet-gap pipeline bridges Apr 1 → today using the human-maintained
-- Customer VOC sheet (1,515 in-range rows found 2026-05-17).

BEGIN;

GRANT INSERT, UPDATE ON voc.complaint TO voc_aggregator;
GRANT USAGE, SELECT, UPDATE ON SEQUENCE voc.complaint_complaint_id_seq TO voc_aggregator;

INSERT INTO migrations.applied(name)
  VALUES ('112_voc_aggregator_voc_complaint_grants')
    ON CONFLICT DO NOTHING;

COMMIT;
