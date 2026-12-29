-- Temporal persistence for the M3 export workflow.
-- Runs only when PostgreSQL initialises a fresh data volume; with an existing
-- volume create these once with createdb (see deploy/docker-compose.export.yml).
CREATE DATABASE temporal;
CREATE DATABASE temporal_visibility;
