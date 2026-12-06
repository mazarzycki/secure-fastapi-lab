#!/bin/sh
# Runs once, when PostgreSQL first initializes its data volume (docker-entrypoint-initdb.d).
# The API connects as `api`: not a superuser, no DDL, and a statement timeout. Migrations
# run as the owner (POSTGRES_USER) in the migrate container; default privileges give `api`
# access to every table and sequence the owner creates later.
set -eu
psql -v ON_ERROR_STOP=1 --username "$POSTGRES_USER" --dbname "$POSTGRES_DB" \
     -v api_password="$(cat /run/secrets/api_db_password)" \
     -v owner="$POSTGRES_USER" -v db="$POSTGRES_DB" <<'SQL'
CREATE ROLE api LOGIN PASSWORD :'api_password' NOSUPERUSER NOCREATEDB NOCREATEROLE;
ALTER ROLE api SET statement_timeout = '5s';
REVOKE CREATE ON SCHEMA public FROM PUBLIC;
GRANT CONNECT ON DATABASE :"db" TO api;
GRANT USAGE ON SCHEMA public TO api;
ALTER DEFAULT PRIVILEGES FOR ROLE :"owner" IN SCHEMA public
    GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO api;
ALTER DEFAULT PRIVILEGES FOR ROLE :"owner" IN SCHEMA public
    GRANT USAGE, SELECT ON SEQUENCES TO api;
SQL
