---
adr: 0119
title: Quiet hours and digest, webhook channel, events of workflows, dead letters, deputies as recipients, calendar file
status: Accepted
date: 2026-11-20
deciders:
  - WilhelmSebastian
tags:
  - notifications
  - triggers
  - operations
supersedes: null
superseded_by: null
---

# ADR 0119: Quiet hours and digest, webhook channel, events of workflows, dead letters, deputies as recipients, calendar file

## Context

ADR 0113 gave notifications an outbox, the task list and mail and left open:
quiet hours and digests, a webhook channel as the seam for a chat channel of
the assistant module, and a reminder to deputies. ADR 0117 left open the step
`emit@1` and the synchronous answer of a webhook. Operators look for what did
not arrive in four places (failed deliveries, the quarantine of add-on links,
the event table, the run list). A flow that sends an invitation by mail has
no way to build the calendar file.

Constraints that shape every part:

- Additive only: no existing call, definition or default changes its meaning.
- flow-control opens no connection to the outside and holds no secret of a
  connection (ADR 0036, ADR 0053). Workers have no database (B-04).
- Event data stays `untrusted`; data classes, second-person approval and RBAC
  with folders are not weakened.
- No broker and no new queue for events between workflows.

## Decision

### 1. Quiet hours and a daily digest

Two preferences per person, additive on `GET`/`PUT
/me/notification-preferences` (migration
`0023_notification_quiet_digest.sql`): `quiet_hours` (flag, default off) and
`digest` (`off|daily`, default `off`).

- **Quiet hours** use the operating calendar of the workflow's folder (ADR
  0077; the nearest folder above wins, else the default calendar of the
  installation with its holidays). When a message is recorded outside
  working time, an outbound delivery of urgency `info` or `action` gets
  `not_before` = the next working start. `urgent` is due at once. Inside
  working time nothing waits. The task list is never held back.
- **`urgent` is a capability.** A workflow with a `notify@1` step of
  `urgency: urgent` carries `notify:urgent` in its capability list, so a
  release that starts to pass quiet hours shows it in the capability
  difference.
- **Digest**: deliveries of urgency `info` over a channel of kind `mail` are
  marked `digest`, stay `pending` and are due at the next working start (the
  first one of a later day when recorded inside working time, so a digest
  leaves at most once a day; default calendar of the folder as above). At the
  claim the first due one leads: the other due digest deliveries of the same
  person and channel (at most 50) are leased with it (`digest_lead`) and ONE
  message leaves, listing per delivery the title and the link. The title is
  what the single message would have had as its subject, so the pointer rule
  is unchanged: above the ceiling of the channel only the name of the
  workflow appears. No text of a step is in a digest. One report settles the
  whole group: sent, retried later together, or failed together; each
  delivery keeps its own row and its own entry in the governance chain. A
  single due delivery leaves as the normal message.
- The state `held` keeps its meaning of ADR 0113 (channel turned off, waits
  for an operator). A delivery that waits for quiet hours or the digest is
  `pending` with a later `not_before`.
- **A failed channel is never silent.** The task-list entry is written with
  every message and stays. A delivery that fails for good is `failed` with
  its error code, is in the governance chain (`notification.failed`) and in
  the operator listing; `GET /me/notifications` now names per entry
  `failed_channels`. There is no automatic hop to another outbound channel:
  every channel a person chose already gets its own delivery.

### 2. Channel kind `webhook`

`flow_api.notification_channels.kind` admits `webhook` (migration
`0024_notification_webhook_channel.sql`). A delivery over such a channel is a
call of the new action `http/event@1` of the shipped provider `http`, handed
to a worker exactly like `mail/send` (ADR 0113): approved connection bound to
the provider, one-time secret reference, service identity, egress of the
provider's network. flow-control sends nothing itself.

- `http/event@1` (`send`, `at_most_once`) posts one CloudEvents 1.0 envelope
  in structured mode to the `base_url` of the connection and signs it in the
  Standard Webhooks style (`webhook-id`, `webhook-timestamp`,
  `webhook-signature: v1,…`, HMAC-SHA256) with the connection's secret
  `signing_secret` (base64, optional prefix `whsec_`, at least 32 bytes).
  Target, headers and method are not the caller's to choose.
- The event has type `flow.notification` and **pointer content only**:
  notification number, kind, person id, title, urgency and the link that
  needs sign-in. Never the text of a step; the title follows the pointer rule
  of the channel's ceiling. No address is needed: the receiver resolves the
  person id.
- The id is `flow-notification-<delivery>` and stays the same when an
  operator sends the delivery again, so the receiver can tell a repeat.
- Quiet hours apply. The digest does not: a webhook channel gets each message
  as its own event.
- Installation: `FLOW_NOTIFY_WEBHOOK_CONNECTION`, `FLOW_NOTIFY_WEBHOOK_NAME`
  (default `webhook`), `FLOW_NOTIFY_WEBHOOK_MAX_CLASS` (default `internal`).
  The hosted provider `http` redeems secret references when
  `FLOW_INGRESS_URL` is set.
