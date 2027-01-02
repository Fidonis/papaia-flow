#!/bin/sh
# Creates the Flow CA, the certificates and the service keys of the add-on
# once. Runs in the flow-pki-init container; everything is written to the
# volume mounted at /pki and never leaves it. Same layout as the dev stack
# (deploy/compose/dev/flow/pki-init.sh) without the sql stand-in of R3.
set -eu

PKI=/pki
CA="$PKI/ca"

issue() { # dir kind args...
    out="$PKI/$1"
    shift
    flow-pki issue "$@" --dir "$CA" --out "$out" >/dev/null
}

# Secrets of the add-on (FLO-53-A1): the .env of the add-on (KEY=value lines,
# kept by the core under $PAPAIA_CONFIG_DIR/addons/papaia-flow) is mounted
# read-only into this container only. Each secret is written as a file into
# the directory of the one service that needs it, readable by that service's
# user only; no container gets a secret as an environment value.
secret_value() { # name
    found=""
    while IFS= read -r line || [ -n "$line" ]; do
        case "$line" in
            "$1="*) found="${line#*=}" ;;
        esac
    done < "${FLOW_SECRETS_FILE:?}"
    case "$found" in
        \"*\") found="${found#\"}"; found="${found%\"}" ;;
        \'*\') found="${found#\'}"; found="${found%\'}" ;;
    esac
    printf '%s' "$found"
}

put_secret() { # name file owner [optional]
    value="$(secret_value "$1")"
    if [ -z "$value" ] || [ "$value" = CHANGE_ME ]; then
        rm -f "$2"
        if [ "${4:-}" = optional ]; then
            return 0
        fi
        echo "flow pki: $1 is missing in the .env of the add-on" >&2
        exit 1
    fi
    mkdir -p "$(dirname "$2")"
    (umask 077 && printf '%s' "$value" > "$2.new")
    chown "$3" "$2.new"
    chmod 0400 "$2.new"
    mv -f "$2.new" "$2"
}

# The public JWK set of a client for the core's realm sync (manifest
# client_keys, ADR 0147): only a set without a private member is copied, into
# a temporary file moved in place, never through a link; readable by the core,
# writable by nobody else (the sync refuses a file others may change).
write_client_jwks() { # source target
    dir=$(dirname "$2")
    if [ -L "$dir" ] || [ -L "$2" ] || { [ -e "$2" ] && [ ! -f "$2" ]; }; then
        echo "pki-init: $2 is a link or no file; the public key is not written" >&2
        return 1
    fi
    if ! grep -q '"keys"' "$1" || grep -q '"d"' "$1" || grep -q 'PRIVATE KEY' "$1"; then
        echo "pki-init: $1 is no public JWK set; nothing is written" >&2
        return 1
    fi
    tmp=$(mktemp "$dir/.jwks.json.XXXXXX") || return 1
    if ! cat "$1" > "$tmp" || ! chmod 0644 "$tmp"; then
        rm -f "$tmp"
        return 1
    fi
    mv -f "$tmp" "$2"
}

# The audit client certificate of the source papaia-flow for flow-control
# (ADR 0132): the core writes client.crt, client.key (mode 0600) and ca.crt,
# its ingest CA, into its folder for the source, owned by root or by the
# account that owns its configuration. This container runs as root with
# DAC_OVERRIDE, which it holds for the core's other key files already, so it
# reads the key whoever owns it. flow-control gets all three or none: a name
# that is missing, a link or no regular file leaves no copy, and the old copy
# goes, since a replaced certificate no longer counts at papaia-audit. The
# set is staged in a folder of its own and renamed into place, so a running
# flow-control never reads half of it.
copy_audit_client() { # source-dir target-dir owner
    rm -rf "$2.new"
    for name in ca.crt client.crt client.key; do
        if [ -L "$1/$name" ] || [ ! -f "$1/$name" ]; then
            rm -rf "$2"
            return 1
        fi
    done
    if ! { mkdir -m 0700 "$2.new" &&
        (umask 077 && cp "$1/ca.crt" "$1/client.crt" "$1/client.key" "$2.new/") &&
        chmod 0644 "$2.new/ca.crt" "$2.new/client.crt" &&
        chown -R "$3" "$2.new"; }; then
        rm -rf "$2.new" "$2"
        return 1
    fi
    rm -rf "$2"
    mv "$2.new" "$2"
}

