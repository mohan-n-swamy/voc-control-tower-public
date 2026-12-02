-- 124_hub_org_vpp_grant.sql
-- 2026-05-19 — voc_hub_org needs SELECT on specialist.vpp_painful_per_1000_90d
-- so /v1/hubs/ranked can aggregate orders_completed_90d at hub level.
--
-- Per Mohan's formula clarification (2026-05-19): the per-1k denominator
-- for VPP / MPP / grooming is SUM(orders_completed_90d) over active FieldSpecialist
-- in the hub — NOT nps_sample. Previous shipped formula used nps_sample
-- as the denominator which inflated the rate (nps response rate < 100%).
--
-- Fix is purely a read: this table is owned by the VPP-sync worker, voc_hub_org
-- only reads it inside the aggregation SQL.

BEGIN;

GRANT SELECT ON specialist.vpp_painful_per_1000_90d TO voc_hub_org;
GRANT SELECT ON specialist.vpp_painful_per_1000_lifetime TO voc_hub_org;

INSERT INTO migrations.applied(name) VALUES ('124_hub_org_vpp_grant') ON CONFLICT DO NOTHING;

COMMIT;
