#!/bin/sh
# Creates the Flow CA, the certificates and the service keys of the
# standalone delivery once. Runs in the flow-pki-init container without a
# network; everything is written to the volume mounted at /pki and never
# leaves it. Each service mounts only its own directory.
set -eu

PKI=/pki
CA="$PKI/ca"

issue() { # dir kind args...
    out="$PKI/$1"
    shift
    flow-pki issue "$@" --dir "$CA" --out "$out" >/dev/null
}

random_secret() { # file
    if [ ! -s "$1" ]; then
        od -An -tx1 -N32 /dev/urandom | tr -d ' \n' > "$1"
    fi
}

# Secrets of the installation (FLO-53-A1): flowctl keeps them in one file
# (KEY=value lines, mode 0600), mounted read-only into this container only.
# Each secret is written as a file into the directory of the one service that
# needs it, readable by that service's user only; no container gets a secret
# as an environment value.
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
        echo "flow pki: $1 is missing in the secrets file" >&2
        exit 1
    fi
    mkdir -p "$(dirname "$2")"
    (umask 077 && printf '%s' "$value" > "$2.new")
    chown "$3" "$2.new"
    chmod 0400 "$2.new"
    mv -f "$2.new" "$2"
}

if [ ! -f "$CA/root-ca.pem" ]; then
    flow-pki init "$CA"
fi
[ -f "$PKI/control/server-flow-control.pem" ] || issue control server flow-control
[ -f "$PKI/ingress/server-flow-ingress.pem" ] || issue ingress server flow-ingress
[ -f "$PKI/ingress/client-ingress.pem" ] || issue ingress client ingress
[ -f "$PKI/worker/worker-default-w1.pem" ] || issue worker worker default w1
[ -f "$PKI/poller/worker-poller-p1.pem" ] || issue poller worker poller p1
[ -f "$PKI/provider-files/provider-files.pem" ] || issue provider-files provider files
[ -f "$PKI/provider-schedule/provider-schedule.pem" ] || issue provider-schedule provider schedule
[ -f "$PKI/provider-mail/provider-mail.pem" ] || issue provider-mail provider mail
[ -f "$PKI/provider-docs/provider-docs.pem" ] || issue provider-docs provider docs
[ -f "$PKI/provider-webhook/provider-webhook.pem" ] || issue provider-webhook provider webhook
[ -f "$PKI/provider-http/provider-http.pem" ] || issue provider-http provider http
[ -f "$PKI/provider-soap/provider-soap.pem" ] || issue provider-soap provider soap
[ -f "$PKI/provider-sql/provider-sql.pem" ] || issue provider-sql provider sql
[ -f "$PKI/api/server-flow-api.pem" ] || issue api server flow-api
[ -f "$PKI/api/client-api.pem" ] || issue api client api
# Client key of the console (ADR 0147): flow-api signs persons in as
# flow-console with private_key_jwt; made once, kept in flow-api's directory.
flow-pki idp-identity flow-console --out "$PKI/api" >/dev/null

# The identity provider under its name inside the delivery, and the TLS edge
# under the public name of the installation and its name inside. Both come
# from the service CA of Flow; the operator trusts its root (handbook).
if [ ! -f "$PKI/idp/tls.crt" ]; then
    issue idp server flow-idp
    mv "$PKI/idp/server-flow-idp.pem" "$PKI/idp/tls.crt"
    mv "$PKI/idp/server-flow-idp.key" "$PKI/idp/tls.key"
fi
# The names of the edge: the public host and, when set, the host name of the
# webhook receiver (ADR 0200); a change of either issues it anew.
EDGE_NAMES="${FLOW_PUBLIC_HOST:?}${FLOW_HOOK_HOST:+ $FLOW_HOOK_HOST}"
if [ ! -f "$PKI/edge/tls.crt" ] || [ "$(cat "$PKI/edge/host" 2>/dev/null)" != "$EDGE_NAMES" ]; then
    rm -rf "$PKI/edge.new"
    # shellcheck disable=SC2086 # one or two names, none with a space
    issue edge.new server $EDGE_NAMES flow-edge
    mkdir -p "$PKI/edge"
    # The leaf with the service CA, so a client that trusts the root alone
    # can build the chain.
    cat "$PKI/edge.new/server-$FLOW_PUBLIC_HOST.pem" "$CA/service-ca.pem" > "$PKI/edge/tls.crt"
    mv "$PKI/edge.new/server-$FLOW_PUBLIC_HOST.key" "$PKI/edge/tls.key"
    printf '%s' "$EDGE_NAMES" > "$PKI/edge/host"
    rm -rf "$PKI/edge.new"