# Sourced by the tests for the functions above only.
if [ "${PKI_INIT_LIB:-}" = 1 ]; then
    return 0
fi

if [ ! -f "$CA/root-ca.pem" ]; then
    flow-pki init "$CA"
    issue control server flow-control
    issue ingress server flow-ingress
    issue worker worker default w1
    issue provider-files provider files
fi
# REST API in flow-api (ADR 0039, 0044): server certificate for the name the
# reverse proxy uses, and the service client certificate towards the command
# listener of flow-control.
if [ ! -f "$PKI/api/server-flow-api.pem" ]; then
    issue api server flow-api
fi
if [ ! -f "$PKI/api/client-api.pem" ]; then
    issue api client api
fi
# Client key of the console (ADR 0147): flow-api signs in persons as
# flow-console with private_key_jwt; made once, kept in flow-api's directory
# only. The core's realm sync registers the public half (client_keys).
flow-pki idp-identity flow-console --out "$PKI/api" >/dev/null
# Relay of secret redemptions (ADR 0053): service client certificate of flow-ingress.
if [ ! -f "$PKI/ingress/client-ingress.pem" ]; then
    issue ingress client ingress
fi
# The schedule stream bridge.
if [ ! -f "$PKI/provider-schedule/provider-schedule.pem" ]; then
    issue provider-schedule provider schedule
fi
# Shared v1 signing secret of the schedule provider (SE-91): flow-ingress
# verifies, the provider signs. Created once, never leaves the volume.
mkdir -p "$PKI/ingress/secrets"
if [ ! -f "$PKI/ingress/secrets/schedule.secret" ]; then
    od -An -tx1 -N32 /dev/urandom | tr -d ' \n' > "$PKI/ingress/secrets/schedule.secret"
fi
cp "$PKI/ingress/secrets/schedule.secret" "$PKI/provider-schedule/signing.secret"
# The mail provider: its certificate and a v1 signing secret of its own
# towards flow-ingress (SE-91), where it redeems the passwords of its
# connections.
if [ ! -f "$PKI/provider-mail/provider-mail.pem" ]; then
    issue provider-mail provider mail
fi
if [ ! -f "$PKI/ingress/secrets/mail.secret" ]; then
    od -An -tx1 -N32 /dev/urandom | tr -d ' \n' > "$PKI/ingress/secrets/mail.secret"
fi
cp "$PKI/ingress/secrets/mail.secret" "$PKI/provider-mail/signing.secret"
# The files provider: a signing secret of its own towards flow-ingress, where
# it hands read files over as artifacts (ADR 0096).
if [ ! -f "$PKI/ingress/secrets/files.secret" ]; then
    od -An -tx1 -N32 /dev/urandom | tr -d ' \n' > "$PKI/ingress/secrets/files.secret"
fi
cp "$PKI/ingress/secrets/files.secret" "$PKI/provider-files/signing.secret"
# The docs provider: its certificate and a signing secret of its own towards
# flow-ingress, where it fetches input artifacts (ADR 0096).
if [ ! -f "$PKI/provider-docs/provider-docs.pem" ]; then
    issue provider-docs provider docs
fi
if [ ! -f "$PKI/ingress/secrets/docs.secret" ]; then
    od -An -tx1 -N32 /dev/urandom | tr -d ' \n' > "$PKI/ingress/secrets/docs.secret"
fi
cp "$PKI/ingress/secrets/docs.secret" "$PKI/provider-docs/signing.secret"
# Pull poller (ADR 0038): worker certificate of pool "poller".
if [ ! -f "$PKI/poller/worker-poller-p1.pem" ]; then
    issue poller worker poller p1
fi
# Provider http (ADR 0120, ADR 0199): its certificate and a v1 signing secret
# of its own towards flow-ingress (SE-91), where it redeems the secrets of
# its connections and the signing secret of a notification channel.
if [ ! -f "$PKI/provider-http/provider-http.pem" ]; then
    issue provider-http provider http
