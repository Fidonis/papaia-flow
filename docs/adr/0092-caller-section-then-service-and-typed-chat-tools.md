---
adr: 0092
title: A caller section followed by declared service, and typed chat tools
status: Accepted
date: 2026-11-18
deciders:
  - WilhelmSebastian
tags:
  - identity
  - chat
  - mcp
supersedes: null
superseded_by: null
---

# ADR 0092: A caller section followed by declared service, and typed chat tools

## Context

A11 ("Vorgang aus dem Chat") is a short `caller` section followed by a
declared `service` part. AR-06 sets the rules:

- the validator shows which steps run in which mode;
- section changes are part of the release;
- there is no silent switch to `service`;
- an expired person section ends in `needs_reauth`.

Under ADR 0011 (fallback of SE-39 d) and ADR 0055, a `caller` run was one
synchronous section. It could not wait, so a request from the chat could
not reach an approval.

FA-11 asks for one typed tool per exposed deployment on the MCP surface for
the chat client, trimmed per caller.

## Decision

### 1. Sections

A `caller` run may end in **top-level `block` steps with `as: service`**.

- These blocks run under the identity in `run_as.identity`, which they
  require.
- Waiting steps are allowed in them.
- Only the caller section counts towards P-05 (at most 600 s, with a hint
  above 300 s).

The validator refuses three shapes with `FLOW-IDENTITY-SECTION-ORDER`:

- a caller step after the first service block (an `end` is allowed);
- a service block that is not at the top;
- a service block in a caller run without an identity
  (`FLOW-IDENTITY-SERVICE-IDENTITY`).

`batch` and `subflow` stay out of runs started with a person's token, even
in a service block. Their runs inherit the run mode and would need the token.

### 2. Shown and released

- The validation report carries `sections`: the mode, the identity and the
  step ids, in order. For A11 it reads `caller: [budget]`, then
  `service (flow-sa-purchasing): [approve, record]`.
- The release explanation names the switch and says that the person's token
  is dropped then.

### 3. Runtime

The identity of a step comes from its plan path (`step_mode`). It is used in
two places:

- for the call (`run_as` of the step);
- in `flow-control` at the claim.

A caller step is handed out only within the section (ADR 0055). The first
claimed service step **drops the person's token** from custody. From then on
nothing runs as the person: there is no way back, and the token is held no
longer than needed. The start, the hand-over and `needs_reauth` are those of
ADR 0055.

### 4. Typed tools

For every active workflow with an `mcp@1` trigger, the surface `use` lists
a tool `start_<workflow>`, but only to callers who may see and start that
workflow.

- **Arguments:** `input` (the trigger's `input_schema`) and
  `idempotency_key`.
- **Checks:** Flow checks the input against the schema before it starts a
  run (`FLOW-API-INVALID-REQUEST`). It does not rely on the client.
- **Description:** the trigger's or the workflow's title and description,
  cut to 1000 characters.
- **Not listed:**
  - a workflow whose tool name would exceed 64 characters;
  - a name that collides with a fixed tool.
- **REST:** the list behind the tools is
  `GET /api/v1/exposed/workflows`.

## Consequences

- **Positive:**
  - A11 works without a silent switch. The split is in the definition, in
    the report and in the release, and the person's token is held only for
    the caller section.
  - Chat clients see typed tools instead of a free-form `input`.
- **Negative:**
  - Only one switch, from caller to service; a caller section in the middle
    of a service run (`block as: caller`) stays unavailable (ADR 0011).
  - The tool list is computed per request from the active deployments.
- **Not shown here:** R5 inside LibreChat itself. The surface is tested over
  HTTP; the run in the chat client belongs to the demo installation (WP12).

## References

- AR-06, FA-11, FA-26, SE-08, SE-39, P-05; A11, R5; T-24, T-74
- ADR 0011, ADR 0055, ADR 0070, ADR 0091
