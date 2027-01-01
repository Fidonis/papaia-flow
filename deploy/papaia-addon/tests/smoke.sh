#!/usr/bin/env bash
# Smoke test of the add-on bundle (ADR 0074): starts it hardened as shipped,
# next to a throw-away Keycloak with TLS under the name keycloak (as in the
# core), brings the realm into Flow's state as the realm sync of the core
# would (flow-idp setup twice, idempotent; the keys of flow-console and
# flow-engine from the files flow-pki-init hands to the core, as the realm
# sync reads them; the token goes over stdin and never lies in a file),
# writes a platform catalog with Flow's entries, checks that flow-control and
# the action doctor name a realm without the directory client, that
# flow-control reads the directory through the link container once the client
# is there, that the doctor (no credential) is green and that egress is
# enforced. It then runs the action smoke (FLOW-088) as three throw-away check accounts of the realm:
# the full list passes, the counts stay equal, no password shows in the
# output, and with the database stopped the action fails and names the
# checkpoint (FLO-20-A1 to A3). A second project
# with another subnet base starts flow-egress alone and checks that it listens
# in that base (OPS-22). At the end it runs the steps of a restore without an
# erasure journal at a backup target (ADR 0160). Everything lives in a temporary directory and the
# projects papaia-flow-smoke and papaia-flow-smoke-b, removed at the end.
# Compose runs a copy of the bundle in that directory: Docker creates a
# missing bind source (./pki/... without PAPAIA_PKI_DIR) as root, and
# flow-pki-init writes into the configuration as root, so nothing of the run
# may land in the checkout. The cleanup hands the directory back to the
# caller before removing it.
#
#   make addon-smoke                      # builds both images as :addon-smoke
#   FLOW_IMAGE=papaia-flow:dev deploy/papaia-addon/tests/smoke.sh
#   SMOKE_SUBNET_BASE=10.243 SMOKE_SUBNET_BASE_B=10.244 deploy/papaia-addon/tests/smoke.sh
#   SMOKE_PROJECT=x-flow SMOKE_CORE_PROJECT=x-core deploy/papaia-addon/tests/smoke.sh
#
# SMOKE_PROJECT names the Compose project (the second one gets "-b") and the
# short-lived containers of the run; SMOKE_CORE_PROJECT stands for the core's
# project (PAPAIA_PROJECT), which names the shared networks. On a shared host
# every Docker object of the run then carries a prefix of the caller's.
#
# The subnets follow PAPAIA_FLOW_SUBNET_BASE as in an installation: 10.241 and
# 10.242 by default, so the test runs next to the dev stack (10.231).
set -euo pipefail

ADDON="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
REPO="$(cd "$ADDON/../.." && pwd)"
IMAGE="${FLOW_IMAGE:-papaia-flow:addon-smoke}"
DB_IMAGE="${FLOW_POSTGRES_IMAGE:-papaia-flow-postgres:addon-smoke}"
PROJECT="${SMOKE_PROJECT:-papaia-flow-smoke}"
PROJECT_B="$PROJECT-b"
CORE="${SMOKE_CORE_PROJECT:-papaia-smoke}"
BASE="${SMOKE_SUBNET_BASE:-10.241}"
BASE_B="${SMOKE_SUBNET_BASE_B:-10.242}"
APP_NET="$CORE-papaia-flow-net"
WORK="$(mktemp -d)"
BUNDLE="$WORK/bundle"
KC_PASSWORD="$(openssl rand -hex 16)"

compose() {
    docker compose -p "$PROJECT" --env-file "$WORK/smoke.env" \
        -f "$BUNDLE/docker-compose.yml" -f "$WORK/override.yml" -f "$WORK/journal.yml" "$@"
}
compose_b() {
    docker compose -p "$PROJECT_B" --env-file "$WORK/smoke-b.env" \
        -f "$BUNDLE/docker-compose.yml" -f "$WORK/override-b.yml" "$@"
}
# The bundle while the core keeps no erasure journal at a backup target.
compose_no_journal() {
    docker compose -p "$PROJECT" --env-file "$WORK/smoke.env" \
        -f "$BUNDLE/docker-compose.yml" -f "$WORK/override.yml" "$@"
}
# One statement as the owner of the database.
query() {
    # shellcheck disable=SC2016 # expanded in the container
    compose exec -T flow-db sh -c 'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -v ON_ERROR_STOP=1 -qAtc "$1"' - "$1"
}
cleanup() {
    compose --profile actions down -v >/dev/null 2>&1 || true
    compose_b down -v >/dev/null 2>&1 || true
    # Files of root (flow-pki-init, bind sources Docker created) go back to
    # the caller as the same image wrote them, so the removal below succeeds.
    if docker image inspect "$IMAGE" >/dev/null 2>&1; then
        docker run --rm --name "$PROJECT-chown" --network none --user 0:0 -v "$WORK:/work" --entrypoint chown \
            "$IMAGE" -R "$(id -u):$(id -g)" /work >/dev/null 2>&1 || true
    fi
    rm -rf "$WORK"
}
trap cleanup EXIT
fail() {
    echo "FAIL: $*" >&2
    compose logs --tail 30 >&2 || true
    exit 1
}

