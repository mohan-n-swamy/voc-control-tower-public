-- Restores UNIQUE(sheet_source, sheet_row_num). Rows inserted after 242 can share a row number
-- with an older row, so the later duplicates lose their row number first (it is reference-only).
-- Rolling back also needs the pre-T-25 worker, or new complaints are skipped again.
BEGIN;

UPDATE voc.complaint c
   SET sheet_row_num = NULL
 WHERE c.sheet_row_num IS NOT NULL
   AND EXISTS (
       SELECT 1 FROM voc.complaint o
        WHERE o.sheet_source = c.sheet_source
          AND o.sheet_row_num = c.sheet_row_num
          AND o.complaint_id < c.complaint_id
   );

ALTER TABLE voc.complaint
  ADD CONSTRAINT complaint_sheet_source_sheet_row_num_key UNIQUE (sheet_source, sheet_row_num);

DELETE FROM migrations.applied WHERE name = '242_voc_complaint_drop_row_num_key';

COMMIT;
