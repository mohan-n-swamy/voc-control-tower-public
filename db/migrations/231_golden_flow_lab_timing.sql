-- Nullable until the worker refreshes each period; no historical zero backfill.
BEGIN;
ALTER TABLE golden_flow.order_detail
    ADD COLUMN IF NOT EXISTS late_arrival_lab boolean,
    ADD COLUMN IF NOT EXISTS lab_delay boolean,
    ADD COLUMN IF NOT EXISTS delivery_delay boolean,
    ADD COLUMN IF NOT EXISTS saved_by_lab boolean,
    ADD COLUMN IF NOT EXISTS timing_unknown boolean,
    ADD COLUMN IF NOT EXISTS mixed_delay boolean;
INSERT INTO migrations.applied(name) VALUES ('231_golden_flow_lab_timing') ON CONFLICT DO NOTHING;
COMMIT;