# The bundle as shipped, without an operator's .env or pki of the checkout.
mkdir -p "$BUNDLE"
tar -C "$ADDON" --exclude ./.env --exclude ./pki -cf - . | tar -C "$BUNDLE" -xf -
mkdir -p "$WORK/cfg/addons/papaia-flow" "$WORK/cfg/certs" "$WORK/cfg/security" \
    "$WORK/cfg/platform" "$WORK/cfg/state" "$WORK/kc"
# The key folder of svc-flow-notify as the realm sync of the core leaves it;
# without a core no key: notifications use the defaults (ADR 0153).
mkdir -p "$WORK/cfg/security/service-accounts/svc-flow-notify"
chmod 0700 "$WORK/cfg/security/service-accounts/svc-flow-notify"
# The key folder of svc-flow-knowledge, left the same way and without a key.
mkdir -p "$WORK/cfg/security/service-accounts/svc-flow-knowledge"
chmod 0700 "$WORK/cfg/security/service-accounts/svc-flow-knowledge"
# And the one of svc-flow-mail.
mkdir -p "$WORK/cfg/security/service-accounts/svc-flow-mail"
chmod 0700 "$WORK/cfg/security/service-accounts/svc-flow-mail"
# The list of protected hosts as the platform seeds it: empty (ADR 0131).
printf '[]\n' >"$WORK/cfg/security/protected-hosts.yaml"
# The installation key erasure-hmac as the core leaves it: hexadecimal text,
# read by flow-pki-init as root (ADR 0160). A throw-away key of this run.
(umask 077 && openssl rand -hex 32 >"$WORK/cfg/security/erasure-hmac")
openssl req -x509 -newkey ec -pkeyopt ec_paramgen_curve:P-256 -nodes -days 1 \
    -subj "/CN=smoke-ca" -keyout "$WORK/ca.key" -out "$WORK/cfg/certs/local-ca.crt" 2>/dev/null
openssl req -newkey ec -pkeyopt ec_paramgen_curve:P-256 -nodes -subj "/CN=keycloak" \
    -keyout "$WORK/kc/tls.key" -out "$WORK/kc.csr" 2>/dev/null
printf 'subjectAltName=DNS:keycloak\nbasicConstraints=CA:FALSE\n' > "$WORK/ext.cnf"
openssl x509 -req -in "$WORK/kc.csr" -CA "$WORK/cfg/certs/local-ca.crt" -CAkey "$WORK/ca.key" \
    -CAcreateserial -days 1 -extfile "$WORK/ext.cnf" -out "$WORK/kc/tls.crt" 2>/dev/null
chmod 0644 "$WORK/kc/tls.key"
chmod 0755 "$WORK" "$WORK/cfg" "$WORK/cfg/addons" "$WORK/cfg/addons/papaia-flow"

# Every network without a fixed subnet in the bundle gets one in the base too,
# so neither project takes a range from Docker's default pool. The bundle names
# them: a new network is covered without a change here.
other_networks() {
    (cd "$REPO" && uv run python - "$ADDON/docker-compose.yml" "$1") <<'PY'
import sys
from pathlib import Path

import yaml

networks = yaml.safe_load(Path(sys.argv[1]).read_text(encoding="utf-8"))["networks"]
free = [n for n, spec in networks.items() if not (spec or {}).get("ipam")]
assert free and len(free) <= 30, free  # .70 to .99, above every fixed subnet of the stack
for i, name in enumerate(free, 70):
    print(f"  {name}:\n    ipam: {{config: [{{subnet: {sys.argv[2]}.{i}.0/24}}]}}")
PY
}

{
    cat <<EOF
services:
  keycloak:
    image: quay.io/keycloak/keycloak:26.7.0
    command: ["start-dev", "--https-port=8443", "--http-enabled=false"]
    environment:
      KC_BOOTSTRAP_ADMIN_USERNAME: admin
      KC_BOOTSTRAP_ADMIN_PASSWORD: $KC_PASSWORD
      KC_HTTPS_CERTIFICATE_FILE: /kc/tls.crt
      KC_HTTPS_CERTIFICATE_KEY_FILE: /kc/tls.key
    volumes: ["$WORK/kc:/kc:ro"]
    networks: [app]
networks:
EOF
    other_networks "$BASE"
} > "$WORK/override.yml"
{
    echo "networks:"
    other_networks "$BASE_B"
} > "$WORK/override-b.yml"

