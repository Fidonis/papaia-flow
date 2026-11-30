---
adr: 0150
title: The assistant channel and the start of released workflows from a conversation
status: Accepted
date: 2026-11-22
deciders:
  - WilhelmSebastian
tags:
  - notifications
  - api
  - identity
  - suite
supersedes: []
superseded_by: null
---

# ADR 0150: The assistant channel and the start of released workflows from a conversation

> Builds on ADR 0119 and ADR 0120 (the assistant module as a webhook
> channel), ADR 0127 (the module relay) and ADR 0133 (the named identity of
> a run). Specification FL-26; requirement FLO-39; decision KE-28.

## Context

The assistant module shows notices of Flow in the chat window of a person
(ADR 0120). Three things were missing for FLO-39: a person cannot start a
workflow from the conversation, the notices do not say what happened (a task
waits, a task is done, a run the person started is complete), and a notice
for a person the assistant does not know (`404`) ends as a failed delivery
with no further way to the person.

What must hold: only a released version opens a workflow for the
conversation; Flow checks the rights of the person on every call; nothing in
a conversation decides an approval (KE-28); a notice is signed and a repeated
one is not shown twice (FLO-39-A5); no notice is lost (FLO-39-A4).

## Decision

### 1. The definition opts in, the release shows it

`spec.conversation` declares `startable` (required in the block; without the
block a workflow is not startable from a conversation) and an optional
`reply` with `text` and `subject`. The reply is a text template; it reads
`steps.<id>.output` and `trigger` only (`FLOW-CONVERSATION-REPLY-SCOPE`), and
it needs `startable: true` (`FLOW-CONVERSATION-REPLY-NOT-STARTABLE`). The
capability list of the release names `conversation:start` and
`conversation:reply`, so the second person approves both with the version.

### 2. The listing and the start

- `GET /api/v1/workflows?startable=true&channel=conversation` lists the
  active workflows that declare `startable` and that the caller may both
  see and start: name, title, description, the input schema of the first
  trigger, whether a reply is declared, digest and version. A workflow not
  shared with the person is not named. Only a person may ask; the two
  parameters come together or the request is refused (`400`).
- `POST /api/v1/runs` takes `channel: conversation`. The body is checked at
  the boundary: only `workflow`, `input` and `channel`, `channel` only with
  this value. A workflow that does not exist, is not active, is not shared
  with the person or is not declared startable gets one answer,
  `403 FLOW-CONVERSATION-NOT-STARTABLE`; none of them tells more than the
  others. A service account gets `403 FLOW-CONVERSATION-PERSON-ONLY`.
- The `Idempotency-Key` of every write (SE-22) makes a repeated start with
  the same key give the same run (`Idempotency-Replayed: true`), never a
  second one.
- The run has the trigger kind `assistant` (migration
  `0017_assistant_trigger.sql` of the execution layer): the origin is the
  assistant, the identity is the person (a `caller` run) or the declared
  service account, the initiator is the authorized party of the token and
  the person. The start event has the source `urn:papaia:flow:assistant`,
  which only flow-api sets.
- The module relay (ADR 0127) forwards `GET /api/v1/workflows` with exactly
  this query and nothing else of that route.

### 3. The reply

After the last step of a successful run whose start event has the source of
the assistant, the planner adds one `notify@1` step at the path
`conversation.reply` (a dot is no character of a step id, so no step of a
definition has this path): to the person who started the run, with the
rendered template, urgency `info`, `on_error: continue`. A template that
cannot be rendered sends no reply; a reply that fails leaves the outcome of
the run as it is. flow-control records it as a notification of kind
`completed` for the channel `FLOW_NOTIFY_CONVERSATION_CHANNEL` (without the
setting the task list only). It goes there whatever the person chose for
other messages: it is the answer they asked for. Within the ceiling of the
channel the event carries the reply as its title, above it the built-in line.

### 4. What the notices say

Events over a webhook channel keep the type `flow.notification`. They now
carry `data.event`: `task.created` (kinds `approval`, `added`, `reminder`),
`task.closed` (new kind `closed`) and `run.completed` (new kind `completed`),
and `data.task` for a task. The link leads to the task in the console, which
needs sign-in; no field decides anything. When a task is decided, its
assignees get the kind `closed` over webhook channels only, with no entry on
the task list; the settling of decided tasks does not take it back.

### 5. No lost notice

When a webhook receiver answers `404` (`not_found`), the next enabled mail
channel of the person that has no delivery of this message yet gets one,
with `fallback_of` (the failed delivery) and `fallback_reason` (`not_found`;
migration `0031_conversation_notices.sql`). Without such a channel the entry
on the task list is what reaches the person. Either way the governance chain
has `notification.fallback` with the channel and the reason, and a row of
the platform audit (`send`). `401`, `429` and the other answers keep the
rules of ADR 0119 and ADR 0120.

## Consequences

- **Positive**: a person starts a released workflow from the conversation
  under Flow's own rights and audit; the assistant can update its card when
  a task is done; a person the assistant does not know is still reached.
- **Negative**: the reply is a step the definition does not show; the run
  view lists it at the path `conversation.reply`. Two migrations (execution
  layer `0017`, services `0030`) may be renumbered at the merge.
- **Neutral**: receivers that do not know `data.event` and the kinds
  `closed` and `completed` show them as before or as `other`.

## Alternatives considered

- **A trigger type `conversation@1`** - rejected: a second way to start the
  same run, with its own input schema beside the trigger the run already
  has; the block is one switch the release shows.
- **Answering `404` for a workflow that is not shared** - rejected: the
  requirement asks for `403` from the conversation; answering every refusal
  of the start with the same `403` keeps it from telling which workflows
  exist.
- **A decision from the chat** - rejected by KE-28.
- **Retry of a `404`** - rejected in ADR 0120; the fallback goes to another
  channel instead.

## Checked against stand-ins

- The assistant is a caller of the API with a token of the tests and a
  function of the tests that checks the signature and the ids it has seen.
- The outcome `404` of a delivery is reported to the outbox as the worker
  reports it; no delivery was sent to a running assistant module.
- The reply was planned and recorded; no run with a reply was driven by a
  worker of a running stack.

## Open

- The assistant module's side of `data.event`, `task.closed` and
  `run.completed` (out of scope here).
- A task cancelled or closed without a decision sends no `task.closed`.

## References

- ADR 0113, ADR 0119, ADR 0120, ADR 0127, ADR 0133.
- `docs/providers/notification-webhook.md`, `docs/operations/notifications.md`.
- Tests: `packages/flow-definition/tests/test_conversation.py`,
  `packages/flow-interpreter/tests/test_conversation_reply.py`,
  `packages/flow-release/tests/test_conversation_capabilities.py`,
  `packages/flow-services/tests/test_conversation_channel.py`,
  `packages/flow-services/tests/test_conversation_db.py`.
