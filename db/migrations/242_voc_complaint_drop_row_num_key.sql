-- 242_voc_complaint_drop_row_num_key.sql — a sheet row number is a position, not an identity (T-25), 2026-10-22.
--
-- backfill-sheet-gap inserted with ON CONFLICT (sheet_source, sheet_row_num) DO NOTHING. Rows
-- deleted near the top of the Customer VOC sheet shifted every later row onto a number an older
-- complaint held, so new complaints were skipped as duplicates: 52 September rows reached
-- voc.complaint against 1,519 in the sheet (probe 2026-10-22). The worker now keys on ticket_id
-- (UNIQUE, kept) or, for rows without one, the content key (date, request_id, complaint_summary).
-- Positions repeat once rows move, so the unique constraint on them has to go.
--
-- Only this table changes. training.complaint_link and training.vpp_mp_event keep their own
-- (sheet_source, sheet_row_num) keys; their syncs upsert on them by design.
BEGIN;

ALTER TABLE voc.complaint DROP CONSTRAINT IF EXISTS complaint_sheet_source_sheet_row_num_key;

INSERT INTO migrations.applied(name) VALUES ('242_voc_complaint_drop_row_num_key') ON CONFLICT DO NOTHING;

COMMIT;
