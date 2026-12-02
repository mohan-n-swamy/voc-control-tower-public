-- 107_specialist_person_link.sql
--
-- Person-identity collapse: same human → N specialist_ids over rejoin cycles.
-- DETERMINISTIC rule (per Mohan 2026-05-17, no fuzzy matching):
--   (mobile_number, LOWER(TRIM(name_canonical)), UPPER(TRIM(city_code)))
--   must MATCH exactly → assign the same person_id.
--
-- Rationale: 21.4% of specialist.master rows (671 / 3131) are rejoin duplicates
-- under the same human, leading to wrong per-specialist VPP, leaderboard,
-- cumulative penalty thresholds (20pt PIP / 30pt termination), and "is this
-- a repeat offender" lookups.
--
-- Scope probe (2026-05-17):
--   - 275 distinct (mobile, name, city) groups have COUNT(*) > 1
--   - 640 rows in those groups → collapse to 275 persons (365 fewer person-keys)
--   - All other rows (singleton triples) → person_id = specialist_id (self)
--
-- Cross-city moves stay SPLIT (per Mohan's rule). Same mobile + same name
-- but DEL vs NOA = TWO person_ids. If that needs revision, do it in a
-- follow-up mig, not here.
--
-- Up-migration is idempotent: TRUNCATE before backfill so re-runs work.

CREATE TABLE IF NOT EXISTS specialist.person_link (
  specialist_id    BIGINT       NOT NULL PRIMARY KEY REFERENCES specialist.master(specialist_id) ON DELETE CASCADE,
  person_id    BIGINT       NOT NULL,
  linked_via   TEXT         NOT NULL,
  linked_at    TIMESTAMPTZ  NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS person_link_person_id_idx
  ON specialist.person_link (person_id);

COMMENT ON TABLE  specialist.person_link IS
  'Deterministic person-identity layer: collapses N specialist_ids of the same human (rejoin cycles) under one person_id. Rule: (mobile_number, LOWER(name_canonical), UPPER(city_code)) exact match → same person_id. No fuzzy matching. Different city = different person_id (per Mohan 2026-05-17).';
COMMENT ON COLUMN specialist.person_link.person_id  IS
  'Canonical human-identity surrogate. For multi-row groups, == MIN(specialist_id) of the group. For singletons, == specialist_id.';
COMMENT ON COLUMN specialist.person_link.linked_via IS
  'Signature that produced the link. Currently always "mobile_name_city". Future: extend if new deterministic signatures are added.';

-- Idempotent backfill: clear then rebuild from current master snapshot.
TRUNCATE specialist.person_link;

WITH triples AS (
  SELECT
    specialist_id,
    mobile_number,
    LOWER(TRIM(name_canonical))                  AS name_norm,
    UPPER(TRIM(COALESCE(city_code, '')))         AS city_norm
  FROM specialist.master
  WHERE mobile_number IS NOT NULL
    AND mobile_number != ''
    AND name_canonical IS NOT NULL
),
groups AS (
  SELECT
    mobile_number, name_norm, city_norm,
    MIN(specialist_id) AS person_id
  FROM triples
  GROUP BY mobile_number, name_norm, city_norm
)
INSERT INTO specialist.person_link (specialist_id, person_id, linked_via, linked_at)
SELECT
  t.specialist_id,
  g.person_id,
  'mobile_name_city',
  NOW()
FROM triples t
JOIN groups  g
  ON  g.mobile_number = t.mobile_number
  AND g.name_norm     = t.name_norm
  AND g.city_norm     = t.city_norm;

-- Singletons: rows that didn't make it into `triples` (NULL/blank mobile or name)
-- still need a person_id row so downstream queries can JOIN universally.
-- For those, person_id := specialist_id (self).
INSERT INTO specialist.person_link (specialist_id, person_id, linked_via, linked_at)
SELECT m.specialist_id, m.specialist_id, 'singleton_self', NOW()
FROM   specialist.master m
LEFT JOIN specialist.person_link pl USING (specialist_id)
WHERE  pl.specialist_id IS NULL;

GRANT SELECT ON specialist.person_link TO PUBLIC;
