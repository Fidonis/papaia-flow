---
adr: 0193
title: A run starts from the platform chat and from papaia-work
status: Accepted
date: 2026-12-17
deciders:
  - WilhelmSebastian
tags:
  - conversation
supersedes: null
superseded_by: null
---

# ADR 0193: A run starts from the platform chat and from papaia-work

> Extends ADR 0150 (the start from a conversation). Flow gets no chat page
> and no chat widget of its own.

## Context

ADR 0150 lets a person start a workflow from the assistant of the platform
and get the reply in the conversation. papaia-work is a second place where
people talk to the platform and want to start the same workflows. A public
chat page or an embeddable widget of Flow was considered and not wanted.

## Decision

1. **Two channels, one contract.** The start from a conversation
   (`POST /api/v1/runs` with `channel: conversation`, ADR 0150) names its
   origin in `origin`: `platform-chat` (the default) or `work`. Both use the
   same opt-in
   (`spec.conversation.startable`), the same listing and the same reply.
2. **The reply goes back where the start came from.** The start event keeps
   the origin (`conversation_origin`); the reply step asks for the channel
   of that origin, `FLOW_NOTIFY_CONVERSATION_CHANNEL` or
   `FLOW_NOTIFY_WORK_CHANNEL`. Without a configured channel the reply stays
   on the task list, as in ADR 0150.
3. **Persons only.** Only a person starts from a conversation; nothing in a
   conversation decides an approval (KE-28 stays).
4. **No own surface.** Flow serves no chat page, no widget and no public
   address for conversations.

## Consequences

* A workflow marked as startable is offered in both places without a change
  of its definition.
* papaia-work needs the conversation contract of ADR 0150 with the origin
  field; Flow does not depend on papaia-work.

## Alternatives considered

* **A chat trigger type.** Rejected in ADR 0150 already; the channel is a
  property of the start, not of the definition.
* **A public chat page of Flow.** Rejected: no anonymous entry into runs.
