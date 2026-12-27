#!/bin/sh
# Creates the Flow CA, the certificates and the service keys of the dev stack
# once (profile "flow"). Runs in the flow-pki-init container; everything is
# written to the volume mounted at /pki and never leaves it.
set -eu

PKI=/pki
# Shipped providers of M4 with a listener for workers (profile flow-<id>).
M4_PROVIDERS="http soap docs sql-pg mail webhook modbus mqtt"
CA="$PKI/ca"

issue() { # dir kind args...
    out="$PKI/$1"
    shift
    flow-pki issue "$@" --dir "$CA" --out "$out" >/dev/null
}

if [ ! -f "$CA/root-ca.pem" ]; then
    flow-pki init "$CA"
    issue control server flow-control
    issue ingress server flow-ingress
    issue worker worker default w1
    issue provider-files provider files
fi
# REST API in flow-api (ADR 0039, 0044): server certificate for the host
# address the dev stack publishes it on, and the service client certificate
# towards the command listener of flow-control.
if [ ! -f "$PKI/api/server-localhost.pem" ]; then
    issue api server localhost 127.0.0.1 flow-api
fi
if [ ! -f "$PKI/api/client-api.pem" ]; then
    issue api client api
fi
# Relay of secret redemptions (ADR 0053): service client certificate of flow-ingress.
if [ ! -f "$PKI/ingress/client-ingress.pem" ]; then
    issue ingress client ingress
fi
# Providers of R3 (M1): the schedule stream bridge and the sql stand-in;
# providers of M4 (one profile each).
for name in schedule sql $M4_PROVIDERS; do
    if [ ! -f "$PKI/provider-$name/provider-$name.pem" ]; then
        issue "provider-$name" provider "$name"
    fi
done
# Shared v1 signing secret of the schedule provider (SE-91): flow-ingress
# verifies, the provider signs. Created once, never leaves the volume.
mkdir -p "$PKI/ingress/secrets"
if [ ! -f "$PKI/ingress/secrets/schedule.secret" ]; then
    od -An -tx1 -N32 /dev/urandom | tr -d ' \n' > "$PKI/ingress/secrets/schedule.secret"
fi
cp "$PKI/ingress/secrets/schedule.secret" "$PKI/provider-schedule/signing.secret"
# Own v1 signing secret of the webhook receiver (SE-91: never shared).
if [ ! -f "$PKI/ingress/secrets/webhook.secret" ]; then
    od -An -tx1 -N32 /dev/urandom | tr -d ' \n' > "$PKI/ingress/secrets/webhook.secret"
fi
cp "$PKI/ingress/secrets/webhook.secret" "$PKI/provider-webhook/signing.secret"
# Own v1 signing secret of the files provider: it hands read files to
# flow-ingress as artifacts (ADR 0096).
if [ ! -f "$PKI/ingress/secrets/files.secret" ]; then
    od -An -tx1 -N32 /dev/urandom | tr -d ' \n' > "$PKI/ingress/secrets/files.secret"
fi
cp "$PKI/ingress/secrets/files.secret" "$PKI/provider-files/signing.secret"
# Own v1 signing secret of the http provider: it redeems the secret
# reference of a signed event at flow-ingress (ADR 0119).
if [ ! -f "$PKI/ingress/secrets/http.secret" ]; then
    od -An -tx1 -N32 /dev/urandom | tr -d ' \n' > "$PKI/ingress/secrets/http.secret"
fi
cp "$PKI/ingress/secrets/http.secret" "$PKI/provider-http/signing.secret"
# Pull poller (ADR 0038): worker certificate of pool "poller".
if [ ! -f "$PKI/poller/worker-poller-p1.pem" ]; then
    issue poller worker poller p1
fi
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
for dir in control api ingress worker poller provider-files provider-schedule provider-sql \
    $(for p in $M4_PROVIDERS; do printf 'provider-%s ' "$p"; done); do
    for role in provider worker service; do
        cp "$CA/$role-ca.pem" "$PKI/$dir/$role-ca.pem"
    done
    cp "$CA/revoked.txt" "$PKI/$dir/revoked.txt"
done
# Public trust bundle of the API for the command line on the host.
cat "$CA/service-ca.pem" "$CA/root-ca.pem" > "$PKI/api/api-ca.pem"
rm -f "$PKI/control/api.pem" "$PKI/control/api.key" "$PKI/control/api-ca.pem"
for key in proof.key context.pem idp-client.pem artifact.key governance.pem pseudonym.key \
    export.pem; do
    cp "$PKI/keys/$key" "$PKI/control/$key"
