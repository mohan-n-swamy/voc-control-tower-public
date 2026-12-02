-- 197_people_profile_badges.sql
-- 2026-08-19  spec 214 — Phone Book achievements: catalog, grants, requests.
--
-- Additive only. people_api stays the single writer (voc_people). Authz for
-- accept/reject/add/remove is owner-or-break-glass's break-glass half
-- (PEOPLE_BREAKGLASS_EMAILS). RBAC tier grants NOTHING here.
--
-- Unique grant key is badge + employee email + period (MERIT repeats each
-- quarter). Email is stored lower-cased. Period '' is the "no period" slot.

BEGIN;

CREATE TABLE people_profile.badge_type (
  type_id                  bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  slug                     text NOT NULL UNIQUE,
  name                     text NOT NULL,
  family                   text NOT NULL CHECK (family IN (
                             'award', 'launch', 'certification', 'accomplishment')),
  graphic_url              text NOT NULL,
  graphic_storage_key      text,
  hover_template           text NOT NULL,
  created_from_request_id  bigint,
  created_at               timestamptz NOT NULL DEFAULT now(),
  created_by_email         text NOT NULL
);

COMMENT ON TABLE people_profile.badge_type IS
  'Achievement catalog. One row per mark (MERIT value, launch, cert, etc). '
  'graphic_url is what the profile <img> loads; graphic_storage_key is set '
  'only when the file lives in PEOPLE_BADGE_GRAPHIC_DIR.';

CREATE TABLE people_profile.badge_request (
  request_id               bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  requester_email          text NOT NULL,
  existing_type_id         bigint REFERENCES people_profile.badge_type(type_id),
  proposed_name            text,
  proposed_family          text CHECK (proposed_family IS NULL OR proposed_family IN (
                             'award', 'launch', 'certification', 'accomplishment')),
  proposed_hover_template  text,
  graphic_storage_key      text,
  recipients_csv           text NOT NULL,
  period                   text,
  why                      text,
  status                   text NOT NULL DEFAULT 'pending'
                             CHECK (status IN ('pending', 'accepted', 'rejected')),
  unresolved_emails        text[] NOT NULL DEFAULT '{}',
  created_at               timestamptz NOT NULL DEFAULT now(),
  resolved_at              timestamptz,
  resolved_by_email        text,
  CONSTRAINT badge_request_shape CHECK (
    existing_type_id IS NOT NULL
    OR (proposed_name IS NOT NULL AND proposed_family IS NOT NULL
        AND proposed_hover_template IS NOT NULL)
  )
);

COMMENT ON TABLE people_profile.badge_request IS
  'Nomination queue. Submit does not grant. Accept/reject is break-glass only.';

ALTER TABLE people_profile.badge_type
  ADD CONSTRAINT badge_type_from_request_fk
  FOREIGN KEY (created_from_request_id)
  REFERENCES people_profile.badge_request(request_id);

CREATE TABLE people_profile.badge_grant (
  grant_id           bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  type_id            bigint NOT NULL
                       REFERENCES people_profile.badge_type(type_id),
  employee_email     text NOT NULL,
  person_id          bigint NOT NULL
                       REFERENCES people.employee(person_id) ON DELETE CASCADE,
  period             text NOT NULL DEFAULT '',
  position           text,
  source             text NOT NULL CHECK (source IN (
                       'tiger_sheet', 'request', 'admin_add')),
  granted_at         timestamptz NOT NULL DEFAULT now(),
  granted_by_email   text NOT NULL
);

COMMENT ON TABLE people_profile.badge_grant IS
  'One live stamp: badge + employee email + period. Remove deletes this row only.';

CREATE UNIQUE INDEX badge_grant_key
  ON people_profile.badge_grant (type_id, employee_email, period);
CREATE INDEX idx_pp_badge_grant_person ON people_profile.badge_grant(person_id);
CREATE INDEX idx_pp_badge_grant_type ON people_profile.badge_grant(type_id);
CREATE INDEX idx_pp_badge_request_status ON people_profile.badge_request(status);

GRANT SELECT, INSERT, UPDATE, DELETE ON people_profile.badge_type TO voc_people;
GRANT SELECT, INSERT, UPDATE, DELETE ON people_profile.badge_grant TO voc_people;
GRANT SELECT, INSERT, UPDATE, DELETE ON people_profile.badge_request TO voc_people;
GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA people_profile TO voc_people;

-- Five official MERIT Champs. hover_template uses {period}; the API
-- substitutes. Graphic files ship in frontend/public/assets/phonebook-badges/.
INSERT INTO people_profile.badge_type
  (slug, name, family, graphic_url, hover_template, created_by_email)
VALUES
  ('tiger-transparent',
   'Speak Your Mind',
   'award',
   'assets/phonebook-badges/speak-your-mind.jpg',
   'Awarded Speak Your Mind Award for {period}',
   'operator@ops.example.org'),
  ('tiger-innovative',
   'Innovator',
   'award',
   'assets/phonebook-badges/innovator.jpg',
   'Awarded Innovator Award for {period}',
   'operator@ops.example.org'),
  ('tiger-genuine',
   'Collab Champ',
   'award',
   'assets/phonebook-badges/collab-champ.jpg',
   'Awarded Collab Champ Award for {period}',
   'operator@ops.example.org'),
  ('tiger-efficient',
   'Resourceful Ranger',
   'award',
   'assets/phonebook-badges/resourceful-ranger.jpg',
   'Awarded Resourceful Ranger Award for {period}',
   'operator@ops.example.org'),
  ('tiger-rigorous',
   'Bar Raiser',
   'award',
   'assets/phonebook-badges/bar-raiser.jpg',
   'Awarded Bar Raiser Award for {period}',
   'operator@ops.example.org');

INSERT INTO migrations.applied(name) VALUES ('197_people_profile_badges')
  ON CONFLICT DO NOTHING;

COMMIT;
