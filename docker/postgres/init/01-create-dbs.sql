-- Runs once on first start of the postgres volume (connected to POSTGRES_DB = octopoda).
-- Existing volumes get the extension from the Alembic migration "enable_pgvector".
CREATE EXTENSION IF NOT EXISTS vector;

-- Temporal gets its own databases.
CREATE DATABASE temporal;
CREATE DATABASE temporal_visibility;
