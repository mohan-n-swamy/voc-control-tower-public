-- 062_audit_init.sql
-- 2026-05-14  M18 — audit (canon position #18)
--
-- Purpose
-- -------
-- Formalize single-writer canon (invariant 1) on audit.pii_access.
-- Today: 3 service roles (voc_orchestrator, voc_specialist_360, voc_customer_360)
-- INSERT directly into audit.pii_access via inline SQL across 5 code paths.
-- After this migration: only voc_audit may write. Callers invoke the
-- SECURITY DEFINER helper audit.log_reveal(...) which writes the row as
-- voc_audit regardless of the calling role.
--
-- Changes
-- -------
-- 1. CREATE ROLE voc_audit (single-writer).
-- 2. Reassign ownership of audit schema + audit.pii_access to voc_audit.
-- 3. CREATE FUNCTION audit.log_reveal(...) SECURITY DEFINER, owner voc_audit.
-- 4. REVOKE INSERT/UPDATE/DELETE on audit.pii_access from non-voc_audit roles.
-- 5. GRANT EXECUTE on audit.log_reveal(...) to today's 3 audit-emitters.
-- 6. CREATE OR REPLACE the 2 customer_360 reveal fns (mig 057) so they
--    call audit.log_reveal(...) instead of inline INSERT — single-writer.
--
-- No table data is touched. ~800 pre-existing rows in audit.pii_access
-- are preserved verbatim (PRESERVE canon §6).
--
-- Spec: docs/plans/audit-spec.md
-- Stress-test: .stress-test-temp/2026-05-14-audit/{iter-1,iter-2,final}.md
-- ----------------------------------------------------------------------------

BEGIN;

-- ===========================================================================
-- 1. Role
-- ===========================================================================

DO $$
BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'voc_audit') THEN
    CREATE ROLE voc_audit WITH LOGIN PASSWORD '${VOC_PG_AUDIT_PASSWORD}';
  END IF;
END
$$;

-- ===========================================================================
-- 2. Schema + table ownership reassigned to voc_audit
-- ===========================================================================
-- Targeted ALTER OWNER (NOT REASSIGN OWNED — that's a sledgehammer that would
-- reassign every voc_ct_admin-owned object in the DB).

ALTER SCHEMA audit OWNER TO voc_audit;
ALTER TABLE  audit.pii_access OWNER TO voc_audit;

-- Indexes follow the table; no separate ALTER needed.
-- The migrations.applied INSERT at the bottom still runs as voc_ct_admin
-- (the role executing this script), so we don't reassign migrations.*.

-- ===========================================================================
-- 3. Helper function — single audit-write code path
-- ===========================================================================
-- SECURITY DEFINER + owner voc_audit means: when ANY role (with EXECUTE GRANT)
-- calls this function, the INSERT inside runs as voc_audit. This bypasses
-- the REVOKE INSERT performed below — by design.
--
-- search_path locked to (audit, pg_temp) to prevent search-path injection
-- (classic SECURITY DEFINER attack: caller sets search_path to a shadow
-- schema and the function resolves audit.pii_access to a malicious view).

CREATE OR REPLACE FUNCTION audit.log_reveal(
    p_field              TEXT,
    p_accessor           TEXT,
    p_accessor_role      TEXT,
    p_specialist_id          BIGINT DEFAULT NULL,
    p_customer_id        BIGINT DEFAULT NULL,
    p_request_id         BIGINT DEFAULT NULL,
    p_request_id_context TEXT   DEFAULT NULL,
    p_batch_request_id   TEXT   DEFAULT NULL,
    p_reason             TEXT   DEFAULT NULL
) RETURNS BIGINT
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = audit, pg_temp
AS $$
DECLARE
    v_audit_id BIGINT;
BEGIN
    -- Validate required text inputs (defense in depth — callers should pass non-empty)
    IF p_field IS NULL OR length(trim(p_field)) = 0 THEN
        RAISE EXCEPTION 'audit.log_reveal: p_field is required';
    END IF;
    IF p_accessor IS NULL OR length(trim(p_accessor)) = 0 THEN
        RAISE EXCEPTION 'audit.log_reveal: p_accessor is required';
    END IF;
    IF p_accessor_role IS NULL OR length(trim(p_accessor_role)) = 0 THEN
        RAISE EXCEPTION 'audit.log_reveal: p_accessor_role is required';
    END IF;

    -- 60s batch-dedup window (preserves M10 reveal-fn semantics)
    IF p_batch_request_id IS NOT NULL THEN
        UPDATE audit.pii_access
           SET accessed_at = NOW()
         WHERE batch_request_id = p_batch_request_id
           AND accessor          = p_accessor
           AND accessed_at      >= NOW() - INTERVAL '60 seconds'
         RETURNING audit_id INTO v_audit_id;
        IF v_audit_id IS NOT NULL THEN
            RETURN v_audit_id;
        END IF;
    END IF;

    -- COALESCE specialist_id to 0 sentinel (back-compat with pre-mig-057 NOT NULL).
    -- Post-mig-057 the column is nullable; new callers may pass NULL directly.
    INSERT INTO audit.pii_access
        (specialist_id, field, accessor, accessor_role,
         request_id_context, accessed_at,
         customer_id, request_id, batch_request_id, reason)
    VALUES
        (COALESCE(p_specialist_id, 0), p_field, p_accessor, p_accessor_role,
         p_request_id_context, NOW(),
         p_customer_id, p_request_id, p_batch_request_id, p_reason)
    RETURNING audit_id INTO v_audit_id;

    RETURN v_audit_id;
END;
$$;

