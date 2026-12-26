# Third-party licenses of the standalone edition

The edition has no Python runtime dependency. Development tools (pytest,
ruff, mypy, PyYAML with its type stubs) are not distributed.

Every dependency the edition adds follows the dependency policy of the
repository (ADR 0019, [`license-allowlist.toml`](../../license-allowlist.toml)):
its license is checked at the source, it is listed here with license and
reason, and GPL and AGPL libraries are excluded. `make edition-lint` checks the
locked environment of the edition against the allowlist.

| Package | Version | License | Reason |
|---|---|---|---|

## Images the delivery starts

The delivery starts these images next to the Flow image; each is pinned by
version and digest in `docker-compose.yml` and pulled from its registry, not
redistributed. Only permissive licenses are used.

| Image | Version | License | Reason |
|---|---|---|---|
| `postgres` | 18.7 | PostgreSQL License | database of Flow and of the identity provider; shipped as `ghcr.io/fidonis/papaia-flow-postgres`, the official image without `gosu` |
| `quay.io/keycloak/keycloak` | 26.8.4 | Apache-2.0 | bundled identity provider |
| `nginx` | 1.31.11 | BSD-2-Clause | TLS edge |
