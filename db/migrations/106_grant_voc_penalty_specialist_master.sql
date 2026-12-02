-- 106_grant_voc_penalty_specialist_master.sql
--
-- 2026-05-17 — penalty_sheet_sync worker needs to JOIN specialist.master for
-- emp_id → specialist_id resolution. voc_penalty role (the canonical writer for
-- penalty.event) had no SELECT grant on specialist.master, forcing the worker to
-- use admin credentials. This migration grants the minimum needed for the
-- worker to run with the proper least-privilege role.
--
-- Why USAGE on schema specialist: PG requires schema USAGE before any table
-- access, even SELECT.
--
-- Why columns emp_id + specialist_id only (not whole row): least-privilege.
-- penalty sync only needs the emp_id → specialist_id translation table.
--
-- V-gate: docker exec -e DATABASE_URL=...voc_penalty... voc-ct-penalty \
--           python -m src.workers.penalty_sheet_sync --dry-run --emp-id 2365
--         should report 2 parsed penalties (SampleSpecialist audit fails) instead
--         of the prior "permission denied for schema specialist" error.
--
-- G-guard: this grant is durable; future workers can read emp_id mapping
-- without extra grants. If new sync workers ever need additional specialist.master
-- columns, add a separate column-specific grant rather than widening this one.

BEGIN;

GRANT USAGE ON SCHEMA specialist TO voc_penalty;
GRANT SELECT (emp_id, specialist_id, name_canonical) ON specialist.master TO voc_penalty;

INSERT INTO migrations.applied(name)
VALUES ('106_grant_voc_penalty_specialist_master')
    ON CONFLICT DO NOTHING;

COMMIT;