fi
# The pair the edge serves. A pair of the operator (flowctl edge-reload)
# stays in force; the own one follows the certificate above.
if [ "$(cat "$PKI/edge/active/source" 2>/dev/null)" != operator ]; then
    mkdir -p "$PKI/edge/active"
    cp "$PKI/edge/tls.crt" "$PKI/edge/active/tls.crt.new"
    cp "$PKI/edge/tls.key" "$PKI/edge/active/tls.key.new"
    mv -f "$PKI/edge/active/tls.key.new" "$PKI/edge/active/tls.key"
    mv -f "$PKI/edge/active/tls.crt.new" "$PKI/edge/active/tls.crt"
    printf 'own' > "$PKI/edge/active/source"
fi
# What the edge verifies its upstreams with, and what the operator hands to
# browsers and callers: public certificates only.
cat "$CA/service-ca.pem" "$CA/root-ca.pem" > "$PKI/edge/upstream-ca.pem"
cp "$CA/root-ca.pem" "$PKI/edge/root-ca.pem"

# Shared v1 signing secret of the schedule provider (SE-91): flow-ingress
# verifies, the provider signs.
mkdir -p "$PKI/ingress/secrets"
random_secret "$PKI/ingress/secrets/schedule.secret"
cp "$PKI/ingress/secrets/schedule.secret" "$PKI/provider-schedule/signing.secret"
# The mail provider redeems the passwords of its connections at flow-ingress.
random_secret "$PKI/ingress/secrets/mail.secret"
cp "$PKI/ingress/secrets/mail.secret" "$PKI/provider-mail/signing.secret"
# The files provider hands read files to flow-ingress as artifacts.
random_secret "$PKI/ingress/secrets/files.secret"
cp "$PKI/ingress/secrets/files.secret" "$PKI/provider-files/signing.secret"
# The docs provider fetches input artifacts at flow-ingress.
random_secret "$PKI/ingress/secrets/docs.secret"
cp "$PKI/ingress/secrets/docs.secret" "$PKI/provider-docs/signing.secret"
# The http provider redeems the secrets of its connections at flow-ingress.
random_secret "$PKI/ingress/secrets/http.secret"
cp "$PKI/ingress/secrets/http.secret" "$PKI/provider-http/signing.secret"
# The soap provider redeems the secrets of its connections at flow-ingress.
random_secret "$PKI/ingress/secrets/soap.secret"
cp "$PKI/ingress/secrets/soap.secret" "$PKI/provider-soap/signing.secret"
# The sql provider redeems the passwords of its connections and uploads
# exports of rows at flow-ingress.
random_secret "$PKI/ingress/secrets/sql.secret"
cp "$PKI/ingress/secrets/sql.secret" "$PKI/provider-sql/signing.secret"
# The webhook receiver delivers events to flow-ingress and redeems the
# secrets of its hooks there.
random_secret "$PKI/ingress/secrets/webhook.secret"
cp "$PKI/ingress/secrets/webhook.secret" "$PKI/provider-webhook/signing.secret"

flow-pki keys "$PKI/keys" >/dev/null

# Each service sees only its own directory; CA certificates are public.
for dir in control api ingress worker poller provider-files provider-schedule provider-mail provider-docs provider-http provider-soap provider-sql provider-webhook; do
    for role in provider worker service; do
        cp "$CA/$role-ca.pem" "$PKI/$dir/$role-ca.pem"
    done
    cp "$CA/revoked.txt" "$PKI/$dir/revoked.txt"
    # Trust towards flow-api, flow-idp and flow-edge.
    cat "$CA/service-ca.pem" "$CA/root-ca.pem" > "$PKI/$dir/trust.pem"
