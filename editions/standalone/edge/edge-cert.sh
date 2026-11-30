#!/bin/sh
# Puts the certificate the edge serves in force (flowctl edge-reload).
#
# With tls.crt and tls.key of the operator in /operator the pair is copied,
# read once by the server of the edge (a pair that does not load or does not
# belong together fails here) and only then handed over. Without both files
# the certificate of the Flow CA is in force again. Runs as a one-shot
# without a network; the edge reads the pair when it is told to reload.
set -eu

EDGE=/pki/edge
ACTIVE="$EDGE/active"
NEW="$EDGE/candidate"

if [ -f /operator/tls.crt ] && [ -f /operator/tls.key ]; then
    source=operator
    crt=/operator/tls.crt
    key=/operator/tls.key
elif [ ! -e /operator/tls.crt ] && [ ! -e /operator/tls.key ]; then
    source=own
    crt="$EDGE/tls.crt"
    key="$EDGE/tls.key"
else
    echo "edge certificate: tls.crt and tls.key belong together" >&2
    exit 1
fi

rm -rf "$NEW"
mkdir "$NEW"
cp "$crt" "$NEW/tls.crt"
cp "$key" "$NEW/tls.key"
printf '%s' "$source" > "$NEW/source"
{
    echo "pid /tmp/check.pid;"
    echo "error_log stderr warn;"
    echo "events {}"
    echo "http {"
    echo "    access_log off;"
    # The file system is read-only: every scratch path of the server in /tmp.
    for area in client_body proxy fastcgi uwsgi scgi; do
        echo "    ${area}_temp_path /tmp/check-$area;"
    done
    echo "    server {"
    echo "        listen 127.0.0.1:8443 ssl;"
    echo "        ssl_protocols TLSv1.2 TLSv1.3;"
    echo "        ssl_certificate $NEW/tls.crt;"
    echo "        ssl_certificate_key $NEW/tls.key;"
    echo "    }"
    echo "}"
} > /tmp/check.conf
if ! nginx -t -q -c /tmp/check.conf; then
    rm -rf "$NEW"
    echo "edge certificate: the pair does not load; the certificate in force stays" >&2
    exit 1
fi
chown -R 101:101 "$NEW"
chmod 0400 "$NEW/tls.key"
chmod 0444 "$NEW/tls.crt" "$NEW/source"
mkdir -p "$ACTIVE"
for name in tls.key tls.crt source; do
    mv -f "$NEW/$name" "$ACTIVE/$name"
done
rmdir "$NEW"
chown 101:101 "$ACTIVE"
chmod 0500 "$ACTIVE"
echo "edge certificate in force: $source"
