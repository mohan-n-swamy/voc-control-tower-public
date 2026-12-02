-- 001_extensions_and_ledger.sql
-- Install required Postgres extensions and create the migrations ledger.
-- Run as superuser (or user with CREATE EXTENSION privilege) once per database.

-- pg_trgm: fuzzy-text search, used by name_resolver on specialist.master.name_canonical
CREATE EXTENSION IF NOT EXISTS pg_trgm;

-- pgvector: dense-vector similarity for transcript embeddings (Phase 4+ active use;
-- installed now so schema is stable from day 1)
CREATE EXTENSION IF NOT EXISTS vector;

-- migrations ledger — forward-only tracking
CREATE SCHEMA IF NOT EXISTS migrations;

CREATE TABLE IF NOT EXISTS migrations.applied (
    name        TEXT PRIMARY KEY,
    applied_at  TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

INSERT INTO migrations.applied(name) VALUES ('001_extensions_and_ledger') ON CONFLICT DO NOTHING;
