---
adr: 0167
title: A deputy per workflow and a data class ceiling per build role
status: Accepted
date: 2026-11-23
deciders:
  - WilhelmSebastian
tags:
  - governance
  - api
  - security
supersedes: []
superseded_by: null
---

# ADR 0167: A deputy per workflow and a data class ceiling per build role

> OPS-24-A2 and OPS-24-A3 (GV-18, GV-20) for Flow. Builds on ADR 0164
> (workflows in the platform inventory), ADR 0048 (releases with approval)
> and ADR 0061 (person directory).

## Context

The platform inventory lists owner and deputy of every work object, and a
workflow that writes, sends or deletes must not be submitted without a
deputy: owner and deputy must be two different active persons (GV-18).
Building is a role, and each build role has a highest data class above which
nothing can be submitted (GV-20). ADR 0164 left both open: Flow kept no deputy
per workflow and marked every writing workflow `deputy_missing`, and it had no
ceiling per role.

## Decision

1. **Deputy per workflow.** `flow_api.workflow_deputies` keeps one deputy
   (person id) per workflow. flow-control writes it with the command
   `set_deputy`, an entry `workflow.deputy_set` of the governance chain (and
   so one `papaia.audit/1` row with the correlation id); flow-api only reads
   it.
   - `PUT /api/v1/workflows/{name}/deputy` with `{"deputy": "<person id>"}`
     names it for a workflow that has a version. The caller needs the right
     to store drafts of the workflow (`edit_draft`, as for a draft). The body
     takes no other field.
   - `POST /api/v1/releases` takes an optional `deputy`; it is checked the
     same way and stored with the submission.
   - `POST /api/v1/promotions` takes an optional `deputy` as well, checked
     and stored the same way (entry `workflow.deputy_set` with `via:
     promotion`). A promotion into an environment without a version of the
     workflow can name the deputy only there, since `PUT .../deputy` needs a
     version.
2. **Check at submission and release.** On submission, on activation of an
   approved release by the editor and on `POST /releases/{id}/activate`,
   flow-api refuses a workflow that writes, sends or deletes (a tool or a
   connection of its capability list with that effect) with
   `FLOW-DEPUTY-REQUIRED` (422, text `deputy_required` of GV-18) when no
   deputy is named, the deputy is the owner, the person directory does not
   have the deputy as active, or the owner is not active. The owner is who
   saved the first version (as the library and the inventory name it); a
   caller the directory does not know yet counts as active as owner, since
   the token proves it. A deputy is active only when the directory says so.
   The answer names the reason (`deputy_missing`, `deputy_is_owner`,
   `deputy_inactive`, `owner_inactive`).
3. **Ceiling per build role.** The build roles are the roles that hold
   `edit_draft`: `flow-author`, `flow-admin` and the service role
   `flow-deployer`. Flow assigns no role by itself; nobody builds without an
   explicit assignment in the IdP. `FLOW_BUILD_MAX_CLASS` sets the highest
   class per build role as `role=class` pairs; a role it does not name keeps
   `confidential`, so `special` and `professional_secret` need an explicit
   setting. An unknown role, an unknown class or a role named twice refuses
   the start. A caller with several build roles has the widest of their
   ceilings. Submission and activation by the editor of a definition whose
   `spec.data_class` is above it are refused with `FLOW-CLASS-ABOVE-ROLE`
   (403); a definition that cannot be read counts as the highest class.
4. **Inventory.** Items carry `deputy_sub`. `deputy_missing` marks a writing
   workflow without a deputy, with the owner as deputy or with a deputy who
   is not active. `class_above_role` marks a workflow whose class no build
   role may submit any more (a ceiling was lowered after its release).

## Consequences

- **Positive**: the facts come from the same stores as before; the deputy is
  one more row per workflow, not a field of the definition, so definitions
  and their digests stay as released.
- **Positive**: the checks run in flow-api for every caller (console, CLI,
  bundles, restored versions); the console only shows the result.
- **Negative**: a writing workflow released before this change keeps running
  but cannot be released again until a deputy is named; the inventory marks
  it `deputy_missing`.
- **Negative**: the deputy must be known to the person directory (SCIM or IdP
  synchronisation). An installation without a synchronised directory cannot
  release writing workflows; this is intended by GV-18.
- **Negative**: the console has no field "Verantwortung" yet; until it has,
  the deputy is named over the API or with the submission.

## Alternatives considered

- **A field `metadata.deputy` in the definition**: rejected; a change of the
  deputy would change the digest and need a new release, and a person id in
  the definition would travel with every exported bundle.
- **The ceiling as an attribute of the realm role in the IdP**: rejected for
  Flow; the token carries role names only, and reading role attributes would
  need a privileged client. The setting is read at start like
  `FLOW_SUPPORT_MAX_CLASS`.
- **The ceiling of the submitter recorded per release** for the flag
  `class_above_role`: rejected; the roles of a person change, a recorded
  value would age. The flag compares with the ceilings in force.

## References

- GV-16, GV-18, GV-20 of the governance specification; OPS-24.
- Kit contract `inventory.md`, schema `inventory.v1.schema.json`.
- ADR 0048, ADR 0061, ADR 0164.