fi
if [ ! -f "$PKI/ingress/secrets/http.secret" ]; then
    od -An -tx1 -N32 /dev/urandom | tr -d ' \n' > "$PKI/ingress/secrets/http.secret"
fi
cp "$PKI/ingress/secrets/http.secret" "$PKI/provider-http/signing.secret"
# Providers soap and sql (ADR 0199) and the webhook receiver (ADR 0207): the
# same, each with a secret of its own.
for name in soap sql webhook; do
    if [ ! -f "$PKI/provider-$name/provider-$name.pem" ]; then
        issue "provider-$name" provider "$name"
    fi
    if [ ! -f "$PKI/ingress/secrets/$name.secret" ]; then
        od -An -tx1 -N32 /dev/urandom | tr -d ' \n' > "$PKI/ingress/secrets/$name.secret"
    fi
    cp "$PKI/ingress/secrets/$name.secret" "$PKI/provider-$name/signing.secret"
done
flow-pki keys "$PKI/keys" >/dev/null
# Link bridge of one add-on (ADR 0115, ADR 0118): certificate under the name
# the add-on has as a provider, and a v1 signing secret of its own towards
# flow-ingress (SE-91). The directory exists either way, so the mount of the
# bridge finds it.
mkdir -p "$PKI/provider-link"
LINK_PROVIDER=$(printf '%s' "${FLOW_LINK_ADDON:-}" | tr '[:upper:]' '[:lower:]' | tr -c 'a-z0-9_' '_')
if [ -n "$LINK_PROVIDER" ]; then
    if [ ! -f "$PKI/provider-link/provider-$LINK_PROVIDER.pem" ]; then
        issue provider-link provider "$LINK_PROVIDER"
    fi
    cp "$PKI/provider-link/provider-$LINK_PROVIDER.pem" "$PKI/provider-link/provider-link.pem"
    cp "$PKI/provider-link/provider-$LINK_PROVIDER.key" "$PKI/provider-link/provider-link.key"
    if [ ! -f "$PKI/ingress/secrets/$LINK_PROVIDER.secret" ]; then
        od -An -tx1 -N32 /dev/urandom | tr -d ' \n' > "$PKI/ingress/secrets/$LINK_PROVIDER.secret"
    fi
    cp "$PKI/ingress/secrets/$LINK_PROVIDER.secret" "$PKI/provider-link/signing.secret"
    chmod 0600 "$PKI/ingress/secrets/$LINK_PROVIDER.secret" "$PKI/provider-link/signing.secret"
fi
for role in provider worker service; do
    cp "$CA/$role-ca.pem" "$PKI/provider-link/$role-ca.pem"
done
cp "$CA/revoked.txt" "$PKI/provider-link/revoked.txt"
chown -R 10001:10001 "$PKI/provider-link"

# Each service sees only its own directory; CA certificates are public.
for dir in control api ingress worker poller provider-files provider-schedule provider-http provider-soap provider-sql provider-mail provider-docs provider-webhook; do
    for role in provider worker service; do
        cp "$CA/$role-ca.pem" "$PKI/$dir/$role-ca.pem"
    done
    cp "$CA/revoked.txt" "$PKI/$dir/revoked.txt"
done
# Public trust bundle of the API for the command line on the host.
cat "$CA/service-ca.pem" "$CA/root-ca.pem" > "$PKI/api/api-ca.pem"
# The relay for other modules (ADR 0127) verifies flow-api with the same
# bundle; its directory holds no key.
mkdir -p "$PKI/relay"
cp "$PKI/api/api-ca.pem" "$PKI/relay/api-ca.pem"
chown -R 10001:10001 "$PKI/relay"
chmod 0500 "$PKI/relay"
chmod 0444 "$PKI/relay/api-ca.pem"
# The public keys of flow-console (flow-api) and flow-engine (flow-control)
# for the core's realm sync; a refusal leaves that client without a registered
# key (no sign-in to the console, or no delegation and no run as a person),
# Flow itself starts.
if [ -d /client-keys ]; then
    write_client_jwks "$PKI/api/flow-console-jwks.json" /client-keys/flow-console.jwks.json || echo "pki-init: the public key of flow-console is not handed over" >&2
    write_client_jwks "$PKI/keys/idp-client-jwks.json" /client-keys/flow-engine.jwks.json || echo "pki-init: the public key of flow-engine is not handed over" >&2
