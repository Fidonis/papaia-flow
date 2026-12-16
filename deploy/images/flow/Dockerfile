# papaia Flow services and the conformance tool (WP8, ADR 0036).
#
#   make image-build     both platforms, as an OCI archive under dist/images
#   docker build -f deploy/images/flow/Dockerfile --target services -t papaia-flow:local .
#   docker build -f deploy/images/flow/Dockerfile --target conformance \
#       -t papaia-flow-conformance:local .
#
# Every base is pinned by tag and digest (make check-images). Dependencies come
# from uv.lock only (--frozen); no keys or certificates are baked in: flow-pki
# writes them at run time into a volume.
#
# The build is repeatable: the release build fixes all file times
# (SOURCE_DATE_EPOCH, rewrite-timestamp), so nothing in the image may depend on
# them. Byte code is therefore written as hash-based files, which stay valid
# whatever the file times are and need no write access at run time; the build
# backend is pinned with hashes (build-constraints.txt), and the record uv keeps
# of the source file times is removed.
#
# The console (apps/console, ADR 0147) is built in a stage of its own from its
# lock file; only the built files reach the image, never node or the
# dependencies. flow-api serves them from FLOW_CONSOLE_DIR once its client key
# is set.
FROM ghcr.io/astral-sh/uv:0.11.28@sha256:0f36cb9361a3346885ca3677e3767016687b5a170c1a6b88465ec14aefec90aa AS uv

FROM node:22.23.4-trixie-slim@sha256:be1e2a3dc2c4fd68cdfadad2a696a280e0d2749098bee509230174d72fb768c6 AS console
ENV NODE_ENV=production NPM_CONFIG_UPDATE_NOTIFIER=false
WORKDIR /src/apps/console
# The kit's package, named by path and integrity in the lock file.
COPY vendor/papaia-kit/js/ /src/vendor/papaia-kit/js/
COPY apps/console/package.json apps/console/package-lock.json ./
# Development dependencies too: the build tools are among them.
RUN npm ci --no-audit --no-fund --ignore-scripts --include=dev
COPY apps/console/index.html apps/console/vite.config.ts apps/console/tsconfig.json ./
COPY apps/console/src/ src/
RUN node_modules/.bin/vite build --logLevel warn

FROM python:3.12.16-slim-trixie@sha256:5e2bdb1b0d542d5039cffb8181c65930093949194a65c365dfb1b0fe13a4fa5b AS build
COPY --from=uv /uv /usr/local/bin/uv
ENV UV_PYTHON=/usr/local/bin/python3.12 UV_PYTHON_DOWNLOADS=never UV_LINK_MODE=copy \
    UV_COMPILE_BYTECODE=0 UV_NO_CACHE=1 UV_BUILD_CONSTRAINT=/src/build-constraints.txt
ARG SOURCE_DATE_EPOCH=0
WORKDIR /src
COPY pyproject.toml uv.lock deploy/images/flow/build-constraints.txt ./
COPY packages/ packages/
# The contract package of the platform as a pinned wheel (hash in uv.lock).
COPY vendor/ vendor/
RUN UV_PROJECT_ENVIRONMENT=/opt/flow uv sync --frozen --no-dev --no-editable \
        --package papaia-flow-services \
    && UV_PROJECT_ENVIRONMENT=/opt/conformance uv sync --frozen --no-dev --no-editable \
        --package papaia-flow-sdk \
    && find /opt/flow /opt/conformance -name uv_cache.json -delete \
    && find /opt/flow /opt/conformance -name RECORD -exec sed -i '/uv_cache\.json,/d' {} + \
    && python -m compileall -q -j 1 --invalidation-mode unchecked-hash /opt/flow /opt/conformance

