#!/usr/bin/env bash
# Live tests of the shipped providers mail (IMAP), mqtt and sql against real
# servers (FLO-48): start the throw-away servers of docker-compose.yml, set
# every variable the four suites read, run them and fail on a single skip.
#
# Per run, in a temporary directory: a CA, certificates for broker.test and
# db.test, the broker's password file and every password. Ports bind to
# 127.0.0.1 only. The compose project, its network and the directory are
# removed when the script ends, also after a failure.
#
# Optional, for a shared host:
#   FLOW_PROVIDER_PROJECT    compose project name (default: flow-providers-<random>)
#   FLOW_PROVIDER_PORT_BASE  first of four fixed host ports (default: ports chosen by Docker)
#   FLOW_PROVIDER_SUBNET     subnet of the project network (default: chosen by Docker)
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../../.." && pwd)"
HERE="$ROOT/deploy/compose/providers"
PROJECT="${FLOW_PROVIDER_PROJECT:-flow-providers-$(openssl rand -hex 4)}"
WORK="$(mktemp -d "${TMPDIR:-/tmp}/flow-providers.XXXXXX")"
SUITES=(
    packages/flow-providers/tests/test_mail_inbox.py
    packages/flow-providers/tests/test_mqtt.py
    packages/flow-providers/tests/test_sql.py
    packages/flow-providers/tests/test_sql_tls.py
)

cd "$ROOT"
if [[ ! "$PROJECT" =~ ^[a-z0-9][a-z0-9_-]{0,62}$ ]]; then
    echo "FLOW_PROVIDER_PROJECT: lower-case letters, digits, '-' and '_' only" >&2
    exit 2
fi
if [[ -n "${FLOW_PROVIDER_PORT_BASE:-}" ]] &&
    { [[ ! "$FLOW_PROVIDER_PORT_BASE" =~ ^[0-9]{4,5}$ ]] ||
        ((FLOW_PROVIDER_PORT_BASE < 1024 || FLOW_PROVIDER_PORT_BASE > 65532)); }; then
    echo "FLOW_PROVIDER_PORT_BASE: a port from 1024 to 65532" >&2
    exit 2
fi
if [[ -n "${FLOW_PROVIDER_SUBNET:-}" ]] &&
    [[ ! "$FLOW_PROVIDER_SUBNET" =~ ^([0-9]{1,3}\.){3}[0-9]{1,3}/[0-9]{1,2}$ ]]; then
    echo "FLOW_PROVIDER_SUBNET: an IPv4 subnet such as 10.0.0.0/24" >&2
    exit 2
fi

compose() {
    docker compose -p "$PROJECT" -f "$HERE/docker-compose.yml" -f "$WORK/override.yml" "$@"
}
# Called by the trap below; the final `exit` makes shellcheck miss that.
# shellcheck disable=SC2329
cleanup() {
    local status=$?
    if [[ -f "$WORK/override.yml" ]]; then
        if ((status != 0)); then
            # State only: the logs of the servers may carry the passwords of the run.
            compose ps -a >&2 || echo "no state" >&2
        fi
        compose down -v --remove-orphans >/dev/null 2>&1 || echo "compose down failed: $PROJECT" >&2
    fi
    rm -rf "$WORK"
}
trap cleanup EXIT

echo "== certificates and passwords (per run)"
mkdir -p "$WORK/ca" "$WORK/mqtt" "$WORK/db"
openssl req -x509 -newkey ec -pkeyopt ec_paramgen_curve:P-256 -nodes -days 1 \
    -subj "/CN=flow-provider-live-ca" \
    -addext "basicConstraints=critical,CA:TRUE" \
    -addext "keyUsage=critical,keyCertSign,cRLSign" \
    -keyout "$WORK/ca/ca.key" -out "$WORK/ca/ca.crt" 2>/dev/null
server_cert() { # name, directory, file stem
    openssl req -newkey ec -pkeyopt ec_paramgen_curve:P-256 -nodes -subj "/CN=$1" \
        -keyout "$2/$3.key" -out "$WORK/ca/$3.csr" 2>/dev/null
    printf '%s\n' "subjectAltName=DNS:$1" "basicConstraints=critical,CA:FALSE" \
        "keyUsage=critical,digitalSignature" "extendedKeyUsage=serverAuth" \
        "subjectKeyIdentifier=hash" "authorityKeyIdentifier=keyid" >"$WORK/ca/$3.ext"
    openssl x509 -req -in "$WORK/ca/$3.csr" -CA "$WORK/ca/ca.crt" -CAkey "$WORK/ca/ca.key" \
        -CAcreateserial -days 1 -extfile "$WORK/ca/$3.ext" -out "$2/$3.crt" 2>/dev/null
}
server_cert broker.test "$WORK/mqtt" broker
server_cert db.test "$WORK/db" db
cp "$WORK/ca/ca.crt" "$WORK/mqtt/ca.crt"