# The shipped .env.example seeded as `papaia-ctl addon install` seeds it: the
# questions of the manifest (env_prompts) answered from the core's values, their
# defaults, throw-away secrets of this run and tests/smoke-answers.txt; GENERATE_*
# replaced by values of this run. A question none of these answers fails here
# with its name. run.txt holds the settings of this run, not an operator's.
# The erasure journal as the core lays it out (core 1.10.0, ADR 0182): the
# file papaia-flow.jsonl, empty and for the caller's account alone, bound into
# the writer services of the manifest (the service of erasure-replay and the
# one behind the `me` entry) inside an empty folder of their own.
JOURNAL="$WORK/backup/erasure-journal/papaia-flow.jsonl"
mkdir -p "$WORK/backup/erasure-journal"
chmod 0700 "$WORK/backup/erasure-journal"
(umask 077 && : >"$JOURNAL")
{
    echo "services:"
    for writer in flow-lifecycle flow-api; do
        printf '  %s:\n' "$writer"
        printf '    tmpfs: ["/var/lib/papaia-backup/erasure-journal:size=1m,mode=1777"]\n'
        printf '    volumes:\n'
        printf '      - {type: bind, source: %s, target: /var/lib/papaia-backup/erasure-journal/papaia-flow.jsonl, read_only: false, bind: {create_host_path: false}}\n' \
            "$JOURNAL"
    done
} >"$WORK/journal.yml"
printf 'PAPAIA_CONFIG_DIR=%s\nUID=%s\nOIDC_ISSUER=%s\n' \
    "$WORK/cfg" "$(id -u)" "https://keycloak:8443/realms/papaia" > "$WORK/core.env"
printf 'PAPAIA_PROJECT=%s\nPAPAIA_FLOW_SSL_CERT_FILE=/certs/local-ca.crt\nPAPAIA_FLOW_IMAGE=%s\nPAPAIA_FLOW_POSTGRES_IMAGE=%s\nPAPAIA_FLOW_SUBNET_BASE=%s\n' \
    "$CORE" "$IMAGE" "$DB_IMAGE" "$BASE" > "$WORK/run.txt"
answers="$( (cd "$REPO" && uv run --quiet python scripts/smoke_answers.py --bundle "$ADDON" \
    --answers "$ADDON/tests/smoke-answers.txt" --answers "$WORK/run.txt" \
    --core-env "$WORK/core.env" --out "$WORK/smoke.env") 2>&1)" || fail "$answers"
# The key the core makes for Flow's model aliases at `papaia-ctl addon start`
# and writes into the add-on's .env (ADR 0155): a throw-away value of this run.
printf 'PAPAIA_MODEL_KEY=%s\n' "$(openssl rand -hex 32)" >>"$WORK/smoke.env"
# The add-on's .env where the core keeps it: flow-pki-init reads the secrets
# there and nowhere else (FLO-53-A1).
(umask 077 && cp "$WORK/smoke.env" "$WORK/cfg/addons/papaia-flow/.env")
# The same answers in a second project with its own base and network names.
sed -e "s#^PAPAIA_PROJECT=.*#PAPAIA_PROJECT=$CORE-b#" \
    -e "s#^PAPAIA_FLOW_SUBNET_BASE=.*#PAPAIA_FLOW_SUBNET_BASE=$BASE_B#" \
    "$WORK/smoke.env" > "$WORK/smoke-b.env"
chmod 0600 "$WORK/smoke-b.env"

# flow-egress listens on the address of its base in flow-p-files, and that
# network has the subnet of the base (OPS-22).
egress_in_base() {
    local project="$1" base="$2" logs="" subnet
    for _ in $(seq 1 20); do
        logs="$(docker logs "$project-flow-egress-1" 2>/dev/null || true)"
        grep -qF "\"listen\": \"$base.21.10\"" <<<"$logs" && break
        sleep 2
    done
    grep -qF "\"listen\": \"$base.21.10\"" <<<"$logs" \
        || fail "flow-egress of $project does not listen on $base.21.10"
    if grep -q "could not bind" <<<"$logs"; then
        fail "flow-egress of $project could not bind"
    fi
    subnet="$(docker network inspect -f '{{range .IPAM.Config}}{{.Subnet}}{{end}}' \
        "${project}_flow-p-files")"
    [[ "$subnet" == "$base.21.0/24" ]] || fail "flow-p-files of $project is $subnet"
    echo "OK    flow-egress of $project listens on $base.21.10 in $subnet"
}

echo "== start"
# On a failure the last lines of Compose name the cause (no container logs).
up="$(compose up -d --quiet-pull 2>&1)" || fail "compose up: $(tail -n 3 <<<"$up")"
for _ in $(seq 1 60); do
    [[ "$(docker inspect -f '{{.State.Health.Status}}' "$PROJECT-flow-api-1" 2>/dev/null)" == healthy ]] && break
    sleep 3