# The base of the final stages: the pinned base with the Debian packages whose
# fix the base digest does not carry yet, each upgraded to exactly the fixed
# version declared under [[package]] in deploy/images/images.toml (make
# check-images holds this step to that list; make image-packages checks the
# built image):
#   libzstd1                 1.5.7+dfsg-1+deb13u1              CVE-2026-124851
#   zlib1g                   1:1.3.dfsg+really1.3.1-1+deb13u1  CVE-2026-85091
#   libssl3t64               3.5.10-1~deb13u1                  CVE-2026-107494, CVE-2026-124709
#   openssl                  3.5.10-1~deb13u1                  CVE-2026-107494, CVE-2026-124709
#   openssl-provider-legacy  3.5.10-1~deb13u1                  CVE-2026-107494, CVE-2026-124709
#   libc6                    2.41-12+deb13u6                   CVE-2026-136270
#   libc-bin                 2.41-12+deb13u6                   CVE-2026-136270
#   passwd                   1:4.17.5-0+deb13u1                CVE-2026-150246
#   login.defs               1:4.17.5-0+deb13u1                CVE-2026-150246
# Only these packages and nothing new (--only-upgrade), from the Debian archive
# and its security archive as the base names them, with apt's signature checks
# on. The step goes once the base digest carries all fixes; the floors in
# images.toml stay. apt and dpkg write the time of the run into their logs and
# ldconfig into its cache; they are removed, so the build stays repeatable.
FROM python:3.12.16-slim-trixie@sha256:5e2bdb1b0d542d5039cffb8181c65930093949194a65c365dfb1b0fe13a4fa5b AS runtime
RUN apt-get update \
    && DEBIAN_FRONTEND=noninteractive apt-get install --yes --no-install-recommends \
        --only-upgrade libzstd1=1.5.7+dfsg-1+deb13u1 zlib1g=1:1.3.dfsg+really1.3.1-1+deb13u1 \
        libssl3t64=3.5.10-1~deb13u1 openssl=3.5.10-1~deb13u1 \
        openssl-provider-legacy=3.5.10-1~deb13u1 \
        libc6=2.41-12+deb13u6 libc-bin=2.41-12+deb13u6 \
        passwd=1:4.17.5-0+deb13u1 login.defs=1:4.17.5-0+deb13u1 \
    && rm -rf /var/lib/apt/lists/* /var/log/apt/* /var/log/dpkg.log /var/cache/ldconfig/aux-cache

FROM runtime AS services
ARG VERSION=0.0.0
LABEL org.opencontainers.image.title="papaia-flow" \
      org.opencontainers.image.description="papaia Flow: control, API, ingress, worker, poller, egress and the shipped providers" \
      org.opencontainers.image.vendor="Fidonis GmbH" \
      org.opencontainers.image.source="https://github.com/Fidonis/papaia-flow" \
      org.opencontainers.image.version="${VERSION}" \
      org.opencontainers.image.base.name="docker.io/library/python:3.12.16-slim-trixie" \
      org.opencontainers.image.base.digest="sha256:5e2bdb1b0d542d5039cffb8181c65930093949194a65c365dfb1b0fe13a4fa5b"
COPY --from=build /opt/flow /opt/flow
COPY --from=console /src/apps/console/dist /opt/flow-console
# The helpers of the smoke test (standard library only): the action smoke of
# the add-on bundle (flow-smoke) imports them here, and the standalone edition
# runs them here in flow-api (flowctl smoke). Read-only for every user. The
# folders first: COPY gives a folder it creates the mode of --chmod, and a
# folder without x cannot be entered (an import of the helpers fails).
COPY --chmod=0555 deploy/flow-smoke/smoke/ /opt/flow-smoke/smoke/
COPY --chmod=0444 deploy/flow-smoke/sign_in.py deploy/flow-smoke/smoke_flow.py /opt/flow-smoke/
# The license, the notices and the list of third-party components (PLT-40),
# readable for every user: rX leaves the files at 0444 and the folder COPY
# creates enterable (an octal 0444 is also the folder's mode, which no one
# but root could enter).
COPY --chmod=a=rX LICENSE NOTICE THIRD_PARTY_LICENSES.md /usr/share/doc/papaia-flow/
ENV PATH=/opt/flow/bin:$PATH PYTHONDONTWRITEBYTECODE=1 FLOW_CONSOLE_DIR=/opt/flow-console
USER 10001:10001
ENTRYPOINT []
CMD ["flow-control"]

FROM runtime AS conformance
ARG VERSION=0.0.0
LABEL org.opencontainers.image.title="papaia-flow-conformance" \
      org.opencontainers.image.vendor="Fidonis GmbH" \
      org.opencontainers.image.source="https://github.com/Fidonis/papaia-flow" \
      org.opencontainers.image.version="${VERSION}"
COPY --from=build /opt/conformance /opt/conformance
COPY --chmod=a=rX LICENSE NOTICE THIRD_PARTY_LICENSES.md /usr/share/doc/papaia-flow/
ENV PATH=/opt/conformance/bin:$PATH PYTHONDONTWRITEBYTECODE=1
USER 10001:10001
ENTRYPOINT ["flow-provider-test"]
