-- 223_g9_trainer_role_seed.sql — G-9: trainer-tier role rows for registry trainers.
-- Mohan 2026-08-31: the 22-trainer roster (mig 221 + ops/seed-trainer-registry.sh)
-- must be able to WRITE training-log sessions. POST /v1/log/sessions is gated
-- require_tier("trainer") (G-9 rank 5, admitted by mig 209's CHECK), and no
-- trainer-tier rbac.user_role row existed — every write 403'd on tier before
-- the trainer-registry check was even reached.
--
-- Data migration, derived from TrainingAcademy.trainer_registry (single source: the
-- registry IS the roster). Idempotent: NOT EXISTS guard. Scope national per
-- the G-10 grant convention for internal staff (mig 219) — trainers train
-- across hubs and cities.

INSERT INTO rbac.user_role (email, tier, scope, granted_by, notes)
SELECT tr.email,
       'trainer',
       '{"type": "national"}'::jsonb,
       '223_g9_trainer_role_seed',
       'G-9 trainer tier from trainer_registry roster (Mohan 2026-08-31)'
  FROM TrainingAcademy.trainer_registry tr
 WHERE tr.email IS NOT NULL
   AND NOT EXISTS (
         SELECT 1 FROM rbac.user_role ur
          WHERE lower(ur.email) = lower(tr.email)
            AND ur.tier = 'trainer' AND ur.active);

INSERT INTO migrations.applied(name) VALUES ('223_g9_trainer_role_seed')
  ON CONFLICT DO NOTHING;