ALTER FUNCTION audit.log_reveal(TEXT, TEXT, TEXT, BIGINT, BIGINT, BIGINT, TEXT, TEXT, TEXT)
    OWNER TO voc_audit;

-- ===========================================================================
-- 4. GRANTs — single-writer enforcement
-- ===========================================================================

-- Revoke direct write from PUBLIC + every role that used to inline-INSERT.
-- (Mig 057 granted INSERT,UPDATE to voc_customer_360 — revoked here.
--  voc_orchestrator + voc_specialist_360 had it implicitly via mig 029's
--  default-public grants — revoked here.)
REVOKE INSERT, UPDATE, DELETE, TRUNCATE ON audit.pii_access FROM PUBLIC;
REVOKE INSERT, UPDATE, DELETE, TRUNCATE ON audit.pii_access FROM voc_orchestrator;
REVOKE INSERT, UPDATE, DELETE, TRUNCATE ON audit.pii_access FROM voc_customer_360;
REVOKE INSERT, UPDATE, DELETE, TRUNCATE ON audit.pii_access FROM voc_specialist_360;

-- USAGE on schema for every role that needs to either read audit rows or
-- call the helper. Idempotent — IF NOT EXISTS not needed on GRANTs.
GRANT USAGE ON SCHEMA audit TO voc_audit;
GRANT USAGE ON SCHEMA audit TO
    voc_orchestrator, voc_customer_360, voc_specialist_360,
    voc_case_summary, voc_specialist_sync, voc_email_dispatch,
    voc_freshdesk_webhook, voc_cdr_import, voc_stt_worker,
    voc_llm_extract, voc_pattern_detect, voc_sheet_sync,
    voc_coc_catalog, voc_hub_org, voc_request_journey,
    voc_penalty, voc_roster, voc_nps;

-- Read-side: every voc_* role can SELECT audit.pii_access (audit is
-- broadly readable by design — trust verification path).
GRANT SELECT ON audit.pii_access TO
    voc_orchestrator, voc_customer_360, voc_specialist_360,
    voc_case_summary, voc_specialist_sync, voc_email_dispatch,
    voc_freshdesk_webhook, voc_cdr_import, voc_stt_worker,
    voc_llm_extract, voc_pattern_detect, voc_sheet_sync,
    voc_coc_catalog, voc_hub_org, voc_request_journey,
    voc_penalty, voc_roster, voc_nps;

-- voc_audit also gets full sequence access (it owns the table) — usually
-- automatic via ownership; explicit GRANT defensively for clarity.
GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA audit TO voc_audit;
GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA audit TO
    voc_orchestrator, voc_customer_360, voc_specialist_360;

-- EXECUTE on helper — today's 3 audit-emitting roles only.
-- New roles wanting to emit audit must (a) add a migration, (b) get
-- EXECUTE granted explicitly. Drives canon-respecting expansion.
GRANT EXECUTE ON FUNCTION audit.log_reveal(TEXT, TEXT, TEXT, BIGINT, BIGINT, BIGINT, TEXT, TEXT, TEXT) TO
    voc_customer_360, voc_orchestrator, voc_specialist_360;

-- ===========================================================================
-- 5. Rewire customer_360 reveal fns to use the helper
-- ===========================================================================
-- Mig 057 created these with inline INSERT INTO audit.pii_access. After
-- this migration, voc_customer_360 no longer has INSERT GRANT on that
-- table, so inline INSERT would fail. Rewrite the fns (CREATE OR REPLACE
-- preserves owner + EXECUTE grants) to call audit.log_reveal(...).
--
-- The fn body is otherwise behaviour-equivalent to mig 057:
--   * Same input signature
--   * Same return shape
--   * Same 60s batch-dedup window (now centralized inside log_reveal)
--   * Same RETURN QUERY at the end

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
    -- Write audit row FIRST via the single-writer helper.
    PERFORM audit.log_reveal(
        p_field              => 'customer_pii',
        p_accessor           => p_user_email,
        p_accessor_role      => 'customer_360_reveal',
        p_specialist_id          => NULL,
        p_customer_id        => p_customer_id,
        p_request_id         => NULL,
        p_request_id_context => NULL,
        p_batch_request_id   => p_batch_request_id,
        p_reason             => p_reason
    );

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
    PERFORM audit.log_reveal(
        p_field              => 'order_patient_pii',
        p_accessor           => p_user_email,
        p_accessor_role      => 'customer_360_reveal',
        p_specialist_id          => NULL,
        p_customer_id        => NULL,
        p_request_id         => p_request_id,
        p_request_id_context => NULL,
        p_batch_request_id   => p_batch_request_id,
        p_reason             => p_reason
    );

    RETURN QUERY
        SELECT op.request_id, op.customer_id, op.patient_name,
               op.patient_age, op.patient_age_months, op.patient_age_days,
               op.patient_gender, op.age_bucket,
               op.patient_mobile_e164, op.address_line, op.pincode, op.tests_ordered
          FROM customer_360.order_patient op
         WHERE op.request_id = p_request_id;
END;
$$;

-- CREATE OR REPLACE preserves owner; defensive re-ALTER for clarity.
ALTER FUNCTION customer_360.reveal_customer_pii(BIGINT, TEXT, TEXT, TEXT)
    OWNER TO voc_customer_360;
ALTER FUNCTION customer_360.reveal_order_patient_pii(BIGINT, TEXT, TEXT, TEXT)
    OWNER TO voc_customer_360;

-- ===========================================================================
-- 6. Ledger
-- ===========================================================================

INSERT INTO migrations.applied(name) VALUES ('062_audit_init') ON CONFLICT DO NOTHING;

COMMIT;
