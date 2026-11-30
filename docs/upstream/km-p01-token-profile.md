# KM-P01: Token profile: one audience, mandatory client allowlist

| | |
|---|---|
| Target | `papaia-knowledge-map` at `f62ec8c` (`f62ec8ca07999cb1bc192b1f4bd80958d56b3979`) |
| Status | draft, not filed |
| IDs | Review panel roadmap item 2, finding 3; KM-03 (map side); SE-80 (`azp` allowlist part) |
| Dependencies | None. KM-P02 and KM-P03 build on it. |
| Patch | `km-p01-token-profile.patch` |

## Problem

- `src/config.py:56-58`: `oidc_allowed_azp` defaults to `()`, and the
  comment says "Empty = any client". `src/auth/oidc.py:119` skips the `azp`
  check when the list is empty. Any client of the realm whose token carries
  the map's audience gets in.
- `src/config.py:52-55` and `src/auth/oidc.py:60,117`: several audiences are
  accepted. Listing a second resource server's audience lets all of its
  clients' tokens in, not only the token exchange path.
- `README.md:197-199`, `README.md:224-225` and `docker/.env.example:26-28`
  recommend both as optional.

## Proposal

- `OIDC_AUDIENCE` takes exactly one value. A list is a `ConfigError` at
  start. Other clients exchange their tokens for this audience (RFC 8693).
- `OIDC_ALLOWED_AZP` is required. Empty or `*` is a `ConfigError` at start.
- `OIDCValidator` takes `audience: str` and a required `allowed_azp`. It
  raises `ValueError` for an empty audience or an empty allowlist, so a
  direct construction fails closed too.
- A token without `azp` or with an unlisted `azp` gets 401.
- Admin map settings show `audience` and `allowed_azp`.
- README configuration table, `.env.example`, `server.json` and
  `CHANGELOG.md` say so. This is a breaking change.

## Acceptance criteria (tests)

In `src/tests/test_config.py` (new) and `src/tests/test_oidc.py`:

- `get_settings()` raises `ConfigError` when `OIDC_ALLOWED_AZP` is unset,
  empty, only commas, or contains `*`.
- `get_settings()` raises `ConfigError` for two comma-separated audiences.
- `OIDCValidator` raises `ValueError` for `audience=""`, for a list of
  audiences and for an allowlist of `[]`, `[""]` or `["*"]`.
- A token whose `aud` list contains the audience passes; a token for
  another resource server's audience gets `InvalidTokenError`.
- A token without `azp` and a token with an unlisted `azp` get
  `InvalidTokenError`.
- All other existing tests stay green.

Result in a clone at `f62ec8c` with the patch applied:
`cd src && uv run --frozen --offline pytest -q` gives `188 passed`
(177 before); `uv run --frozen --offline ruff check .` gives
`All checks passed!`. `git apply --check` passes on a fresh clone at
`f62ec8c`, alone and after `km-p02-callers-docs-and-adr.patch`.

## Security impact

Closes panel finding 3. The map accepts only named clients and one audience.
Fail-closed at start: a misconfigured server does not run instead of
accepting everyone. Operators with an existing second audience must switch
that client to token exchange before upgrading.