fi
rm -f "$PKI/control/api.pem" "$PKI/control/api.key" "$PKI/control/api-ca.pem"
for key in proof.key context.pem idp-client.pem artifact.key governance.pem pseudonym.key \
    export.pem; do
    cp "$PKI/keys/$key" "$PKI/control/$key"
done
rm -f "$PKI/control/token.pem"
# Public keys (ADR 0056): the IdP client key for the realm setup on the host,
# the context assertion key for the providers that verify it.
cp "$PKI/keys/context-jwks.json" "$PKI/provider-link/context-jwks.json"
chown 10001:10001 "$PKI/provider-link/context-jwks.json"
cp "$PKI/keys/idp-client-jwks.json" "$PKI/control/idp-client-jwks.json"
# The public half of the console's key, for the realm setup outside the stack
# (flow-idp setup reads flow-control's directory); the private key stays with
# flow-api.
cp "$PKI/api/flow-console-jwks.json" "$PKI/control/flow-console-jwks.json"
# Own IdP key of each service identity (ADR 0057): never shared with the
# client key of flow-control or with another identity.
for identity in ${FLOW_SERVICE_IDENTITIES:-}; do
    flow-pki idp-identity "$identity" --out "$PKI/keys/idp-identities" >/dev/null
done
mkdir -p "$PKI/control/idp-identities" "$PKI/keys/idp-identities"
find "$PKI/keys/idp-identities" -type f -exec cp {} "$PKI/control/idp-identities/" \;
# Key of the service account svc-flow-notify (ADR 0153): the core keeps it
# and registers it; copied on every start, so a rotation by the core takes
# effect with the next start. Kept apart from the service identities, so no
# workflow runs as this account; without a key file no copy is left.
flow-pki idp-account svc-flow-notify --from /notify-account/private-key.pem \
    --out "$PKI/control/idp-notify" >/dev/null
mkdir -p "$PKI/control/idp-notify"
# Key of the service account svc-flow-knowledge (ADR 0197): the core keeps
# and registers it as well. Copied to the identities of workflows on every
# start, after the keys Flow makes itself, so a workflow may run as this
# account and a rotation by the core takes effect with the next start;
# without a key file no copy is left and such a run gets no token.
flow-pki idp-account svc-flow-knowledge --from /knowledge-account/private-key.pem \
    --out "$PKI/control/idp-identities" >/dev/null
# Key of the service account svc-flow-mail (ADR 0239), copied the same way.
flow-pki idp-account svc-flow-mail --from /mail-account/private-key.pem \
    --out "$PKI/control/idp-identities" >/dev/null
# The audit client certificate of papaia-flow, copied on every start, so a
# certificate the core issues or replaces takes effect with the next start.
# Without it Flow starts all the same and keeps its audit rows in the outbox.
if ! copy_audit_client /audit-client "$PKI/control/audit" 10001:10001; then
    echo "flow pki: no audit client certificate of papaia-flow; the audit rows wait" \
        "in the outbox (papaia-ctl audit cert papaia-flow)" >&2
fi
# Own IdP key of the directory reconciliation (ADR 0061): kept apart from the
# service identities, so no workflow can run as this client.
if [ ! -f "$PKI/keys/idp-directory/flow-directory.pem" ]; then
    flow-pki idp-identity flow-directory --out "$PKI/keys/idp-directory" >/dev/null
fi
mkdir -p "$PKI/control/idp-directory"
cp "$PKI/keys/idp-directory/"* "$PKI/control/idp-directory/"
cp "$PKI/keys/artifact.key" "$PKI/ingress/artifact.key"
# Master keys of the secret store (ADR 0051): one file per kid, flow-control only.
mkdir -p "$PKI/control/secret-keys"
if [ ! -f "$PKI/control/secret-keys/k1.key" ]; then
    cp "$PKI/keys/secret-master-1.key" "$PKI/control/secret-keys/k1.key"