done
rm -f "$PKI/control/token.pem"
# Public keys (ADR 0056): the IdP client key for the realm setup on the host,
# the context assertion key for the providers that verify it.
cp "$PKI/keys/idp-client-jwks.json" "$PKI/control/idp-client-jwks.json"
# Own IdP key of each service identity (ADR 0057): never shared with the
# client key of flow-control or with another identity.
for identity in ${FLOW_DEV_SERVICE_IDENTITIES:-svc-flow-demo svc-flow-events}; do
    flow-pki idp-identity "$identity" --out "$PKI/keys/idp-identities" >/dev/null
done
mkdir -p "$PKI/control/idp-identities"
cp "$PKI/keys/idp-identities/"* "$PKI/control/idp-identities/"
# Own IdP key of the directory reconciliation (ADR 0061): kept apart from the
# service identities, so no workflow can run as this client.
if [ ! -f "$PKI/keys/idp-directory/flow-directory.pem" ]; then
    flow-pki idp-identity flow-directory --out "$PKI/keys/idp-directory" >/dev/null
fi
mkdir -p "$PKI/control/idp-directory"
cp "$PKI/keys/idp-directory/"* "$PKI/control/idp-directory/"
cp "$PKI/keys/context-jwks.json" "$PKI/provider-sql/context-jwks.json"
cp "$PKI/keys/context-jwks.json" "$PKI/provider-link/context-jwks.json"
chown 10001:10001 "$PKI/provider-link/context-jwks.json"
cp "$PKI/keys/artifact.key" "$PKI/ingress/artifact.key"
# Master keys of the secret store (ADR 0051): one file per kid, flow-control only.
mkdir -p "$PKI/control/secret-keys"
cp "$PKI/keys/secret-master-1.key" "$PKI/control/secret-keys/dev-1.key"
# Password of the ingress database role (OP-07): flow-control provisions the
# role with it; flow-ingress gets it only inside its DSN.
printf '%s' "${FLOW_INGRESS_DB_PASSWORD:?}" > "$PKI/control/ingress-db.password"
# Password of the database role of flow-api (ADR 0044), same way.
printf '%s' "${FLOW_API_DB_PASSWORD:?}" > "$PKI/control/api-db.password"
chown -R 10001:10001 "$PKI/control" "$PKI/api" "$PKI/ingress" "$PKI/worker" "$PKI/poller" \
    "$PKI/provider-files" "$PKI/provider-schedule" "$PKI/provider-sql"
for p in $M4_PROVIDERS; do
    chown -R 10001:10001 "$PKI/provider-$p"
done
chmod 0600 "$PKI"/*/*.key "$PKI/control/secret-keys/"*.key "$PKI/control/idp-identities/"*.pem "$PKI/control/context.pem" "$PKI/control/idp-client.pem" "$PKI/control/governance.pem" "$PKI/control/export.pem" "$PKI/control/ingress-db.password" \
    "$PKI/control/api-db.password" \
    "$PKI/ingress/secrets/schedule.secret" "$PKI/provider-schedule/signing.secret" \
    "$PKI/ingress/secrets/webhook.secret" "$PKI/provider-webhook/signing.secret" \
    "$PKI/ingress/secrets/http.secret" "$PKI/provider-http/signing.secret" \
    "$PKI/ingress/secrets/files.secret" "$PKI/provider-files/signing.secret"
# Scrape tokens of /metrics (ADR 0081, ADR 0098): one per process and
# shipped provider host, created once; each holds its own, flow-prometheus
# all of them.
mkdir -p "$PKI/prometheus"
for dir in control api ingress worker poller provider-files provider-schedule; do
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
if [ -d /standin ]; then
    chown 10001:10001 /standin
fi
# Outbox of the federated governance events (ADR 0085, ADR 0099): written by
# flow-control only; a receiver reads it with group 10001.
if [ -d /federation ]; then
    dir=/federation
    chown 10001:10001 "$dir"
    chmod 0750 "$dir"
fi
# Public key of those events for the receiver, handed over out of band: the
# action federation-key prints it and sees no private key.
mkdir -p "$PKI/public"
flow-federation public-key "$PKI/keys/governance.pem" > "$PKI/public/governance-event-key.pem"
chmod 0755 "$PKI/public"
chmod 0644 "$PKI/public/governance-event-key.pem"
echo "flow pki ready"