done
[[ "$(docker inspect -f '{{.State.Health.Status}}' "$PROJECT-flow-api-1")" == healthy ]] || fail "flow-api not healthy"
echo "OK    flow-api healthy (read only, no capabilities, no published port)"

echo "== erasure journal"
# flow-control hands a line to the journal service, which writes it into the
# file the core binds; nothing else of the backup target is mounted (ADR 0182).
[[ "$(docker inspect -f '{{.State.Health.Status}}' "$PROJECT-flow-lifecycle-1")" == healthy ]] ||
    fail "journal service not healthy"
[[ "$(docker inspect -f '{{.Config.User}}' "$PROJECT-flow-lifecycle-1")" == "$(id -u):10001" ]] ||
    fail "journal service does not run as the account of the configuration"
journal_line() {
    compose exec -T flow-control python3 -c '
import sys
from papaia_kit.erasure import Kind
from papaia_flow_services import erasure_journal
recorder = erasure_journal.from_env({"FLOW_ERASURE_SOCKET": "/run/flow-journal/journal.sock"})
print(recorder.journal.record(Kind.ERASE, object_ref=sys.argv[1], sub="smoke", reason="art17").seq)
' "$1"
}
seq="$(journal_line run:999999 2>&1)" || fail "flow-control cannot hand a line to the journal service: $seq"
python3 - "$JOURNAL" "$seq" <<'PY' || fail "no line of papaia-flow in the journal the core binds"
import json, stat, sys
from pathlib import Path
path, seq = Path(sys.argv[1]), int(sys.argv[2])
lines = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
assert [(l["module"], l["seq"], l["object_ref"]) for l in lines] == [("papaia-flow", seq, "run:999999")]
assert "smoke" not in path.read_text(encoding="utf-8")
assert stat.S_IMODE(path.stat().st_mode) == 0o600
PY
for service in flow-control flow-api; do
    if compose exec -T "$service" sh -c 'test -e /var/lib/flow/erasure || test -r /run/flow/erasure-hmac' \
        >/dev/null 2>&1; then
        fail "$service sees the local copy or the key of the journal"
    fi
done
echo "OK    flow-control -> journal service -> papaia-flow.jsonl (seq $seq, mode 0600, no subject)"

echo "== realm"
token() {
    docker run --rm --name "$PROJECT-token" --network "$APP_NET" -v "$WORK/cfg/certs:/certs:ro" \
        -e KC_PASSWORD="$KC_PASSWORD" \
        --entrypoint python3 "$IMAGE" -c '
import os, time, httpx
for _ in range(60):
    try:
        r = httpx.post("https://keycloak:8443/realms/master/protocol/openid-connect/token",
                       data={"grant_type": "password", "client_id": "admin-cli", "username": "admin",
                             "password": os.environ["KC_PASSWORD"]}, verify="/certs/local-ca.crt")
        if r.status_code == 200:
            print(r.json()["access_token"]); break
    except httpx.TransportError:
        pass
    time.sleep(3)
'
}
TOKEN="$(token)"
[[ -n "$TOKEN" ]] || fail "no admin token"
docker run --rm --name "$PROJECT-realm" --network "$APP_NET" -v "$WORK/cfg/certs:/certs:ro" -e TOKEN="$TOKEN" \
    --entrypoint python3 "$IMAGE" -c '
import os, httpx
r = httpx.post("https://keycloak:8443/admin/realms", json={"realm": "papaia", "enabled": True},
               headers={"Authorization": "Bearer " + os.environ["TOKEN"]}, verify="/certs/local-ca.crt")
assert r.status_code == 201, r.status_code
' || fail "create realm"
# The realm as the platform leaves it: no client flow-directory. flow-control
# says once that it has no directory, and the doctor shows it as a note.
echo "== without the directory client"
flow_log() { compose logs --no-log-prefix --since "$1" flow-control 2>/dev/null; }
since="$(date -u +%Y-%m-%dT%H:%M:%SZ)"
compose restart flow-control >/dev/null 2>&1
for _ in $(seq 1 20); do
    grep -q 'no directory of persons' <<<"$(flow_log "$since")" && break
    sleep 3
done
[[ "$(grep -c 'no directory of persons' <<<"$(flow_log "$since")")" == 1 ]] ||
    fail "flow-control does not say once that it has no directory"
if grep -q 'directory reconciliation failed' <<<"$(flow_log "$since")"; then
    fail "a missing directory client is logged as a failure"
fi
note="$(compose --profile actions run --rm -T flow-doctor 2>/dev/null | grep ' directory: ' || true)"
[[ "$note" == "NOTE  directory: no client flow-directory"* ]] || fail "doctor without the client: $note"
echo "OK    flow-control and the doctor name the missing directory client"
# What the README gives for a person who leaves meanwhile: the host command
# needs no directory, and the next round creates the tasks.
leaver="11111111-2222-4333-8444-555555555555"
query "INSERT INTO flow_access.bindings (kind, subject, folder, role, environment, created_by)
       VALUES ('person', '$leaver', '/', 'owner', 'prod', 'smoke')" >/dev/null
