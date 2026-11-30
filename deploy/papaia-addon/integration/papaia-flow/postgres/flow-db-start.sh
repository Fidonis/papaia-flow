#!/bin/sh
# Starts PostgreSQL of the add-on. Without the suite PKI (FLOW_DB_TLS empty)
# it runs the image's entrypoint unchanged. With it (ADR 0128) the server
# speaks TLS 1.3 with the certificate of <PAPAIA_PKI_DIR>/papaia-flow/flow-db,
# accepts network connections over TLS only (pg_hba-tls.conf) and reloads the
# files when the producer raises `generation`.
set -eu

TLS=/etc/papaia-flow/tls
INTERVAL="${FLOW_DB_TLS_WATCH_S:-30}"

if [ -z "${FLOW_DB_TLS:-}" ]; then
    exec docker-entrypoint.sh postgres
fi

for f in ca.crt tls.crt tls.key generation; do
    if [ ! -r "$TLS/$f" ]; then
        echo "flow-db: $TLS/$f missing or unreadable; the suite PKI is incomplete" >&2
        exit 1
    fi
done

# Reload on a new generation: PostgreSQL rereads certificate, key and CA on
# a reload, so open connections stay and new ones get the new files.
watch_generation() {
    seen=$(cat "$TLS/generation")
    while sleep "$INTERVAL"; do
        now=$(cat "$TLS/generation" 2>/dev/null || echo "$seen")
        if [ "$now" != "$seen" ]; then
            echo "flow-db: suite PKI generation $seen -> $now; reloading" >&2
            gosu postgres pg_ctl reload -D "$PGDATA" >/dev/null 2>&1 || true
            seen="$now"
        fi
    done
}
watch_generation &

exec docker-entrypoint.sh postgres \
    -c ssl=on \
    -c ssl_min_protocol_version=TLSv1.3 \
    -c "ssl_cert_file=$TLS/tls.crt" \
    -c "ssl_key_file=$TLS/tls.key" \
    -c "ssl_ca_file=$TLS/ca.crt" \
    -c hba_file=/etc/papaia-flow/postgres/pg_hba-tls.conf