- The contract of the receiving side is
  `docs/providers/notification-webhook.md`.

### 3. `emit@1` and the trigger `workflow/event@1`

- **Step**: `emit@1 {event_type, subject?, data}`. The field is `event_type`
  because `type` is the type of the step. It is a literal of dotted
  lower-case words, so subscribers and the capability list can be read from
  the definition; the emitting workflow carries the capability
  `emit:<event_type>`.
- **Execution**: flow-control executes the step itself (like `state.*` and
  `notify`): it finds the active subscriptions of the built-in provider
  `workflow` whose `config.workflow` is the emitting workflow and whose
  `config.type` is absent or equal, and hands one event per subscription to
  `PgIngress.deliver`, the path every provider event takes. Deduplication
  (source and id, 24 h), rate limit and backlog, the filter `when`, the
  signal binding with `or_start`, the overlap rule, taint `untrusted` and
  replay are therefore the existing ones. No new table.
- **Envelope**: `source` is `urn:papaia:flow:workflow:<emitting workflow>`,
  `type` the event type, `subject` and `data` as given, plus `flowworkflow`
  and `flowrun`. The id is `<run>.<position>.<digest of the step path>/<subscription>`:
  a repeated attempt of the step is a duplicate, and each subscriber has its
  own key although all share the source. A subscription of this trigger is
  bound with that source (all other triggers keep
  `urn:papaia:flow:<workflow>:<trigger>`).
- **Provider `workflow`**: a manifest without a process or endpoint,
  registered as accepted by flow-control at its start; it makes
  `workflow/event@1` a trigger type like any other: known to the release
  check and bound as a subscription at activation.
- **Rights**: who submits a release with such a trigger must see the folder
  of the emitting workflow (`view_workflow`); otherwise, and for a workflow
  that does not exist, `FLOW-EVENT-SOURCE-NOT-VISIBLE` (403) without telling
  which of both.
- **Data class**: the event has the class of the emitting workflow. A
  subscriber of a lower class is refused at submission with
  `FLOW-EVENT-CLASS-TOO-LOW` (422). Because a class can rise after a
  subscriber was released, the step also keeps the event from a subscription
  whose deployed definition is of a lower class than the run and records
  `refused_data_class` in the audit of the subscription.
- Output of the step: `{event, type, subscribers, accepted, duplicates,
  refused}`. A full backlog or the rate limit of a subscription makes the
  step `rate_limited` and it is tried again; what was accepted before is a
  duplicate then. At most 100 subscriptions per event.

### 4. Synchronous answer of a webhook: not built

The acceptance guarantee would not have to be weakened: the request could be
held after the event is accepted, and the timeout would answer today's 202.
What blocks it is elsewhere:

- The request is held by the provider `webhook`, a process outside the trust
  boundary of flow-control. The provider contract has no call by which a
  provider learns the run an event started, waits for its end or reads an
  output. Adding one is a change of the contract documents
  (`flow-side.v1alpha.yaml`), of the SDK and of the conformance suite, and it
  is the first path on which run data flows back to a provider.
- The `body` expression must be evaluated by flow-control at the end of the
  run and kept until the provider fetches it: a new store with its own
  retention and erasure, for data whose reader is an unauthenticated or
  weakly authenticated caller of a webhook.
- Held requests occupy the receiver; its load shedding (429) is built for
  requests that end in milliseconds.

This needs its own decision with the contract change. Nothing was added to
the schema for it.

### 5. One view of dead letters

`GET /dead-letters` (`kind`, `limit`) lists, read-only and without new
storage: failed deliveries of notifications (`notification`), quarantined
events of add-on links (`link_event`), events dropped by an overflow rule
(`event`), runs in `needs_review` (`review`) and failed runs with their error
class (`run`). Each entry has kind, id, `since`, `age_s`, a reason code and
`redrive` with the name, method and path of the **existing** operation
(`redeliver_notification`, `replay_link_event`, `replay_event`, `review_run`,
`retry_run`). No text of a message, no person, no body of a foreign event.

An entry is shown only to who may use its operation: `retry_run` on the run
or folder, `resolve_review` for reviews, the capability `register_provider`
for link events. The operation itself needs the capability `retry_run`.
`counts` in the answer are the entries listed; the totals of the installation
are the metric `flow_dead_letters{kind}` of flow-control.

### 6. Absence: the deputy record exists; deputies are told

A person who is away names a deputy with the delegation of ADR 0058 and ADR
0086 (one record per person and environment, at most 90 days, renewable); the
deputy decides approvals with `on_behalf_of`. That record is the absence. No
`PUT /me/absence` and no second record were built.

