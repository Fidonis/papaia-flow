#!/usr/bin/env bash
# Second database and role for Keycloak in the same throw-away server.
set -euo pipefail
psql -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d "$POSTGRES_DB" <<SQL
CREATE ROLE keycloak LOGIN PASSWORD '${POSTGRES_PASSWORD}';
CREATE DATABASE keycloak OWNER keycloak;
SQL
