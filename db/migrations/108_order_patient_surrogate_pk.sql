-- 108_order_patient_surrogate_pk.sql
--
-- Schema fix: customer_360.order_patient PK=request_id collapses multi-patient
-- bookings to ONE row per request_id. Per Mohan's spec (2026-05-17): "1 ORDERS
-- row = 1 draw; 1 request can have N orders" — each SF.STAGING.PROD_ORDER_DB.ORDERS
-- row IS one patient drawn on that visit. SF stores 1 row per (request_id,
-- patient-on-that-request) and the per-row natural key is SF.ORDERS.ID.
--
-- Pre-fix evidence (E1003 singleton, 2026 start):
--   SF: 821 distinct request_ids · 918 ORDERS rows (97 extra from
--       multi-patient bookings: 77 request_ids have 2-3 patient rows each)
--   PG: 821 distinct request_ids · 821 op rows (PK silently kept 1 patient)
--   Mohan's PatientA example for request_id 1000101: SF ORDERS IDs
--       9000001, 9000002, 9000003, 9000004 (PatientA ×2 + PatientB + PatientC)
--   Composite UNIQUE on (request_id, patient_name) or (request_id, mobile)
--   would COLLAPSE PatientA×2 — only SF.ORDERS.ID is per-row unique.
--
-- This migration:
--   - Adds `oms_order_id BIGINT` column (nullable initially — populated by
--     re-backfill against SF.ORDERS.ID).
--   - Adds surrogate `order_patient_id BIGSERIAL` as the operational PK so
--     the table is never PK-less during transition.
--   - Drops the old PK on request_id.
--   - Partial UNIQUE on oms_order_id (NOT NULL only) — once backfill makes
--     all rows non-null, mig 109 can ALTER SET NOT NULL + swap PK to oms_order_id.
--
-- Operational plan (after this mig applies):
--   1. Worker SQL is already updated to pull SF.ID AS OMS_ORDER_ID and UPSERT
--      on (oms_order_id) — see customer_360_sync.py / customer_360_full_backfill.py.
--   2. TRUNCATE customer_360.order_patient (manual command, not in this mig
--      so rollback before-truncate is possible).
--   3. Re-run full backfill --since 2022-09 --until 2026-06 — rebuilds with
--      oms_order_id populated for every row.
--   4. V-gate: reconcile.py for E1003 returns RECONCILED sf=918 pg=918.
--   5. Mig 109 (separate session): ALTER oms_order_id SET NOT NULL +
--      DROP CONSTRAINT order_patient_pkey + ADD PRIMARY KEY (oms_order_id) +
--      DROP COLUMN order_patient_id (surrogate retired).
--
-- 0 FK constraints reference order_patient — safe to swap PK.
-- customer_360.order_patient_safe view is unaffected (SELECT projection only,
-- no PK dependency).

-- ── Idempotent body (hardened 2026-06-29) ───────────────────────────────────
-- Original statements were non-transactional + non-idempotent: a re-run did an
-- unguarded `DROP CONSTRAINT order_patient_pkey` then aborted, leaving the table
-- PK-less. Every DDL below is now guarded + wrapped in one transaction so a re-run
-- (or a partial prior run) converges to the same state instead of corrupting it.
BEGIN;

-- Add surrogate PK column (idempotent).
ALTER TABLE customer_360.order_patient
  ADD COLUMN IF NOT EXISTS order_patient_id BIGSERIAL;

-- Swap the PK to the surrogate, only if it isn't already that. Drops whatever PK
-- currently exists (old request_id PK on first run; none if a prior run dropped it)
-- and (re)adds PRIMARY KEY (order_patient_id). Guard prevents the PK-less window.
DO $$
DECLARE
    pk_cols TEXT;
BEGIN
    SELECT string_agg(a.attname, ',' ORDER BY k.ord)
      INTO pk_cols
      FROM pg_constraint c
      JOIN LATERAL unnest(c.conkey) WITH ORDINALITY AS k(attnum, ord) ON TRUE
      JOIN pg_attribute a ON a.attrelid = c.conrelid AND a.attnum = k.attnum
     WHERE c.conrelid = 'customer_360.order_patient'::regclass
       AND c.contype = 'p';

    IF pk_cols IS DISTINCT FROM 'order_patient_id' THEN
        IF pk_cols IS NOT NULL THEN
            ALTER TABLE customer_360.order_patient DROP CONSTRAINT order_patient_pkey;
        END IF;
        ALTER TABLE customer_360.order_patient
          ADD CONSTRAINT order_patient_pkey PRIMARY KEY (order_patient_id);
    END IF;
END $$;

-- Natural-key column (idempotent).
ALTER TABLE customer_360.order_patient
  ADD COLUMN IF NOT EXISTS oms_order_id BIGINT;

-- Full UNIQUE on oms_order_id — add only if absent (ADD CONSTRAINT has no
-- IF NOT EXISTS, so guard via pg_constraint).
DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint
         WHERE conrelid = 'customer_360.order_patient'::regclass
           AND conname  = 'order_patient_oms_order_id_uniq'
    ) THEN
        ALTER TABLE customer_360.order_patient
          ADD CONSTRAINT order_patient_oms_order_id_uniq UNIQUE (oms_order_id);
    END IF;
END $$;

-- Grants (idempotent — re-GRANT is a no-op).
GRANT USAGE, SELECT ON SEQUENCE customer_360.order_patient_order_patient_id_seq
  TO voc_customer_360;
GRANT SELECT ON customer_360.order_patient
  TO voc_orchestrator, voc_freshdesk_recent, voc_specialist_360;

-- request_id read index (already idempotent).
CREATE INDEX IF NOT EXISTS idx_order_patient_request_id
  ON customer_360.order_patient (request_id);

COMMENT ON COLUMN customer_360.order_patient.order_patient_id IS
  'Transitional surrogate PK (mig 108, 2026-05-17). Retired by mig 109 once oms_order_id is fully populated and promoted to PK.';
COMMENT ON COLUMN customer_360.order_patient.oms_order_id IS
  'Natural per-ORDERS-row key from SF.STAGING.PROD_ORDER_DB.ORDERS.ID. One row per (request_id, patient-on-that-request) — multi-patient family bookings get N rows. Populated by re-backfill post-mig.';

-- Record in ledger (single-writer pattern).
INSERT INTO migrations.applied (name, applied_at)
VALUES ('108_order_patient_surrogate_pk', NOW())
ON CONFLICT (name) DO NOTHING;

COMMIT;
