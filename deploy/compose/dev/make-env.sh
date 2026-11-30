#!/usr/bin/env bash
# Write deploy/compose/dev/.env with random secrets (once) and render the realm.
set -euo pipefail
here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
env_file="$here/.env"
rand() { openssl rand -hex 16; }
if [[ ! -f "$env_file" ]]; then
  {
    echo "FLOW_DEV_DB_PORT=55432"
    echo "FLOW_DEV_DB_PASSWORD=$(rand)"
    echo "FLOW_DEV_KC_PORT=58080"
    echo "FLOW_DEV_KC_ADMIN_PASSWORD=$(rand)"
    echo "FLOW_DEV_USER_PASSWORD=$(rand)"
    echo "FLOW_DEV_CLIENT_SECRET=$(rand)"
  } > "$env_file"
  chmod 600 "$env_file"
  echo "wrote $env_file"
fi
# Added later: password of the restricted ingress database role (OP-07).
if ! grep -q '^FLOW_DEV_INGRESS_DB_PASSWORD=' "$env_file"; then
  echo "FLOW_DEV_INGRESS_DB_PASSWORD=$(rand)" >> "$env_file"
fi
# Added later: password of the database role of flow-api (ADR 0044).
if ! grep -q '^FLOW_DEV_API_DB_PASSWORD=' "$env_file"; then
  echo "FLOW_DEV_API_DB_PASSWORD=$(rand)" >> "$env_file"
fi
# Added later: password of the demonstration database of profile flow-sql.
if ! grep -q '^FLOW_DEV_SQL_DEMO_PASSWORD=' "$env_file"; then
  echo "FLOW_DEV_SQL_DEMO_PASSWORD=$(rand)" >> "$env_file"
fi
# Added later: password of the demonstration mailbox of profile flow-mail.
if ! grep -q '^FLOW_DEV_IMAP_DEMO_PASSWORD=' "$env_file"; then
  echo "FLOW_DEV_IMAP_DEMO_PASSWORD=$(rand)" >> "$env_file"
fi
python3 "$here/keycloak/render_realm.py"