done
for key in proof.key context.pem idp-client.pem artifact.key governance.pem pseudonym.key \
    export.pem; do
    cp "$PKI/keys/$key" "$PKI/control/$key"
done
# Public keys (ADR 0056): the client key of flow-control for the realm setup.
cp "$PKI/keys/idp-client-jwks.json" "$PKI/control/idp-client-jwks.json"
# The public half of the console's key, for the realm setup (flow-idp-setup
# reads flow-control's directory); the private key stays with flow-api.
cp "$PKI/api/flow-console-jwks.json" "$PKI/control/flow-console-jwks.json"
# Own key of each service identity at the identity provider (ADR 0057).
for identity in ${FLOW_SERVICE_IDENTITIES:-}; do
    flow-pki idp-identity "$identity" --out "$PKI/keys/idp-identities" >/dev/null
done
mkdir -p "$PKI/control/idp-identities" "$PKI/keys/idp-identities"
find "$PKI/keys/idp-identities" -type f -exec cp {} "$PKI/control/idp-identities/" \;
# Own key of the directory reconciliation (ADR 0061).
if [ ! -f "$PKI/keys/idp-directory/flow-directory.pem" ]; then
    flow-pki idp-identity flow-directory --out "$PKI/keys/idp-directory" >/dev/null
fi
mkdir -p "$PKI/control/idp-directory"
cp "$PKI/keys/idp-directory/"* "$PKI/control/idp-directory/"
cp "$PKI/keys/artifact.key" "$PKI/ingress/artifact.key"
# Master key of the secret store (ADR 0051): flow-control only.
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
# provisions the roles with them; each role signs in with its own.
put_secret FLOW_INGRESS_DB_PASSWORD "$PKI/control/ingress-db.password" 10001:10001
put_secret FLOW_API_DB_PASSWORD "$PKI/control/api-db.password" 10001:10001
put_secret FLOW_DB_PASSWORD "$PKI/control/db.password" 10001:10001
put_secret FLOW_API_DB_PASSWORD "$PKI/api/db.password" 10001:10001
put_secret FLOW_INGRESS_DB_PASSWORD "$PKI/ingress/db.password" 10001:10001
# The database server (initialisation only, uid 999 of the image) and the
# set-up of the identity provider's role and database (flow-db-init, uid 999):
# the owner password as a password file of the client, and the new role's.
put_secret FLOW_DB_PASSWORD "$PKI/db/password" 999:999
mkdir -p "$PKI/db-init"
db_password="$(secret_value FLOW_DB_PASSWORD | sed 's/[\\:]/\\&/g')"
(umask 077 && printf 'flow-db:5432:flow:flow_owner:%s\n' "$db_password" > "$PKI/db-init/pgpass.new")
chown 999:999 "$PKI/db-init/pgpass.new"
chmod 0400 "$PKI/db-init/pgpass.new"
mv -f "$PKI/db-init/pgpass.new" "$PKI/db-init/pgpass"
put_secret FLOW_IDP_DB_PASSWORD "$PKI/db-init/idp-db.password" 999:999
# The identity provider (uid 1000): its database password and the password of
# its first administrator; the realm setup (flow-idp-setup) signs in with the
# latter and sets the first password of the administrator of Flow.
put_secret FLOW_IDP_DB_PASSWORD "$PKI/idp-secrets/db.password" 1000:0
put_secret FLOW_IDP_ADMIN_PASSWORD "$PKI/idp-secrets/admin.password" 1000:0
put_secret FLOW_IDP_ADMIN_PASSWORD "$PKI/setup/idp-admin.password" 10001:10001
put_secret FLOW_ADMIN_INITIAL_PASSWORD "$PKI/setup/admin-initial.password" 10001:10001 optional
# The action of a restore (flow-lifecycle) signs in as the owner.
put_secret FLOW_DB_PASSWORD "$PKI/lifecycle/db.password" 10001:10001
chown 999:999 "$PKI/db" "$PKI/db-init"
chown 1000:0 "$PKI/idp-secrets"
chown 10001:10001 "$PKI/setup" "$PKI/lifecycle"
chmod 0500 "$PKI/db" "$PKI/db-init" "$PKI/idp-secrets" "$PKI/setup" "$PKI/lifecycle"