answer="$(compose exec -T flow-control flow-outage --actor "smoke" --reason "left" lock "$leaver")" ||
    fail "flow-outage lock: $answer"
grep -q '"kind": "lock"' <<<"$answer" || fail "flow-outage lock: $answer"
tasks=""
for _ in $(seq 1 20); do
    tasks="$(query "SELECT kind || ' ' || object_id FROM flow_directory.tasks WHERE person_id = '$leaver'")"
    [[ -n "$tasks" ]] && break
    sleep 2
done
[[ "$tasks" == "hand_over_ownership /" ]] || fail "flow-outage lock left no task: $tasks"
query "DELETE FROM flow_access.bindings WHERE subject = '$leaver'" >/dev/null
echo "OK    flow-outage lock works without a directory: $answer"

# The public keys Flow hands to the core: one file per client_keys entry of
# the manifest, readable by everyone, writable by its owner only. The setup
# below registers exactly these, so a client whose key is not handed over
# fails here and not first in an installation.
KEYS="$WORK/cfg/addons/papaia-flow/keys"
handed="$(cd "$REPO" && uv run --quiet python - "$ADDON/papaia-app.yaml" "$KEYS" <<'PY'
import json, stat, sys
from pathlib import Path
import yaml
manifest, keys = yaml.safe_load(Path(sys.argv[1]).read_text(encoding="utf-8")), Path(sys.argv[2])
for entry in manifest["client_keys"]:
    path = keys.parent / entry["jwks_file"]
    if path.is_symlink() or not path.is_file():
        sys.exit(f"no key file {entry['jwks_file']} of {entry['client']}")
    if stat.S_IMODE(path.stat().st_mode) != 0o644:
        sys.exit(f"mode of {entry['jwks_file']}")
    for key in json.loads(path.read_text(encoding="utf-8"))["keys"]:
        if set(key) != {"kty", "crv", "x", "y", "kid", "use", "alg"}:
            sys.exit(f"members of {entry['jwks_file']}")
    print(entry["client"], end=" ")
PY
)" || fail "the public keys are not handed to the core as client_keys declares them"
echo "OK    public keys handed to the core: $handed"
sed -e 's#^engine_client_jwks = .*#engine_client_jwks = "/client-keys/flow-engine.jwks.json"#' \
    -e 's#^console_client_jwks = .*#console_client_jwks = "/client-keys/flow-console.jwks.json"#' \
    "$ADDON/integration/papaia-flow/idp-setup.toml" >"$WORK/idp-setup.toml"
