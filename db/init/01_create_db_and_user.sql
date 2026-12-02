-- 01_create_db_and_user.sql
-- Phase 0 bootstrap. Run as Postgres superuser (e.g. postgres) ONCE before
-- any migrations are applied. Do NOT run this inside the application container.
--
-- Usage:
--   psql -U postgres -f db/init/01_create_db_and_user.sql
--
-- After this file runs:
--   psql -U voc_ct_admin -d voc_control_tower -f db/migrations/001_extensions_and_ledger.sql
--   ... (subsequent migrations in order)

-- Create the application database
CREATE DATABASE voc_control_tower
    ENCODING 'UTF8'
    LC_COLLATE 'en_US.UTF-8'
    LC_CTYPE 'en_US.UTF-8'
    TEMPLATE template0;

-- Create the admin user that owns the schema objects and runs migrations.
-- Password is set via environment variable substitution in the deploy script;
-- replace the placeholder before running.
CREATE USER voc_ct_admin
    WITH LOGIN
    PASSWORD '${VOC_PG_ADMIN_PASSWORD}'
    CREATEDB;     -- needed to CREATE EXTENSION in the new DB (Postgres 14+ requires SUPERUSER for some extensions;
                  -- on Postgres 16 with trusted extensions pg_trgm + vector this is sufficient)

-- Grant ownership of the new database to the admin user
ALTER DATABASE voc_control_tower OWNER TO voc_ct_admin;

-- Connect to the new database and grant superuser for extension install
-- (run the following block manually as superuser if CREATEDB is not enough
-- for pg_trgm + vector on your Postgres install):
--
--   \c voc_control_tower
--   CREATE EXTENSION IF NOT EXISTS pg_trgm;
--   CREATE EXTENSION IF NOT EXISTS vector;
--
-- If your Postgres restricts extension creation to superuser, run:
--   GRANT pg_extension_owner TO voc_ct_admin;  -- Postgres 15+
-- or create the extensions as superuser then transfer ownership.

COMMENT ON DATABASE voc_control_tower IS
    'VoC Control Tower — NorthstarOps FieldSpecialist 360 + NPS callback platform. Schema managed via db/migrations/.';
