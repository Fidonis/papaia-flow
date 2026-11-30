---
adr: 0104
title: The start event names the person who started the run
status: Accepted
date: 2026-11-18
deciders:
  - WilhelmSebastian
tags:
  - expressions
  - identity
  - data-protection
supersedes: null
superseded_by: null
---

# ADR 0104: The start event names the person who started the run

## Context

A run that a person starts through the API (`POST /api/v1/runs`, which the chat
tools use as well) keeps the person id as `started_by` on the run
(SE-05). The event the run reads as `trigger` held only `id`, `source`,
`type`, `time` and `data`. A template therefore could not address the
person who started it, for example to tell the requester of R4 the outcome,
except through a role (ADR 0093, findings).

## Decision

1. **The start event of the API carries `started_by`**: the person id of
   the principal (the Keycloak user id, SE-12 b), the same value the run
   keeps as `started_by`. A principal without a person id gives `null`.
   Expressions read it as `trigger.started_by`.
2. **Only the id.** No name, mail address or group enters the event. A step
   that needs more resolves the id through a connection or names it as an
   assignee or recipient (`persons`). The id is already metadata of the
   run; in the event it is part of the run input and follows its
   visibility (SE-17: the starting person and readers of the payload) and
   its retention. No new data category is created.
3. **The validator checks where it is set.** `trigger.started_by` is only
   set when the run is started through the API. Reading it is allowed only
   when every trigger of the definition is `manual@1`, `api@1`, `mcp@1` or
   `form@1` (or there is none). Otherwise the validator reports
   `FLOW-EXPR-STARTED-BY-UNAVAILABLE`. Provider events cannot be trusted to
   carry the attribute (V3), so a definition with a provider, schedule or
   `workflow@1` trigger cannot read it at all, even when a provider would
   send an attribute of that name.
4. **Name.** `started_by` matches the run attribute and the API. It is not
   a CloudEvents extension name. The API start event is no CloudEvent (it
   has no `specversion`) and never leaves Flow.

## Consequences

- R4 tells the requester the outcome through `persons: ["${trigger.started_by}"]`
  instead of a role of all requesters.
- A subflow child run started by `subflow@1` has no `started_by` in its
  event; it is a `workflow@1` start, and the validator refuses the read.
- The release check of trigger fields (`trigger_fields`) is unchanged. It
  checks only definitions whose triggers are all providers, and those
  cannot read `started_by` any more.

## Verification

- `packages/flow-definition/tests/test_validator.py::test_a_start_by_a_person_carries_who_started_it`,
  `::test_who_started_is_unknown_when_a_trigger_starts_without_a_person`.
- `packages/flow-services/tests/test_api.py::test_workflow_and_run_lifecycle`
  (DB): the start event holds the person id.
- Template `r4-studio-approval`: its regression file compares the rendered
  recipient.