[[ "$(grep -c '"/client-keys/' "$WORK/idp-setup.toml")" == 2 ]] || fail "key files of the realm setup"
chmod 0644 "$WORK/idp-setup.toml"

# The realm sync of the core, stood in for by Flow's own setup against the
# throw-away realm. The token reaches it over stdin only.
realm_setup() {
    printf '%s' "$TOKEN" | docker run --rm -i --name "$PROJECT-realm-setup" --network "$APP_NET" \
        -v "$WORK/cfg/certs:/certs:ro" -e SSL_CERT_FILE=/certs/local-ca.crt \
        -v "$WORK/idp-setup.toml:/etc/flow/idp-setup.toml:ro" -v "$KEYS:/client-keys:ro" \
        --mount "type=volume,src=${PROJECT}_flow-pki,dst=/run/flow,readonly,volume-subpath=control" \
        "$IMAGE" flow-idp setup --config /etc/flow/idp-setup.toml --keys-dir /run/flow \
        --idp https://keycloak:8443 --console-url https://flow.example.com \
        --admin-token-file /dev/stdin 2>/dev/null | tail -1
}
first="$(realm_setup)"
[[ "$first" == *"in the desired state"* ]] || fail "realm setup: $first"
echo "OK    realm setup: $first"
second="$(realm_setup)"
[[ "$second" == *"(0 changes)" ]] || fail "realm setup not idempotent: $second"
echo "OK    realm setup again: $second"
# The core's realm gives the group paths as "groups" (the add-on reads them
# there, FLOW_OIDC_GROUPS_CLAIM): the stand-in adds that mapper to the scope
# flow-groups, beside Flow's own kc_groups, which the setup alone looks at.
TOKEN="$(token)"
docker run --rm --name "$PROJECT-groups" --network "$APP_NET" -v "$WORK/cfg/certs:/certs:ro" -e TOKEN="$TOKEN" \
    --entrypoint python3 "$IMAGE" -c '
import os, httpx
h = {"Authorization": "Bearer " + os.environ["TOKEN"]}
base = "https://keycloak:8443/admin/realms/papaia"
scope = next(s for s in httpx.get(base + "/client-scopes", headers=h, verify="/certs/local-ca.crt").json()
             if s["name"] == "flow-groups")
mapper = {"name": "groups", "protocol": "openid-connect", "protocolMapper": "oidc-group-membership-mapper",
          "config": {"claim.name": "groups", "full.path": "true", "access.token.claim": "true",
                     "id.token.claim": "false", "userinfo.token.claim": "false"}}
r = httpx.post(base + "/client-scopes/" + scope["id"] + "/protocol-mappers/models", json=mapper,
               headers=h, verify="/certs/local-ca.crt")
assert r.status_code == 201, r.status_code
' || fail "groups mapper of the core"
echo "OK    group paths as groups, as the core gives them"
find "$WORK/cfg" -name '*token*' | grep -q . && fail "a token file lies in the configuration"
echo "OK    no token file in the configuration (T58)"

# The check accounts of the action smoke: three persons of the throw-away realm
# with a password only (PAPAIA_FLOW_CHECK_ACCOUNTS of tests/smoke-answers.txt),
# passwords of this run. They reach the container on stdin and lie only in
# check/accounts of the add-on's configuration folder, 0600 for uid 10002, the
# user of the action.
CHECK_USERS="$(sed -n 's/^PAPAIA_FLOW_CHECK_ACCOUNTS=//p' "$WORK/smoke.env")"
mkdir -p "$WORK/cfg/addons/papaia-flow/check"
(
    umask 077
    for user in ${CHECK_USERS//,/ }; do
        printf '%s:%s\n' "$user" "$(openssl rand -hex 24)"
    done >"$WORK/cfg/addons/papaia-flow/check/accounts"
)
docker run --rm -i --name "$PROJECT-accounts" --network "$APP_NET" -v "$WORK/cfg/certs:/certs:ro" -e TOKEN="$TOKEN" \
    --entrypoint python3 "$IMAGE" -c '
import os, sys, httpx
realm = "https://keycloak:8443/admin/realms/papaia"
admin = realm + "/users"
auth = {"Authorization": "Bearer " + os.environ["TOKEN"]}
# The check group: its full path is in the token of each check account
# (client scope flow-groups), as an operator sets it up (ADR 0176).
r = httpx.post(realm + "/groups", headers=auth, verify="/certs/local-ca.crt", json={"name": "flow-check"})
assert r.status_code in (201, 409), r.status_code
for line in sys.stdin.read().splitlines():
    user, _, password = line.partition(":")
    r = httpx.post(admin, headers=auth, verify="/certs/local-ca.crt", json={
        "username": user, "enabled": True, "emailVerified": True, "requiredActions": [],
        "firstName": "Check", "lastName": user, "email": user + "@check.invalid",
        "groups": ["/flow-check"],
        "credentials": [{"type": "password", "value": password, "temporary": False}]})
    assert r.status_code == 201, r.status_code
' <"$WORK/cfg/addons/papaia-flow/check/accounts" || fail "check accounts"
# Kept in this shell to prove that no output shows one.
passwords="$(cut -d: -f2- "$WORK/cfg/addons/papaia-flow/check/accounts")"
docker run --rm --name "$PROJECT-accounts-owner" --network none --user 0:0 \
    -v "$WORK/cfg/addons/papaia-flow/check:/check" \
    --entrypoint /bin/sh "$IMAGE" -c \
    'chown -R 10002:10002 /check && chmod 0700 /check && chmod 0600 /check/accounts' ||
    fail "owner of the check accounts"
echo "OK    three check accounts in the realm, passwords for the action only"

# The platform catalog as the core renders it, with Flow's two entries.
docker run --rm --name "$PROJECT-catalog" -v "$WORK/cfg/platform:/out" --user "$(id -u):$(id -g)" \
    --entrypoint python3 "$IMAGE" -c '
import json
from papaia_kit.catalog import content_hash
text = {"de": "Flow", "en": "Flow"}
roles = ["flow-member", "flow-author", "flow-reviewer", "flow-admin"]
console = {"id": "flow.console", "provider": "papaia-flow", "version": "0.3.0", "kind": "ui",
    "state": "running", "trust": "platform", "title": text, "identity": ["person"],
    "ui": [{"id": "flow", "title": text, "icon": "flow", "order": 30,
            "public_url": "https://flow.example.com/", "visible_for_roles": roles,
            "opens_in": "same_tab"}],
    "roles": [{"name": r, "title": {"de": r, "en": r}} for r in roles]}
runs = {"id": "flow.runs", "provider": "papaia-flow", "version": "0.3.0", "kind": "rest",
    "state": "running", "trust": "platform", "title": text,
    "address": "http://flow-module-relay:8080/", "audience": "flow", "identity": ["person"],
    "operations": [{"name": "list_tasks", "version": 1, "title": text, "via": "rest",
        "method": "GET", "path": "/api/v1/me/tasks", "effect": "read", "retry": "safe",
        "input_schema": {"type": "object", "additionalProperties": False},
        "output_schema": {"type": "object"}, "data_class_max": "personal",
        "rights_check": "server"}]}
services = [dict(e, content_hash=content_hash(e)) for e in (console, runs)]
doc = {"format": "papaia.platform-services/1", "generated_at": "2026-11-22T00:00:00Z",
    "addon_api": 12, "identity": {"issuer": "https://keycloak:8443/realms/papaia",
    "token_endpoint_internal": "https://keycloak:8443/realms/papaia/protocol/openid-connect/token",
    "jwks_uri_internal": "https://keycloak:8443/realms/papaia/protocol/openid-connect/certs"},
    "services": services, "models": []}
open("/out/services.json", "w").write(json.dumps(doc))
' || fail "catalog"
echo "== directory through the link"
since="$(date -u +%Y-%m-%dT%H:%M:%SZ)"
compose restart flow-control >/dev/null 2>&1
for _ in $(seq 1 20); do
    grep -q 'admin/realms/papaia/users.*200 OK' <<<"$(flow_log "$since")" && break
    sleep 3
done
# Not as a pipe: grep -q ends early, and pipefail would report the writer.
grep -q 'admin/realms/papaia/users.*200 OK' <<<"$(flow_log "$since")" || fail "directory reconciliation"
echo "OK    flow-control reads the directory via flow-idp-link (TLS verified)"
docker inspect -f '{{range $k, $v := .NetworkSettings.Networks}}{{$k}} {{end}}' "$PROJECT-flow-control-1" \
    | grep -q "$APP_NET" && fail "flow-control is on the shared network"
echo "OK    flow-control is not on $APP_NET"

echo "== action doctor"
doctor="$(compose --profile actions run --rm -T flow-doctor 2>/dev/null)" || fail "doctor: $doctor"
grep -q '^OK    directory: reconciled with the realm' <<<"$doctor" || fail "doctor: $doctor"
[[ "$(tail -1 <<<"$doctor")" == "OK    bundle: all "*" checks passed" ]] || fail "doctor: $doctor"
tail -1 <<<"$doctor"

echo "== action smoke"
no_password() { # output
    local password
    while IFS= read -r password; do
        [[ -n "$password" ]] || continue
        if grep -qF "$password" <<<"$1"; then
            fail "a password of a check account is in the output"
        fi
    done <<<"$passwords"
}
status=0
smoke="$(compose --profile actions run --rm -T flow-smoke 2>&1)" || status=$?
no_password "$smoke"
grep -E '^(bestanden|nicht )' <<<"$smoke" || true
((status == 0)) || fail "action smoke: exit $status"
grep -qx 'Rauchtest bestanden.' <<<"$smoke" || fail "action smoke: no verdict"
for title in "Dienste bereit" "Bereitschafts-Endpunkte 200" "API ohne Token 401" \
    "Prüfkonten eingetragen" "Anmeldung einer Person über den Code-Weg" \
    "Beispielablauf Webhook → Schritt → Freigabe durch zweite Person → Abschluss" \
    "Webhook ohne Token 401" "Zeitplan ohne Dienstkonto abgelehnt" "Selbstfreigabe abgelehnt" \
    "Prüfkette verifiziert" "Bestand unverändert"; do
    grep -q "^bestanden  *$title" <<<"$smoke" || fail "action smoke: $title"
done
# FLO-20-A3: persons, workflows and connections count the same as before.
counts="$(sed -n 's/^bestanden  *Bestand unverändert: //p' <<<"$smoke")"
grep -qE '^persons ([0-9]+)→\1, workflows ([0-9]+)→\2, connections ([0-9]+)→\3$' <<<"$counts" ||
    fail "action smoke: counts $counts"
echo "OK    action smoke passed as the check accounts ($counts)"
# FLO-20-A2: with the database stopped the action fails and names the checkpoint.
compose stop flow-db >/dev/null 2>&1
status=0
stopped="$(compose --profile actions run --rm -T flow-smoke 2>&1)" || status=$?
no_password "$stopped"
((status != 0)) || fail "action smoke with the database stopped: exit 0"
grep -q '^nicht bestanden  *Dienste bereit: flow-db' <<<"$stopped" ||
    fail "action smoke with the database stopped: checkpoint not named"
echo "OK    action smoke with the database stopped: exit $status, Dienste bereit: flow-db"
compose start flow-db >/dev/null 2>&1

echo "== egress"
(cd "$REPO" && uv run flow-doctor --project "$PROJECT") || fail "egress"
egress_in_base "$PROJECT" "$BASE"

echo "== second subnet base"
compose_b up -d --quiet-pull --no-deps flow-egress >/dev/null 2>&1 || fail "compose up ($PROJECT_B)"
egress_in_base "$PROJECT_B" "$BASE_B"
compose_b down -v >/dev/null 2>&1

# The steps papaia-ctl runs after a restore while the core keeps no journal at a
# backup target (ADR 0160, addendum): the local copy is applied, Flow starts.
echo "== restore without a journal at a backup target"
compose stop flow-control flow-api flow-lifecycle >/dev/null 2>&1
query "UPDATE flow_api.erasure_applied SET seq = 0" >/dev/null
action() {
    local name="$1"
    shift
    compose_no_journal --profile actions run --rm -T -e PAPAIA_ERASURE_TRIGGER=restore \
        -e PAPAIA_CORRELATION_ID=0b6f5c1e-7a2d-4c3b-9e8f-1a2b3c4d5e6f "$@" "$name"
}
if refused="$(action erasure-replay flow-lifecycle 2>&1)"; then
    fail "erasure-replay without a target and without the word of the core: $refused"
fi
grep -q 'failed (journal_unavailable)' <<<"$refused" || fail "erasure-replay: $refused"
replayed="$(action erasure-replay -e PAPAIA_ERASURE_TARGET=none flow-lifecycle 2>/dev/null)" ||
    fail "erasure-replay from the local copy: $replayed"
replay_row() {
    python3 - "$1" "$2" "$3" <<'PY'
import json, sys
(row,) = [json.loads(line) for line in sys.argv[1].splitlines() if line.startswith("{")]
assert (row["event"], row["result"]) == ("erasure_replayed", "allowed"), row
assert row["correlation_id"] == "0b6f5c1e-7a2d-4c3b-9e8f-1a2b3c4d5e6f", row
detail = row["detail"]
assert (detail["source"], detail["local_copy"]) == ("local_copy", sys.argv[2]), row
assert detail["seq"] >= int(sys.argv[3]), row
assert sys.argv[2] != "complete" or detail["by_kind"]["erase"] >= 1, row
PY
}
replay_row "$replayed" complete "$seq" || fail "the row of erasure-replay: $replayed"
# papaia-ctl rollback and restore --restart-clean delete the copy.
compose_no_journal rm -sf flow-lifecycle flow-pki-init >/dev/null 2>&1
docker volume rm "${PROJECT}_papaia-erasure" >/dev/null || fail "delete the volume of the local copy"
replayed="$(action erasure-replay -e PAPAIA_ERASURE_TARGET=none flow-lifecycle 2>/dev/null)" ||
    fail "erasure-replay without the volume: $replayed"
replay_row "$replayed" missing "$seq" || fail "the row without the volume: $replayed"
echo "OK    erasure-replay names a local copy that was deleted"
# A damaged copy stops the replay and names the way out; after it Flow starts.
compose_no_journal --profile actions run --rm -T --entrypoint python3 flow-lifecycle -c '
from pathlib import Path
copy = Path("/var/lib/flow/erasure/papaia-flow.jsonl")
copy.write_text("{damaged}\n" + copy.read_text(encoding="utf-8"), encoding="utf-8")
' >/dev/null 2>&1 || fail "damage the local copy"
if refused="$(action erasure-replay -e PAPAIA_ERASURE_TARGET=none flow-lifecycle 2>&1)"; then
    fail "erasure-replay accepts a damaged copy: $refused"
fi
grep -q 'failed (journal_unreadable).*addon run papaia-flow journal-set-aside' <<<"$refused" ||
    fail "erasure-replay with a damaged copy: $refused"
aside="$(action journal-set-aside flow-lifecycle 2>&1)" || fail "journal-set-aside: $aside"
replayed="$(action erasure-replay -e PAPAIA_ERASURE_TARGET=none flow-lifecycle 2>/dev/null)" ||
    fail "erasure-replay after journal-set-aside: $replayed"
replay_row "$replayed" missing "$seq" || fail "the row after journal-set-aside: $replayed"
echo "OK    a damaged local copy stops the replay, journal-set-aside is the way out"
action post-restore flow-post-restore >/dev/null 2>&1 || fail "post-restore"
compose_no_journal up -d >/dev/null 2>&1 || fail "start after the restore"
for _ in $(seq 1 40); do
    [[ "$(docker inspect -f '{{.State.Health.Status}}' "$PROJECT-flow-control-1")" == healthy ]] && break
    sleep 3
done
[[ "$(docker inspect -f '{{.State.Health.Status}}' "$PROJECT-flow-control-1")" == healthy ]] ||
    fail "flow-control not healthy after the restore"
next="$(journal_line run:999998 2>&1)" || fail "no new line after the restore: $next"
((next > seq)) || fail "the numbering starts again after the restore: $next"
echo "OK    Flow starts after each of them, and the next deletion gets number $next"
echo "add-on smoke passed"
