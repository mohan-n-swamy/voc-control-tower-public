-- 114_voc_case_signals.down.sql
BEGIN;
DROP TRIGGER IF EXISTS trg_case_signals_change_at ON voc.case_signals;
DROP FUNCTION IF EXISTS voc.case_signals_set_change_at();
DROP TABLE IF EXISTS voc.case_signals;
DELETE FROM migrations.applied WHERE name = '114_voc_case_signals';
COMMIT;
