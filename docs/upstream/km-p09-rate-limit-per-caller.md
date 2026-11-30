# KM-P09: Rate limit per caller

| | |
|---|---|
| Target | `papaia-knowledge-map` at `f62ec8c` (`f62ec8ca07999cb1bc192b1f4bd80958d56b3979`) |
| Status | draft, not filed |
| IDs | KM-06; GW-64 (60 per minute, 120 for service principals) |
| Dependencies | KM-P04 for the per-type limit; the person limit can ship alone. |
| Patch | None. The patch follows when the map maintainers agree on the design. |

## Problem

Nothing limits request rates. `src/mcp_app/middleware.py:29-63` checks the
token and passes every request on; the only caps are input sizes
(`src/service.py:52-59`). A looping workflow can flood the map and the
embedding backend.

## Proposal

- In the middleware, after token validation: a sliding one-minute window
  per caller (`sub`), 60 requests for persons, 120 for `service`
  (`KM_RATE_LIMIT_PERSON`, `KM_RATE_LIMIT_SERVICE`).
- Over the limit: 429 with `Retry-After`, never an empty result list (an
  empty list would read as "not available").
- In-process counters; one replica is the reference setup. Several
  replicas need a shared store, out of scope.

## Acceptance criteria (tests)

- Request 61 (person) or 121 (service) within one minute gets 429 with
  `Retry-After`; other callers are unaffected.
- Over the limit the body is an error, never `{"results": []}`.
- After the window the caller is served again (virtual clock).

## Security impact

Availability protection. No change to access decisions.
