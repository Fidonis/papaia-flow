#!/bin/bash
# Builds the server of the identity provider for PostgreSQL and the path /idp
# into the volume mounted at /home/flow-idp, once per version of the image.
# flow-idp then starts it with --optimized from a read-only file system.
set -eu

SOURCE=/opt/keycloak
TARGET=/home/flow-idp/server

if [ -f "$TARGET/.built" ] && [ "$(cat "$SOURCE/version.txt")" = "$(cat "$TARGET/.built")" ]; then
    echo "identity provider already built"
    exit 0
fi
rm -rf "$TARGET" "$TARGET.new"
mkdir -p "$TARGET.new"
cp -R "$SOURCE/." "$TARGET.new/"
"$TARGET.new/bin/kc.sh" build --db=postgres --health-enabled=true --http-relative-path=/idp
rm -rf "$TARGET.new/data"
mkdir "$TARGET.new/data"
cp "$SOURCE/version.txt" "$TARGET.new/.built"
mv "$TARGET.new" "$TARGET"
echo "identity provider built"
