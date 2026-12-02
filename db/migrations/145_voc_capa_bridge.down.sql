-- 145_voc_capa_bridge.down.sql — rollback only when no durable bridge truth exists.
BEGIN;

DO $do$
DECLARE
    has_rows BOOLEAN;
    table_name TEXT;
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM migrations.applied WHERE name = '145_voc_capa_bridge'
    ) THEN
        RAISE EXCEPTION
            'migration 145 rollback refused: ownership marker is missing';
    END IF;

    FOREACH table_name IN ARRAY ARRAY[
        'capa_export_outbox',
        'capa_link',
        'capa_snapshot'
    ]
    LOOP
        IF to_regclass('voc_complaints.' || table_name) IS NOT NULL THEN
            EXECUTE format(
                'SELECT EXISTS (SELECT 1 FROM voc_complaints.%I LIMIT 1)',
                table_name
            ) INTO has_rows;
            IF has_rows THEN
                RAISE EXCEPTION
                    'migration 145 rollback refused: voc_complaints.% contains durable CAPA bridge data',
                    table_name;
            END IF;
        END IF;
    END LOOP;

    IF EXISTS (
        SELECT 1
        FROM pg_attribute
        WHERE attrelid = 'voc_complaints.case'::regclass
          AND attname = 'capa_department'
          AND NOT attisdropped
    ) THEN
        EXECUTE $sql$
            SELECT EXISTS (
                SELECT 1
                FROM voc_complaints.case
                WHERE capa_department IS NOT NULL
                   OR capa_is_systemic
                   OR capa_root_cause_draft IS NOT NULL
                   OR capa_root_cause_depth IS NOT NULL
                   OR capa_supporting_evidence_links <> '[]'::jsonb
                   OR capa_owner_email IS NOT NULL
                   OR capa_due_date IS NOT NULL
                   OR capa_customers_affected <> 1
                   OR capa_monetary_impact IS NOT NULL
                   OR capa_sla_breaches <> ''
                   OR capa_iap_action_applied IS NOT NULL
                   OR capa_penalty_type IS NOT NULL
                   OR capa_penalty_amount_inr IS NOT NULL
                   OR capa_penalty_points_applied IS NOT NULL
                   OR capa_evidence_excerpt IS NOT NULL
                   OR capa_auto_export
                   OR capa_corrective_action_captured_at IS NOT NULL
                LIMIT 1
            )
        $sql$ INTO has_rows;
        IF has_rows THEN
            RAISE EXCEPTION
                'migration 145 rollback refused: voc_complaints.case contains durable CAPA closure data';
        END IF;
    END IF;
END
$do$;

DROP TABLE voc_complaints.capa_snapshot;
DROP TABLE voc_complaints.capa_link;
DROP TABLE voc_complaints.capa_export_outbox;

ALTER TABLE voc_complaints.case
    DROP COLUMN capa_corrective_action_captured_at,
    DROP COLUMN capa_auto_export,
    DROP COLUMN capa_evidence_excerpt,
    DROP COLUMN capa_penalty_points_applied,
    DROP COLUMN capa_penalty_amount_inr,
    DROP COLUMN capa_penalty_type,
    DROP COLUMN capa_iap_action_applied,
    DROP COLUMN capa_sla_breaches,
    DROP COLUMN capa_monetary_impact,
    DROP COLUMN capa_customers_affected,
    DROP COLUMN capa_due_date,
    DROP COLUMN capa_owner_email,
    DROP COLUMN capa_supporting_evidence_links,
    DROP COLUMN capa_root_cause_depth,
    DROP COLUMN capa_root_cause_draft,
    DROP COLUMN capa_is_systemic,
    DROP COLUMN capa_department;

DELETE FROM migrations.applied WHERE name = '145_voc_capa_bridge';

COMMIT;
