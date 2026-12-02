-- 155_academy_digest_writer_grant.sql
-- Runtime login for F33 digest snapshots. voc_academy remains NOLOGIN owner;
-- voc_orchestrator gets append-only authority on this one table.

BEGIN;

GRANT SELECT, INSERT
    ON TrainingAcademy.published_report_snapshot
    TO voc_orchestrator;

GRANT USAGE, SELECT
    ON SEQUENCE TrainingAcademy.published_report_snapshot_snapshot_id_seq
    TO voc_orchestrator;

REVOKE UPDATE, DELETE
    ON TrainingAcademy.published_report_snapshot
    FROM voc_orchestrator;

INSERT INTO migrations.applied(name)
VALUES ('155_academy_digest_writer_grant')
ON CONFLICT DO NOTHING;

COMMIT;
