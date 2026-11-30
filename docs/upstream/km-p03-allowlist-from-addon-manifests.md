# KM-P03: Client allowlist rendered from add-on manifests

| | |
|---|---|
| Target | `papaia-knowledge-map` at `f62ec8c` (`f62ec8ca07999cb1bc192b1f4bd80958d56b3979`) |
| Status | draft, not filed |
| IDs | KM-03; SE-80 (`azp` part) |
| Dependencies | KM-P01 (the allowlist must be mandatory first). |
| Patch | None. The patch follows when the map maintainers agree on the design. |

## Problem

`OIDC_ALLOWED_AZP` is a hand-kept environment variable
(`src/config.py:158`). After KM-P01 an empty list stops the server, so every
add-on that calls the map needs its client added by hand, and a removed
add-on leaves its client behind.

## Proposal

- Each add-on manifest declares the clients that may call the map
  (for Flow: the clients of its per-workflow service principals or their
  common prefix rule, decided with the core maintainers).
- The core renderer merges the declarations into `OIDC_ALLOWED_AZP` for the
  map container. The map itself stays a reader of the variable.
- The map logs the effective list at start and shows it in the admin map
  settings (`allowed_azp`, added by KM-P01).

## Acceptance criteria (tests)

- Render test: after installing the Flow add-on the effective list holds
  its client; after removing it, it does not.
- Map test: a token with an `azp` not in the rendered list gets 401
  (covered by KM-P01).

## Security impact

Removes stale clients with their add-on. The allowlist stays explicit;
there is no wildcard.

## Open point

The merge happens in the papaia core renderer, not in this repository. The
renderer was not read for this proposal; the target file there is still to
be named.
