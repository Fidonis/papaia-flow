#!/bin/sh
# Stands in for gosu, which the official entrypoint calls only when it was
# started as root. This image runs as 999:999 (postgres of the Debian image)
# and holds no program that changes the user.
cat >&2 <<'TEXT'
papaia-flow-postgres: refusing to start as root.
This image runs PostgreSQL as user 999:999. Remove the user setting of the
container or set it to 999:999 (Compose: user: "999:999"); the data directory
must belong to that user (chown -R 999:999 <directory>).
TEXT
exit 1
