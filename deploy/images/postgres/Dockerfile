# papaia-flow-postgres: the official PostgreSQL 18 image without its Go helper
# gosu (ADR 0220).
#
#   make image-build     both platforms, as an OCI archive under dist/images
#   docker build -f deploy/images/postgres/Dockerfile --target postgres \
#       --build-arg VERSION=local -t papaia-flow-postgres:local .
#
# Server, entrypoint, /docker-entrypoint-initdb.d, PGDATA and every variable are
# the ones of the official image. It runs as 999:999 from the start: a named
# volume gets that owner from the image, a database of release 0.1.0 has it.
#
# The sort order of text comes from the C library of this base (glibc 2.41), and
# the indexes of existing databases rely on it. Before the base moves to another
# digest, compare `postgres --version` (same major version) and the version of
# libc6 (docs/operations/images.md, "The PostgreSQL image").
FROM postgres:18.7@sha256:5bf055c7e002b432aea71501b03b09c53097f68e4456a87529efb48637fae579 AS postgres
ARG VERSION
LABEL org.opencontainers.image.title="papaia-flow-postgres" \
      org.opencontainers.image.description="PostgreSQL 18 for papaia Flow: the official image without gosu" \
      org.opencontainers.image.vendor="Fidonis GmbH" \
      org.opencontainers.image.source="https://github.com/Fidonis/papaia-flow" \
      org.opencontainers.image.version="${VERSION}" \
      org.opencontainers.image.base.name="docker.io/library/postgres:18.7" \
      org.opencontainers.image.base.digest="sha256:5bf055c7e002b432aea71501b03b09c53097f68e4456a87529efb48637fae579"
# gosu is a Go program built with an old Go release, whose standard library
# carries the findings. The entrypoint calls it only when it starts as root;
# start-as-root.sh takes its place with a clear refusal.
# ssl-cert-snakeoil is the example certificate of Debian: its key is the same in
# every copy of the official image, so no server may use it.
RUN test -n "${VERSION}" \
    && rm /usr/local/bin/gosu /etc/ssl/private/ssl-cert-snakeoil.key /etc/ssl/certs/ssl-cert-snakeoil.pem
COPY --chmod=0755 deploy/images/postgres/start-as-root.sh /usr/local/bin/gosu
COPY --chmod=a=rX LICENSE NOTICE THIRD_PARTY_LICENSES.md /usr/share/doc/papaia-flow/
USER 999:999