What was missing is built: a notification to a person also goes to the
person named in a delegation in force that covers the folder of the workflow
(same environment). One hop: the deputy of a deputy is not told; nobody is
told twice; the starter of a run and who already voted stay excluded. For an
approval the deputy gets the same built-in message. A message of a `notify`
step reaches the deputy as a **pointer** on every channel including the task
list, because its text was written to the person they stand in for. The
notification records the warning `deputy` with a count. A vote on behalf
withdraws the open messages of the deputy as well. The count `recipients` of
the step stays the number of persons named.

### 7. Calendar file

The bounded template function `icalEvent({start, end, summary, location?,
description?, uid?})` renders one appointment as an iCalendar file (RFC 5545)
with a single `VEVENT`. `start` and `end` are both dates (whole day) or both
times with an offset, written in UTC; texts are escaped and lines folded at
75 octets. The function is pure as ADR 0103 asks: without a clock `DTSTAMP`
is the start, and without `uid` the UID is a digest of the fields, so a
repeated step attaches the same file. No dependency was added. A flow stores
the result with `artifact.put` (`media_type: text/calendar`) and attaches it.

While adding it, a fault of the expression checker was fixed: the entries of
a map literal were not walked, so reads inside `{…}` were not reported.

## Consequences

- **Positive**: a person is not mailed at night and can get one mail a day;
  the assistant module can implement a chat channel against a written
  contract without Flow knowing an address; workflows are decoupled by events
  without a second transport; an operator has one list; a deputy learns of
  what waits.
- **Negative**: a digest that fails for good fails all its deliveries; they
  are sent again one by one by an operator. A message recorded shortly
  before the end of working time is not held. The provider `workflow` appears
  in provider listings although it has no process. The age of a run in the
  dead-letter view counts from its start, since the listing of runs has no
  end time.
- **Neutral**: `emit@1` without a subscriber succeeds with `subscribers: 0`.

## Alternatives considered

- **State `held` for quiet hours and digest** — rejected: `held` waits for an
  operator; a delivery that leaves on its own must stay in the claim.
- **A digest row of its own** — rejected: one more table and a second
  lifecycle; the lease of the lead carries the group.
- **flow-control signs and posts the webhook** — rejected: it would open
  outbound connections and hold the secret (ADR 0036, ADR 0053).
- **Signing inside `http/request`** — rejected: a step could then choose
  method, path and headers of a signed message; `event` fixes the shape.
- **Fan-out of an event by the consumer, or a broker** — rejected: the
  deduplication key is per source and id and the backlog is per
  subscription; one event per subscription reuses both unchanged.
- **Per-subscription source for workflow events** — not chosen: the source
  should name the emitting workflow so that `when` can read it; the id
  carries the subscription instead.
- **`PUT /me/absence` as a second record** — rejected by ADR 0086 (one
  deputy record).
- **Full text to the deputy** — rejected: a delegation may be limited in
  roles, and the text was addressed to one person.

## Checked against a stand-in

- Mail and webhook channel: the shipped providers `mail` and `http` over mTLS
  and the worker protocol; the SMTP server and the receiving side are
  functions of the test; the secret reference of the webhook call is handed
  out and redeemed by functions of the test; clocks of the test.
- Not checked on a live system: a real receiver (the assistant module), the
  redemption of the reference through flow-ingress in the hosted provider
  `http`, the egress rule of a real connection, the start of flow-control
  with `FLOW_NOTIFY_WEBHOOK_*` and the registration of the provider
  `workflow` at its start (the tests install it directly).
- `emit@1` is checked through the worker protocol and the consumer on the
  test database; the delegations of the deputy tests are rows written by the
  test, not made through the delegation API.
- Written and not exercised by a test: the retry of `emit@1` after a full
  backlog or a rate limit, the withdrawal of a deputy's message after a vote
  on behalf while the task stays open, and the cap of 50 deliveries per
  digest.

## Open

- Synchronous answer of a webhook (section 4).
- The data-class and sight check of a subscriber runs at
  `POST /releases`. Promotion, import of a bundle and the express path do
  not repeat it; the check at emit time covers the data class there, not the
  sight.
- A subscriber is not told when the emitting workflow is retired; its
  subscription stays active and receives nothing.
- CLI commands, tools of the tool endpoint and console pages for the new
  preferences, `GET /dead-letters` and workflow events; managing channels
  over the API.
- Compose files do not pass `FLOW_NOTIFY_WEBHOOK_*` yet.
- A digest for webhook channels; a weekly digest; a time of day per person.
- An alert rule on `flow_dead_letters`.

## References

- ADR 0113 (notifications), ADR 0077 (operating calendar), ADR 0058 and ADR
  0086 (deputies), ADR 0103 (bounded functions), ADR 0116 and ADR 0117.
- `docs/providers/notification-webhook.md`.
- Tests: `packages/flow-services/tests/test_notification_quiet.py`,
  `test_notification_webhook.py`, `test_notification_deputy.py`,
  `test_workflow_events.py`, `test_dead_letters.py`;
  `packages/flow-providers/tests/test_http_provider.py`;
  `packages/flow-definition/tests/test_functions.py`.
