#!/usr/bin/env bash
# Creates the read-only role the AI agent connects with.
# Runs once, after init.sql, when the Postgres data directory is first created.
set -e

: "${ANALYST_DB_USER:?ANALYST_DB_USER must be set}"
: "${ANALYST_DB_PASSWORD:?ANALYST_DB_PASSWORD must be set}"

psql -v ON_ERROR_STOP=1 \
  --username "$POSTGRES_USER" \
  --dbname "$POSTGRES_DB" \
  -v ro_user="$ANALYST_DB_USER" \
  -v ro_credential="$ANALYST_DB_PASSWORD" \
  -v db_name="$POSTGRES_DB" <<'EOSQL'
-- Login role with no special powers. The statement is built with format():
-- %I / %L quote the role name and credential safely, and the value is only
-- known at run time (it comes from the ANALYST_DB_PASSWORD environment variable).
SELECT format(
  'CREATE ROLE %I LOGIN PASSWORD %L NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS',
  :'ro_user',
  :'ro_credential'
) \gexec

-- Every session of this role starts read-only and cannot run forever.
ALTER ROLE :"ro_user" SET default_transaction_read_only = on;
ALTER ROLE :"ro_user" SET statement_timeout = '15s';
ALTER ROLE :"ro_user" SET idle_in_transaction_session_timeout = '30s';

-- No implicit rights through PUBLIC (CONNECT, TEMP, CREATE on schema).
REVOKE ALL ON DATABASE :"db_name" FROM PUBLIC;
REVOKE CREATE ON SCHEMA public FROM PUBLIC;

-- Only what the agent needs: connect and read.
GRANT CONNECT ON DATABASE :"db_name" TO :"ro_user";
GRANT USAGE ON SCHEMA public TO :"ro_user";
GRANT SELECT ON ALL TABLES IN SCHEMA public TO :"ro_user";
GRANT SELECT ON ALL SEQUENCES IN SCHEMA public TO :"ro_user";

-- Tables the admin creates later are readable too.
ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT SELECT ON TABLES TO :"ro_user";
ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT SELECT ON SEQUENCES TO :"ro_user";
EOSQL