# Key and CA file of the model gateway (flowctl model-gateway), for
# flow-worker only. Without an address both go; with one, a key of
# secrets/model-gateway replaces the copy here, and without such a key (a
# restored installation) the copy of the backup stays.
if [ -z "${FLOW_LLM_GATEWAY_URL:-}" ]; then
    rm -f "$PKI/worker/model-gateway.key" "$PKI/worker/model-gateway-ca.pem"
elif [ -s /model-gateway/key ]; then
    cp /model-gateway/key "$PKI/worker/model-gateway.key"
    if [ -s /model-gateway/ca.pem ]; then
        cp /model-gateway/ca.pem "$PKI/worker/model-gateway-ca.pem"
    else
        rm -f "$PKI/worker/model-gateway-ca.pem"
    fi
fi

chown -R 10001:10001 "$PKI/control" "$PKI/api" "$PKI/ingress" "$PKI/worker" "$PKI/poller" \
    "$PKI/provider-files" "$PKI/provider-schedule" "$PKI/provider-mail" "$PKI/provider-docs" "$PKI/provider-http" "$PKI/provider-soap" "$PKI/provider-sql" \
    "$PKI/provider-webhook"
find "$PKI/control/idp-identities" -name '*.pem' -exec chmod 0600 {} \;
chmod 0600 "$PKI/api/flow-console.pem"
chmod 0600 "$PKI"/*/*.key "$PKI/control/secret-keys/"*.key "$PKI/control/context.pem" \
    "$PKI/control/idp-client.pem" "$PKI/control/governance.pem" "$PKI/control/export.pem" \
    "$PKI/control/ingress-db.password" "$PKI/control/api-db.password" \
    "$PKI/ingress/secrets/schedule.secret" "$PKI/provider-schedule/signing.secret" \
    "$PKI/ingress/secrets/files.secret" "$PKI/provider-files/signing.secret" \
    "$PKI/ingress/secrets/mail.secret" "$PKI/provider-mail/signing.secret" \
    "$PKI/ingress/secrets/docs.secret" "$PKI/provider-docs/signing.secret" \
    "$PKI/ingress/secrets/http.secret" "$PKI/provider-http/signing.secret" \
    "$PKI/ingress/secrets/soap.secret" "$PKI/provider-soap/signing.secret" \
    "$PKI/ingress/secrets/sql.secret" "$PKI/provider-sql/signing.secret" \
    "$PKI/ingress/secrets/webhook.secret" "$PKI/provider-webhook/signing.secret"
# The identity provider runs as uid 1000, the edge as uid 101.
chown -R 1000:0 "$PKI/idp"
chown -R 101:101 "$PKI/edge"
chmod 0500 "$PKI/idp" "$PKI/edge" "$PKI/edge/active"
chmod 0400 "$PKI/idp/tls.key" "$PKI/edge/tls.key" "$PKI/edge/active/tls.key"
# The CA itself and the key store belong to this container only.
chmod 0700 "$CA" "$PKI/keys"

# The file share of provider-files belongs to the provider's user.
chown 10001:10001 /files
# Export of the governance chain (OP-73) and block protocol (SE-66): flow-control only.
for dir in /siem /block; do
    chown 10001:10001 "$dir"
    chmod 0700 "$dir"
done
# Egress targets (T-06): written by flow-control, readable by flow-egress.
chown 10001:10001 /egress
chmod 0755 /egress
# Outbox of the federated governance events (ADR 0085): flow-control only.
chown 10001:10001 /federation
chmod 0750 /federation
# The delegation key (ADR 0137, ADR 0172): made once, flow-control reads it,
# flowctl restore replaces it; never in a backup.
if [ ! -s /delegation/delegation.key ]; then
    (umask 077 && od -An -tx1 -N32 /dev/urandom | tr -d ' \n' > /delegation/delegation.key)
fi
chown -R 10001:10001 /delegation
chmod 0700 /delegation
chmod 0600 /delegation/delegation.key
# Home of the server the identity provider is built into (flow-idp-init).
chown 1000:0 /idp-home
chmod 0750 /idp-home
echo "flow pki ready"