fi
# The active master key (FLOW_SECRET_ACTIVE_KID, docs/operations/connections.md):
# a kid that has no key file yet gets 32 random bytes once; an existing file
# is never replaced, and no key file is removed here.
kid="${FLOW_SECRET_ACTIVE_KID:-k1}"
if ! printf '%s' "$kid" | grep -Eq '^[a-z0-9][a-z0-9-]{0,31}$'; then
    echo "flow pki: FLOW_SECRET_ACTIVE_KID is not a key id" >&2
    exit 1
fi
if [ ! -f "$PKI/control/secret-keys/$kid.key" ]; then
    (umask 077 && head -c 32 /dev/urandom > "$PKI/control/secret-keys/$kid.key.new")
    mv "$PKI/control/secret-keys/$kid.key.new" "$PKI/control/secret-keys/$kid.key"
fi
# Passwords of the restricted database roles (OP-07, ADR 0044): flow-control
# provisions the roles with them; each role signs in with its own file.
put_secret PAPAIA_FLOW_INGRESS_DB_PASSWORD "$PKI/control/ingress-db.password" 10001:10001
put_secret PAPAIA_FLOW_API_DB_PASSWORD "$PKI/control/api-db.password" 10001:10001
put_secret PAPAIA_FLOW_DB_PASSWORD "$PKI/control/db.password" 10001:10001
put_secret PAPAIA_FLOW_API_DB_PASSWORD "$PKI/api/db.password" 10001:10001
put_secret PAPAIA_FLOW_INGRESS_DB_PASSWORD "$PKI/ingress/db.password" 10001:10001
# Client secret of flow-control at the connection registry (ADR 0108); none
# while the registry is not used.
put_secret PAPAIA_FLOW_CONNECT_CLIENT_SECRET "$PKI/control/connect-client.secret" \
    10001:10001 optional
# Flow's own key for the model gateway (M-02, ADR 0155), which the core
# writes into the .env at addon start: flow-worker only, never the master key;
# replaced on every start, so a key the core renews takes effect.
put_secret PAPAIA_MODEL_KEY "$PKI/worker/flow-llm.key" 10001:10001
# Signing secrets of add-on events (ADR 0204), which the core writes into the
# .env (events.receive.secrets_env): flow-control only, replaced on every
# start; none while no add-on sends events.
put_secret FLOW_EVENT_SECRETS "$PKI/control/event-secrets" 10001:10001 optional
# Secret of Flow at the OTLP collector (ADR 0237): the services that send spans
# only, replaced on every start. Without a secret the file is empty and says
# that the collector asks for none.
put_secret PAPAIA_FLOW_OTLP_SECRET "$PKI/control/otlp.secret" 10001:10001 optional
put_secret PAPAIA_FLOW_OTLP_SECRET "$PKI/worker/otlp.secret" 10001:10001 optional
# Providers send no spans (ADR 0240); an earlier build gave them the secret too.
for dir in provider-files provider-http provider-mail provider-docs provider-soap provider-sql provider-link; do
    rm -f "$PKI/$dir/otlp.secret"
done
for dir in control worker; do
    if [ ! -e "$PKI/$dir/otlp.secret" ]; then
        (umask 077 && : > "$PKI/$dir/otlp.secret")
        chown 10001:10001 "$PKI/$dir/otlp.secret"
    fi
done
# Secret of Flow for ratings of results (ADR 0245): flow-control only, replaced
# on every start. An empty file says that there is no receiver of them.
put_secret PAPAIA_FLOW_RATINGS_SECRET "$PKI/control/ratings.secret" 10001:10001 optional
if [ ! -e "$PKI/control/ratings.secret" ]; then
    (umask 077 && : > "$PKI/control/ratings.secret")
    chown 10001:10001 "$PKI/control/ratings.secret"
