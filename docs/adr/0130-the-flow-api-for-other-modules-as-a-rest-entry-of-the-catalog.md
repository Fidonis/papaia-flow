---
adr: 0130
title: The Flow API for other modules is a rest entry of the platform catalog
status: Accepted
date: 2026-11-21
deciders:
  - WilhelmSebastian
tags:
  - api
  - deployment
  - suite
supersedes:
  - 0127
superseded_by: null
---

# ADR 0130: The Flow API for other modules is a rest entry of the platform catalog

> Supersedes in part ADR 0127, point 4 (the offer of kind `flow_provider`).
> The relay, its routes and the checks of flow-api stay as decided there.

## Context

The manifest of the add-on offered the Flow API to other modules as one
entry `flow.runs` of kind `flow_provider` with a fixed URL and the flags
`auth`, `token_exchange`, `max_class`, `data_owner_group` and `consumable`
(ADR 0127). The kind existed only for Flow. A consumer learned from it where
Flow listens, but not which calls exist, what they change or which data
class they carry; each consumer kept that knowledge in its own code.

The platform now has one description for every surface a module offers: the
section `exposes:` in version 1, with the kinds `mcp`, `rest`, `ui` and `me`.
The core validates the section, renders it into the platform catalog and
serves it from contract generation 7. The kind `flow_provider` is not part of
it, so the earlier entry is refused.

The manifest also required contract generation 4 and carried a marker for a
generation that was not decided. The core has since fixed the generations 7
to 12; every module of the platform requires 12.

## Decision

1. **One entry of kind `rest`.** `flow.runs` keeps its id and becomes an
   entry of kind `rest` with the audience `flow`, for persons only
   (`identity: [person]`). Its address is the relay `flow-module-relay` on
   port 8080 (ADR 0127): the catalog never names flow-api itself. The fields
   of the earlier kind are removed without a transition; the manifest has
   one description.
2. **Three operations**, each with the method, path and body of the route of
   flow-api that serves it:

   | Operation | Route | Effect | Repetition | Highest data class |
   |---|---|---|---|---|
   | `start_run` | `POST /api/v1/runs` | write | never automatic | confidential |
   | `send_signal` | `POST /api/v1/workflows/{name}/signals` | write | never automatic | confidential |
   | `list_tasks` | `GET /api/v1/me/tasks` | read | free | personal |

   A signal wakes runs inside Flow and leaves nothing outside it, so its
   effect is `write`, not `send`. Both writing operations name the workflow
   as their resource. Input schemas refuse unknown fields; the limits of the
   signal name and the correlation are those of flow-api. `list_tasks`
   answers in the shared task format `papaia.task-item/1` and carries no run
   data.
3. **An offer, not a permission.** The entry grants nothing. flow-api
   verifies the token (issuer, audience `flow`, person) and applies the
   person's permissions on every call (`rights_check: server`); the catalog
   only says what can be asked.
4. **Generation 12.** The manifest requires `addon_api: [12]` and names, in a
   comment under `requires:`, every generation it uses with the meaning the
   core gives it. The marker for an undecided generation is removed, and the
   fallback `papaia_compat` names core 1.10.0, the first core serving 12.
5. **Checked on every change.** `make check-manifest`, part of `make lint`,
   runs the manifest suite of papaia-kit over the manifest. Static tests hold
   each declared operation against the operation table of flow-api, so the
   catalog cannot name a route, a body field or an effect Flow does not have.

## Consequences

- Consumers read address, audience and operations of Flow from the catalog
  and need no description of their own.
- A core that serves fewer than twelve generations reports the add-on as
  incompatible and names the missing generations; the add-on no longer
  installs there without `--force`.
- A change to the body of one of the three routes needs the same change in
  the manifest, and an incompatible one a higher `version` of the operation;
  the static tests fail otherwise.

## Open points

- The relay forwards the routes of `start_run` and `send_signal` and the read
  of one run. It does not forward `GET /api/v1/me/tasks` yet; until it does,
  `list_tasks` answers `404` at the declared address.
- With the suite PKI the relay listens with TLS on the same port (ADR 0128);
  the manifest states the scheme without it, and the core adds the trust
  anchor in the rendered catalog.
- The manifest suite runs without the compose file, because the suite reads
  it strictly and the compose file uses YAML anchors. The entry declares no
  volumes, storage or export yet; the check of volumes against the compose
  file is therefore not exercised.
- Flow does not read the catalog itself yet; blocks and triggers from catalog
  entries of other modules are a separate decision.

## Tests

- `deploy/tests/test_manifest_exposes_static.py` (generation 12 and the
  meaning of each named generation, one entry of kind `rest`, address,
  operations against the routes of flow-api, input schemas, task format).
- `deploy/tests/test_addon_static.py` (the offer names the relay).
- `scripts/tests/test_ci_definition.py` (`make lint` runs the manifest suite).
- `make check-manifest` (manifest suite of papaia-kit).
