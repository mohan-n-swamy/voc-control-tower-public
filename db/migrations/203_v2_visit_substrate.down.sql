-- 203 down — DERIVED from C2a CODE: "drops attendance then session then trainer_request,
-- deletes place-40 state_code rows, deletes the ledger row." The C2b R60 view is appended
-- to the up AFTER the tables, so it must be dropped BEFORE them.
BEGIN;
DROP VIEW  IF EXISTS specialist_wbr.certification_due_v;
DROP TABLE IF EXISTS training_offline.attendance;
DROP TABLE IF EXISTS training_offline.session;
DROP TABLE IF EXISTS specialist_wbr.trainer_request;
DELETE FROM specialist_wbr.state_code WHERE place_code = 40;
DELETE FROM migrations.applied WHERE name = '203_v2_visit_substrate';
COMMIT;
-- Does NOT drop schema specialist_wbr (owned by 200). training_offline is created here with
-- IF NOT EXISTS and may be shared with V2-LOG (206, reserved) — left in place deliberately.