FLOW_IMAP_TEST_PASSWORD="$(openssl rand -hex 16)"
FLOW_MQTT_TEST_PASSWORD="$(openssl rand -hex 16)"
FLOW_SQL_PROVIDER_PASSWORD="$(openssl rand -hex 16)"
FLOW_SQL_TLS_PASSWORD="$(openssl rand -hex 16)"
export FLOW_IMAP_TEST_PASSWORD FLOW_MQTT_TEST_PASSWORD FLOW_SQL_PROVIDER_PASSWORD FLOW_SQL_TLS_PASSWORD
export FLOW_PROVIDER_LIVE_DIR="$WORK"

# The broker's password file: PBKDF2-SHA512 with 101 rounds and a random salt
# ("$7$", the format of the broker's own tool, which the image does not carry).
uv run --locked python - "$WORK/mqtt/passwd" <<'PY'
import base64, hashlib, os, sys
salt = os.urandom(12)
digest = hashlib.pbkdf2_hmac("sha512", os.environ["FLOW_MQTT_TEST_PASSWORD"].encode(), salt, 101)
line = "flow:$7$101$%s$%s\n" % (base64.b64encode(salt).decode(), base64.b64encode(digest).decode())
with open(sys.argv[1], "w", encoding="ascii") as out:
    out.write(line)
PY

# The containers run as their own users: they read the files of this run,
# which hold only throw-away material and go with the directory.
rm -f "$WORK/ca/ca.key" "$WORK/ca/"*.csr "$WORK/ca/"*.srl
chmod 0755 "$WORK" "$WORK/mqtt" "$WORK/db"
chmod 0644 "$WORK/mqtt/"* "$WORK/db/"*

port() { # offset, container port
    if [[ -n "${FLOW_PROVIDER_PORT_BASE:-}" ]]; then
        echo "127.0.0.1:$((FLOW_PROVIDER_PORT_BASE + $1)):$2"
    else
        echo "127.0.0.1::$2"
    fi
}
{
    echo "services:"
    echo "  provider-imap:"
    echo "    ports: [\"$(port 0 3143)\"]"
    echo "  provider-mqtt:"
    echo "    ports: [\"$(port 1 1883)\", \"$(port 2 8883)\"]"
    echo "  provider-db:"
    echo "    ports: [\"$(port 3 5432)\"]"
    if [[ -n "${FLOW_PROVIDER_SUBNET:-}" ]]; then
        echo "networks:"
        echo "  default:"
        echo "    ipam:"
        echo "      config: [{subnet: \"$FLOW_PROVIDER_SUBNET\"}]"
    fi
} >"$WORK/override.yml"

echo "== start ($PROJECT)"
compose up -d --wait --wait-timeout 120 --quiet-pull

published() { # service, container port -> host:port on 127.0.0.1
    local at
    at="$(compose port "$1" "$2")"
    echo "127.0.0.1:${at##*:}"
}
imap="$(published provider-imap 3143)"
mqtt_plain="$(published provider-mqtt 1883)"
mqtt_tls="$(published provider-mqtt 8883)"
db="$(published provider-db 5432)"

# SMTP is not needed: the suites deliver over IMAP APPEND.
export FLOW_IMAP_TEST="$imap"
export FLOW_MQTT_TEST="$mqtt_plain,$mqtt_tls"
export FLOW_MQTT_TEST_CA="$WORK/ca/ca.crt"
export FLOW_SQL_PROVIDER_DSN="postgresql://flow_sql:${FLOW_SQL_PROVIDER_PASSWORD}@${db}/flow_sql"
export FLOW_SQL_TLS_TEST="$db"
export FLOW_SQL_TLS_CA="$WORK/ca/ca.crt"

echo "== suites"
status=0
uv run --locked pytest -p no:cacheprovider --junitxml "$WORK/report.xml" "${SUITES[@]}" || status=$?
uv run --locked python scripts/check_no_skips.py "$WORK/report.xml" || status=1
exit "$status"
