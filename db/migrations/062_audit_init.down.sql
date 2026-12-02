-- 062_audit_init.down.sql
-- 2026-05-14  Rollback for 062_audit_init.sql
--
-- Reverses
-- --------
-- 1. customer_360 reveal fns restored to mig 057's inline-INSERT body.
-- 2. EXECUTE on audit.log_reveal revoked.
-- 3. audit.log_reveal dropped.
-- 4. audit.pii_access ownership returned to voc_ct_admin.
-- 5. audit schema ownership returned to voc_ct_admin.
-- 6. INSERT/UPDATE GRANTs restored to the 3 caller roles.
--
-- Role voc_audit is KEPT (drop is destructive across envs; easy to drop
-- manually if running in a scratch DB).
-- ----------------------------------------------------------------------------

BEGIN;

-- ===========================================================================
-- 1. Restore customer_360 reveal fns to inline-INSERT (mig 057 body)
-- ===========================================================================

CREATE OR REPLACE FUNCTION customer_360.reveal_customer_pii(
    p_customer_id       BIGINT,
    p_user_email        TEXT,
    p_reason            TEXT,
    p_batch_request_id  TEXT DEFAULT NULL
) RETURNS TABLE (
    customer_id          BIGINT,
    customer_name        TEXT,
    customer_mobile_e164 TEXT,
    mobile_last4         TEXT,
    total_orders_seen    INT
) LANGUAGE plpgsql SECURITY DEFINER AS $$
BEGIN
    IF p_batch_request_id IS NOT NULL THEN
        UPDATE audit.pii_access
           SET accessed_at = NOW()
         WHERE batch_request_id = p_batch_request_id
           AND accessor         = p_user_email
           AND accessed_at      >= NOW() - INTERVAL '60 seconds';
        IF NOT FOUND THEN
            INSERT INTO audit.pii_access
                (customer_id, field, accessor, accessor_role, request_id_context, accessed_at,
                 batch_request_id, reason)
            VALUES
                (p_customer_id, 'customer_pii', p_user_email, 'customer_360_reveal', NULL, NOW(),
                 p_batch_request_id, p_reason);
        END IF;
    ELSE
        INSERT INTO audit.pii_access
            (customer_id, field, accessor, accessor_role, accessed_at, reason)
        VALUES
            (p_customer_id, 'customer_pii', p_user_email, 'customer_360_reveal', NOW(), p_reason);
    END IF;

    RETURN QUERY
        SELECT c.customer_id, c.customer_name, c.customer_mobile_e164,
               c.mobile_last4, c.total_orders_seen
          FROM customer_360.customer c
         WHERE c.customer_id = p_customer_id;
END;
$$;

CREATE OR REPLACE FUNCTION customer_360.reveal_order_patient_pii(
    p_request_id        BIGINT,
    p_user_email        TEXT,
    p_reason            TEXT,
    p_batch_request_id  TEXT DEFAULT NULL
) RETURNS TABLE (
    request_id           BIGINT,
    customer_id          BIGINT,
    patient_name         TEXT,
    patient_age          INT,
    patient_age_months   INT,
    patient_age_days     INT,
    patient_gender       TEXT,
    age_bucket           TEXT,
    patient_mobile_e164  TEXT,
    address_line         TEXT,
    pincode              TEXT,
    tests_ordered        JSONB
) LANGUAGE plpgsql SECURITY DEFINER AS $$
BEGIN
    IF p_batch_request_id IS NOT NULL THEN
        UPDATE audit.pii_access
           SET accessed_at = NOW()
         WHERE batch_request_id = p_batch_request_id
           AND accessor         = p_user_email
           AND accessed_at      >= NOW() - INTERVAL '60 seconds';
        IF NOT FOUND THEN
            INSERT INTO audit.pii_access
                (request_id, field, accessor, accessor_role, accessed_at,
                 batch_request_id, reason)
            VALUES
                (p_request_id, 'order_patient_pii', p_user_email, 'customer_360_reveal', NOW(),
                 p_batch_request_id, p_reason);
        END IF;
    ELSE
        INSERT INTO audit.pii_access
            (request_id, field, accessor, accessor_role, accessed_at, reason)
        VALUES
            (p_request_id, 'order_patient_pii', p_user_email, 'customer_360_reveal', NOW(), p_reason);
    END IF;

    RETURN QUERY
        SELECT op.request_id, op.customer_id, op.patient_name,
               op.patient_age, op.patient_age_months, op.patient_age_days,
               op.patient_gender, op.age_bucket,
               op.patient_mobile_e164, op.address_line, op.pincode, op.tests_ordered
          FROM customer_360.order_patient op
         WHERE op.request_id = p_request_id;
END;
$$;

ALTER FUNCTION customer_360.reveal_customer_pii(BIGINT, TEXT, TEXT, TEXT)
    OWNER TO voc_customer_360;
ALTER FUNCTION customer_360.reveal_order_patient_pii(BIGINT, TEXT, TEXT, TEXT)
    OWNER TO voc_customer_360;

-- ===========================================================================
-- 2. Revoke EXECUTE + drop helper
-- ===========================================================================

REVOKE EXECUTE ON FUNCTION audit.log_reveal(TEXT, TEXT, TEXT, BIGINT, BIGINT, BIGINT, TEXT, TEXT, TEXT)
    FROM voc_customer_360, voc_orchestrator, voc_specialist_360;

DROP FUNCTION IF EXISTS audit.log_reveal(TEXT, TEXT, TEXT, BIGINT, BIGINT, BIGINT, TEXT, TEXT, TEXT);

-- ===========================================================================
-- 3. Restore ownership of audit.pii_access + schema to voc_ct_admin
-- ===========================================================================

ALTER TABLE  audit.pii_access OWNER TO voc_ct_admin;
ALTER SCHEMA audit            OWNER TO voc_ct_admin;

-- ===========================================================================
-- 4. Restore INSERT/UPDATE GRANTs to previous writers
-- ===========================================================================

GRANT INSERT, UPDATE, SELECT ON audit.pii_access TO voc_customer_360;
GRANT INSERT, UPDATE, SELECT ON audit.pii_access TO voc_orchestrator;
GRANT INSERT, UPDATE, SELECT ON audit.pii_access TO voc_specialist_360;

-- Role voc_audit kept; uncomment to drop in scratch DB:
-- DROP ROLE IF EXISTS voc_audit;

DELETE FROM migrations.applied WHERE name = '062_audit_init';

COMMIT;
