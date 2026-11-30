---
adr: 0153
title: The notification preference of a person comes from the core
status: Accepted
date: 2026-11-22
deciders:
  - WilhelmSebastian
tags:
  - notifications
  - suite
supersedes: []
superseded_by: null
---

# ADR 0153: The notification preference of a person comes from the core

> Builds on ADR 0113 (the outbox), ADR 0119 (quiet hours, webhook channels)
> and ADR 0150 (the assistant channel). Specification FL-25; requirements
> FLO-38, PLT-78, PLT-84; changed wording Ä-13 and Ä-32.

## Context

In the stack a person chooses one preferred channel, one fallback channel,
the delay of the fallback, quiet hours and a time zone once, in My area. The
core keeps them in the service `prefs` (PLT-84). Flow had its own list of
channels, quiet hours after the operating calendar and a digest per person.
Two places for one choice let them disagree (FLO-38-A5), and the mails of
the modules looked different (PLT-78).

## Decision

1. With `FLOW_PREFS_URL` flow-control reads the five fields with the service
   account `svc-flow-notify` (role `prefs-read`) when it records a message,
   keeps an answer at most 300 s and stores none of it. An answer with any
   other field or value is no answer. Without an answer the defaults of a
   person who never saved apply; after a failure `prefs` is not asked again
   for 30 s, so a message to many persons does not wait for each of them.
2. `mail` maps to the first enabled mail channel, `chat_window` to the
   channel of the assistant (ADR 0150). The task list has every message at
   once. The preferred channel is due when the quiet hours end, the fallback
   channel `fallback_after` later, as a delivery with `fallback_of` and the
   reason `no_reaction`. It is dropped when the person opened the message or
   the task is decided, and due at once with the failure as its reason when
   the preferred channel fails; the preferred delivery is then not retried.
   No migration: the columns of migration `0031` carry it.
3. Flow's own preferences stay for the standalone delivery. With
   `FLOW_PREFS_URL` (set for flow-control and, as a switch only, for
   flow-api) Flow has no channel choice of its own (FLO-38-A5): the group
   `notifications` of the personal settings is left out (contract v2: a
   group the person may not use), `PUT` of it answers `404 unknown_group`,
   and `GET /me/notification-preferences` shows only the language and
   `set_in_core`. A write of `channels`, `mute_info`, `quiet_hours` or
   `digest` is refused with `FLOW-API-INVALID-REQUEST` by flow-control,
   which stores only the language then. The muting of information notices
   goes with them, as delivery after the core preference does not read it.
   A `notify@1` step that names a channel and the reply into the
   conversation keep their rules.
4. With `FLOW_INSTALLATION_NAME` and `FLOW_ME_NOTIFICATIONS_URL` a mail is
   rendered with the template of the kit (`papaia_kit.ui.mail`, kit 0.1.6):
   subject `Aufgabe: <Titel>`, first line `Aus Flow`. Title and sentence are
   Flow's built-in texts, never a value of the run (FLO-38-A6). A value the
   kit refuses ends the delivery as `mail_template` and hands over to the
   fallback channel; the start of flow-control checks both settings by
   rendering one mail. The name of the installation is shown in the
   template; the sender (address and name) comes from the mail exit of the
   platform, not from Flow.
5. Every failed delivery after the core preference (no address when it is
   recorded or claimed, a mail the kit refuses, a failure the worker
   reports) leaves one `notification.failed` in the governance chain, and
   every hand-over one `notification.fallback`; neither names the person,
   the address or a text.

## Consequences

- **Positive**: one choice per person in the stack; the fallback reaches a
  person whose preferred channel is down within the claim interval; Flow's
  mails look like those of the other modules.
- **Negative**: recording a message may wait up to 2 s per person for
  `prefs` inside its transaction; a fallback may follow a mail the person
  read outside Flow. The network path from flow-control to `prefs` and the
  client `svc-flow-notify` are set up with the deployment of the stack.
- **Negative**: with the group left out, the language of Flow's
  notifications is set in the stack only through
  `PUT /me/notification-preferences` (or the default `FLOW_NOTIFY_LOCALE`).
  Splitting the language into a group of its own changes the recorded
  answers that the personal area replays and is left to a later change of
  the declaration together with the core.
- **Neutral**: standalone (without `FLOW_PREFS_URL`) the group and its
  answers are unchanged. A mail held by quiet hours does not yet say that it
  is late ("Verspätet zugestellt; fällig war …"); that line is a follow-up.
