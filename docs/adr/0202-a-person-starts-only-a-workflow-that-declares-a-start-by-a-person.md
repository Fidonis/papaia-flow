---
adr: 0202
title: A person starts only a workflow that declares a start by a person
status: Proposed
date: 2026-12-21
deciders:
  - WilhelmSebastian
tags:
  - api
  - security
  - triggers
supersedes: null
superseded_by: null
---

# ADR 0202: A person starts only a workflow that declares a start by a person

> Closes a gap of `POST /runs`: it started any active workflow, whatever its
> triggers, and checked the input only of a start by another module.

## Context

`POST /runs` decided only between a start by hand (a person, through the
console or the command line) and a start by another module (Studio, the
assistant, the MCP surface), and never read `spec.triggers`. So a person
with the right to start a workflow could start one that declares only a
schedule, a received webhook or a failure trigger (`workflow@1`), with any
input: a run the author never meant to be started by hand, with data its
steps never expected. A start by another module was checked against the
schema of the first trigger (ADR 0162); a start by hand was not checked at
all.

Common workflow tools start a flow by hand only when it has a manual
trigger, and every start fills that trigger's inputs.

Other starts are not affected: a retry and a bulk retry (ADR 0116) start
through flow-control from the run they repeat, a test run of the editor
(ADR 0163, ADR 0185) has routes of its own, a person's webhook has
`POST /webhooks/{name}` (ADR 0169), a form has its submissions route, and a
conversation start is opened by the release (FL-26, ADR 0150).

## Decision

1. `POST /runs` starts a run only of a workflow that declares at least one
   trigger a person starts it by: `manual@1`, `api@1`, `mcp@1` or
   `form@1`. Otherwise it answers `409 FLOW-RUN-NO-START-TRIGGER` and
   starts nothing. The check comes after the rights check, so it tells
   nothing to a caller who may not start the workflow.
2. A start by hand is checked against the input schema of the workflow's
   `manual@1` trigger, or that of its first trigger when it has none, like
   a start by another module: `422 FLOW-RUN-INPUT-INVALID` with the list of
   fields, no run.
3. A start from a conversation keeps its own rule (the release opens it).

## Consequences

- A timed or received workflow can no longer be started by hand by
  mistake or on purpose; to test it, the author adds `manual@1` in a draft
  or uses the editor's test run.
- Scripts that started such workflows over `POST /runs` get 409. The smoke
  test and the shipped helper scripts start only workflows with `manual@1`.
- The generic MCP tool that starts a workflow by name follows the same
  rule, since it calls the same route.
- Open: which declared trigger a start by another module stands for is not
  chosen per caller; its input is still checked against the first trigger.
