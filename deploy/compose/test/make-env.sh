#!/usr/bin/env bash
# Write deploy/compose/test/.env with a random password (once) and print the DSN.
set -euo pipefail
here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
env_file="$here/.env"
# A port set by the caller (CI: one per run) wins over the one in the file;
# docker compose reads the variable from the environment the same way.
port="${FLOW_TEST_DB_PORT:-}"
if [[ ! -f "$env_file" ]]; then
  {
    echo "FLOW_TEST_DB_PORT=55433"
    echo "FLOW_TEST_DB_PASSWORD=$(openssl rand -hex 16)"
  } > "$env_file"
  chmod 600 "$env_file"
fi
# shellcheck disable=SC1090,SC1091
source "$env_file"
port="${port:-$FLOW_TEST_DB_PORT}"
echo "postgresql://flow_test:${FLOW_TEST_DB_PASSWORD}@127.0.0.1:${port}/flow_test"
