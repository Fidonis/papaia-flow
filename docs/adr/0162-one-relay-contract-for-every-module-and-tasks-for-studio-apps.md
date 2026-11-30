---
adr: 0162
title: One relay contract for every module, and tasks for Studio apps
status: Accepted
date: 2026-11-22
deciders:
  - WilhelmSebastian
tags:
  - api
  - identity
  - suite
supersedes: null
superseded_by: null
---

# ADR 0162: One relay contract for every module, and tasks for Studio apps

## Context

The module relay (ADR 0127) forwarded the start of a run, signals, the read
of one run and the conversation listing (ADR 0150) for any caller. The
platform catalog already offered `list_tasks`, which the relay did not
forward. Studio shows Flow tasks in "Meine Aufgaben" and uses its apps as
start, form and approval steps (FL-22 to FL-24, FLO-36, FLO-37). With the
database roles of the bundle the task list failed: flow-api may not read the
votes of approval tasks (FLO-36-A4).

## Decision

1. **Contract.** `contract/relay-routes.yaml` lists every forwarded route
   with its callers (`azp`); `security/azp-allowlist.json` lists the clients.
   `relay_routes.py` is the code form; tests keep all three the same and
   check each route for each client. Every other path answers `404`.
2. **Early refusal, no new trust.** The relay reads the claims of the bearer
   token without checking the signature and only refuses: no token `401`
   (`FLOW-RELAY-UNAUTHENTICATED`), a client not named for the route `403`
   (`FLOW-RELAY-CLIENT-REFUSED`), a service account or a token without a
   session `403` (`FLOW-RELAY-PERSON-ONLY`). flow-api verifies every token
   and applies the person's rights, as before.
3. **One rule.** Studio, the assistant and the personal area differ only in
   the routes the contract names for them (FLO-36-A6). Flow has no
   module-specific branch beyond the contract.
4. **Tasks for apps.** `GET /tasks/{task}`, `POST /tasks/{task}/decision`
   and `POST /tasks/{task}/form` serve the apps. A decision needs the scope
   of Flow's own deciding clients or a client named for the decision route
   (FL-16, `decision_clients` by `azp`); assignment and self-approval are
   checked by flow-control as for every decision. An approval step declares
   `studio_app: {app_ref}`; its task item has kind `studio_app`, `app_ref`
   and `open_in` (Studio target `task`, id `flow:task:<id>`).
5. **Origin.** `X-Papaia-Origin-Label` ("Studio / <App>") passes the relay
   as one plain line. From a listed client a run keeps it as `origin` of its
   input and a decision names it as `via` in Flow's chain; otherwise the way
   is the client.
6. **Input check.** A start by a module is checked against the input schema
   of the workflow's first trigger (`GET /workflows/{name}/input-schema`);
   a mismatch answers `422 FLOW-RUN-INPUT-INVALID` and starts nothing.
7. **Database role.** flow-api reads `flow_api.approval_votes`; tests run
   the task routes with the API's own role (`test_relay_tasks.py`).

## Consequences

- **Positive**: the published routes and the relay cannot drift apart;
  Studio apps decide and fill in forms with Flow's own checks and evidence.
- **Negative**: a new module needs a change of the contract in Flow.
- **Neutral**: `GET /workflows?startable=true&channel=studio` lists the
  workflows the person may start from Studio by the rule of a start by name
  (active, visible and startable for her); Flow keeps no Studio-specific
  declaration. The editor's field "Studio app" offers only the apps Studio
  answers for the person with her exchanged token (`GET /auth/studio-apps`
  of the console); standalone it is locked (`FLOW-STUDIO-APP-LOCKED`) and
  the check refuses `studio_app` (`FLOW-REL-STUDIO-NOT-CONFIGURED`).
  Locked, an app stored before (for example by an import) can still be
  removed with the choice "Keine Studio-App". Studio's answer is checked
  against Studio's own contract (`CatalogAppOut`, `AppCreate`): a
  description of up to 2000 characters, line breaks and tabs become single
  spaces, any other control character makes the answer unusable.
- **Deviation from the specification (modul-flow §5.3, FL-24)**: §5.3 has
  the app chosen in Studio through the target `studio:pick-app` in the
  same tab with `return_to`. Flow instead reads Studio's catalog on the
  server with the person's exchanged token, as FLOW-079 asks. The result is
  the same rule (only apps the person may use), without leaving the editor
  and without a return address to check. The suite's integration
  description (§5.3) is to follow this decision.
- **Open**: only the first page of Studio's catalog (200 apps) is read;
  further pages are a follow-up.

## References

- ADR 0071, ADR 0077, ADR 0127, ADR 0129, ADR 0150.
- Tests: `packages/flow-services/tests/test_module_relay.py`,
  `packages/flow-services/tests/test_relay_tasks.py` (database),
  `packages/flow-services/tests/test_my_tasks_forms.py`,
  `packages/flow-services/tests/test_studio_listing_db.py` (database),
  `packages/flow-services/tests/test_console_studio_apps.py`,
  `packages/flow-release/tests/test_studio_app_gate.py`,
  `apps/console/test/editor/studioApp.test.tsx`.
