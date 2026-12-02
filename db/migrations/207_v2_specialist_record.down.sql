-- 207_v2_specialist_record.down.sql — reverses 207 only.
--
-- Guarded DROP: if MEA-5 has already fed rows into difficult_vein_event,
-- the table is live and dropping it destroys the feed — STOP (raise) rather
-- than lose data. Does NOT drop schema specialist_wbr and does NOT touch
-- intervention / trainer_request (owned by 200 / 203).

DO $$
DECLARE
  dv_rows BIGINT;
BEGIN
  IF EXISTS (
    SELECT 1 FROM information_schema.tables
     WHERE table_schema = 'specialist_wbr' AND table_name = 'difficult_vein_event'
  ) THEN
    SELECT COUNT(*) INTO dv_rows FROM specialist_wbr.difficult_vein_event;
    IF dv_rows > 0 THEN
      RAISE EXCEPTION 'STOP: specialist_wbr.difficult_vein_event holds % MEA-5 rows; refusing to drop', dv_rows;
    END IF;
    DROP INDEX IF EXISTS specialist_wbr.idx_dv_event_state;
    DROP INDEX IF EXISTS specialist_wbr.idx_dv_event_specialist_at;
    DROP TABLE specialist_wbr.difficult_vein_event;
  END IF;

  IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'voc_specialist_360') THEN
    REVOKE SELECT, INSERT, UPDATE ON specialist_wbr.intervention FROM voc_specialist_360;
    REVOKE USAGE, SELECT ON SEQUENCE specialist_wbr.intervention_intervention_id_seq FROM voc_specialist_360;
    REVOKE SELECT, INSERT, UPDATE ON specialist_wbr.trainer_request FROM voc_specialist_360;
    REVOKE USAGE, SELECT ON SEQUENCE specialist_wbr.trainer_request_request_id_seq FROM voc_specialist_360;
    REVOKE SELECT, UPDATE ON specialist_wbr.difficult_vein_event FROM voc_specialist_360;
  END IF;
END
$$;

DELETE FROM migrations.applied WHERE name = '207_v2_specialist_record';