fi
# The database server reads the owner password at its initialisation only,
# as uid 999 of the image.
put_secret PAPAIA_FLOW_DB_PASSWORD "$PKI/db/password" 999:999
chown 999:999 "$PKI/db"
chmod 0500 "$PKI/db"
chown -R 10001:10001 "$PKI/control" "$PKI/api" "$PKI/ingress" "$PKI/worker" "$PKI/poller" \
    "$PKI/provider-files" "$PKI/provider-schedule" "$PKI/provider-http" "$PKI/provider-mail" "$PKI/provider-docs" \
    "$PKI/provider-soap" "$PKI/provider-sql" "$PKI/provider-webhook"
find "$PKI/control/idp-identities" -name '*.pem' -exec chmod 0600 {} \;
chmod 0600 "$PKI/api/flow-console.pem"
find "$PKI/control/idp-notify" -name '*.pem' -exec chmod 0600 {} \;
chmod 0600 "$PKI"/*/*.key "$PKI/control/secret-keys/"*.key "$PKI/control/context.pem" "$PKI/control/idp-client.pem" "$PKI/control/governance.pem" "$PKI/control/export.pem" "$PKI/control/ingress-db.password" \
    "$PKI/control/api-db.password" \
    "$PKI/ingress/secrets/schedule.secret" "$PKI/provider-schedule/signing.secret" \
    "$PKI/ingress/secrets/http.secret" "$PKI/provider-http/signing.secret" \
    "$PKI/ingress/secrets/mail.secret" "$PKI/provider-mail/signing.secret" \
    "$PKI/ingress/secrets/docs.secret" "$PKI/provider-docs/signing.secret" \
    "$PKI/ingress/secrets/soap.secret" "$PKI/provider-soap/signing.secret" \
    "$PKI/ingress/secrets/sql.secret" "$PKI/provider-sql/signing.secret" \
    "$PKI/ingress/secrets/webhook.secret" "$PKI/provider-webhook/signing.secret"
# Scrape tokens of /metrics (ADR 0081, ADR 0098): one per process and
# shipped provider host, created once; each holds its own, flow-prometheus
# all of them.
mkdir -p "$PKI/prometheus"
for dir in control api ingress worker poller provider-files provider-schedule provider-mail provider-docs provider-http provider-soap provider-sql; do
    if [ ! -s "$PKI/$dir/metrics.token" ]; then
        od -An -tx1 -N32 /dev/urandom | tr -d ' \n' > "$PKI/$dir/metrics.token"
    fi
    cp "$PKI/$dir/metrics.token" "$PKI/prometheus/metrics-$dir.token"
    chown 10001:10001 "$PKI/$dir/metrics.token"
    chmod 0600 "$PKI/$dir/metrics.token"
done
chown -R 10001:10001 "$PKI/prometheus"
chmod 0700 "$PKI/prometheus"
chmod 0600 "$PKI/prometheus/"*.token
# TSDB of flow-prometheus.
if [ -d /prometheus ]; then
    chown 10001:10001 /prometheus
    chmod 0700 /prometheus
fi
# The file share of provider-files belongs to the provider's user.
if [ -d /files ]; then
    chown 10001:10001 /files
fi
# Export of the governance chain (OP-73) and block protocol (SE-66): flow-control only.
for dir in /siem /block; do
    if [ -d "$dir" ]; then
        chown 10001:10001 "$dir"
        chmod 0700 "$dir"
    fi
done
# Egress targets (T-06): written by flow-control, readable by flow-egress.
if [ -d /egress ]; then
    chown 10001:10001 /egress
    chmod 0755 /egress
fi
# What flow-control reports to the action doctor: no person, no address.
if [ -d /status ]; then
    chown 10001:10001 /status
    chmod 0755 /status
fi
# Outbox of the federated governance events (ADR 0085, ADR 0099): written by
# flow-control only; a receiver reads it with group 10001.
if [ -d /federation ]; then
    dir=/federation
    chown 10001:10001 "$dir"
    chmod 0750 "$dir"
fi
# Erasure journal and delegation key in the stack (ADR 0160, ADR 0182). The
# journal service flow-lifecycle runs as the account that owns the core's
# configuration (FLOW_JOURNAL_UID, the UID of the core's .env), in the group
# of the Flow services: only that account can write the journal file the core
# binds into it. It gets the installation key erasure-hmac of the core (the
# copy is replaced on every start), the owner password of the database and
# the CA bundle of the suite PKI, and owns the local copy of the journal and
# the folder of its socket, which the group may enter but not write. No other
# Flow service gets the key. The delegation key belongs to uid 10001 alone;
# it is made once, and post-restore replaces it after a restore.
JOURNAL_UID="${FLOW_JOURNAL_UID:-1000}"
case "$JOURNAL_UID" in
    '' | *[!0-9]*) echo "flow pki: FLOW_JOURNAL_UID must be a number" >&2; exit 1 ;;
esac
JOURNAL_OWNER="$JOURNAL_UID:10001"
rm -f "$PKI/control/erasure-hmac"
if [ -f /erasure-hmac ]; then
    # flow-lifecycle gets this key, the owner password of the database and
    # the CA bundle alone: no master key of the secret store, IdP key, other
    # password or signing key.
    mkdir -p "$PKI/lifecycle"
    cp /erasure-hmac "$PKI/lifecycle/erasure-hmac"
    put_secret PAPAIA_FLOW_DB_PASSWORD "$PKI/lifecycle/db.password" "$JOURNAL_OWNER"
    if [ -f /suite-control/ca.crt ]; then
        cp /suite-control/ca.crt "$PKI/lifecycle/ca.crt"
    else
        rm -f "$PKI/lifecycle/ca.crt"
    fi
    chown -R "$JOURNAL_OWNER" "$PKI/lifecycle"
    chmod 0700 "$PKI/lifecycle"
    chmod 0600 "$PKI/lifecycle/erasure-hmac"
    if [ -f "$PKI/lifecycle/ca.crt" ]; then
        chmod 0644 "$PKI/lifecycle/ca.crt"
    fi
fi
# flow-post-restore (the second action of a restore) gets the owner password
# of the database alone.
put_secret PAPAIA_FLOW_DB_PASSWORD "$PKI/restore/db.password" 10001:10001
chown -R 10001:10001 "$PKI/restore"
chmod 0700 "$PKI/restore"
if [ -d /erasure ]; then
    chown -R "$JOURNAL_OWNER" /erasure
    chmod 0700 /erasure
fi
if [ -d /journal ]; then
    # The socket is left alone: flow-lifecycle replaces a stale one when it
    # starts, and removing it here broke a running flow-lifecycle whenever
    # this init ran again on a later start.
    chown "$JOURNAL_OWNER" /journal
    chmod 0750 /journal
fi
if [ -d /delegation ]; then
    if [ ! -s /delegation/delegation.key ]; then
        (umask 077 && od -An -tx1 -N32 /dev/urandom | tr -d ' \n' > /delegation/delegation.key)
    fi
    chown -R 10001:10001 /delegation
    chmod 0700 /delegation
    chmod 0600 /delegation/delegation.key
fi
# Public key of those events for the receiver, handed over out of band: the
# action federation-key prints it and sees no private key.
mkdir -p "$PKI/public"
flow-federation public-key "$PKI/keys/governance.pem" > "$PKI/public/governance-event-key.pem"
chmod 0755 "$PKI/public"
chmod 0644 "$PKI/public/governance-event-key.pem"
# The directory of the action smoke (FLOW-088), which runs as uid 10002 and
# mounts it read-only: the trust bundle of flow-api, the public half of the
# anchor key and the database password for the check of the chain, read in a
# read-only session. No other service mounts it; no private key lies here.
mkdir -p "$PKI/smoke"
cp "$PKI/api/api-ca.pem" "$PKI/smoke/api-ca.pem"
cp "$PKI/public/governance-event-key.pem" "$PKI/smoke/governance.pub"
put_secret PAPAIA_FLOW_DB_PASSWORD "$PKI/smoke/db.password" 10002:10002
chown -R 10002:10002 "$PKI/smoke"
chmod 0444 "$PKI/smoke/api-ca.pem" "$PKI/smoke/governance.pub"
chmod 0500 "$PKI/smoke"
echo "flow pki ready"
