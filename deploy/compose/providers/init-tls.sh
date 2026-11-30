#!/usr/bin/env bash
# Runs once in the empty database of the live provider tests: the role and
# database of test_sql_tls.py. The password comes from the environment of
# the container (run.sh makes it per run); pg_hba.conf admits it over TLS only.
set -euo pipefail
psql -v ON_ERROR_STOP=1 -v pw="$FLOW_SQL_TLS_PASSWORD" \
    --username "$POSTGRES_USER" --dbname "$POSTGRES_DB" <<'SQL'
CREATE ROLE flow_tls LOGIN PASSWORD :'pw';
CREATE DATABASE flow_tls OWNER flow_tls;
SQL
