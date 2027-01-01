---
adr: 0113
title: Notifications to persons through an outbox, the task list and mail
status: Accepted
date: 2026-11-20
deciders:
  - WilhelmSebastian
tags:
  - notifications
  - approvals
  - data-protection
supersedes: null
superseded_by: null
---

# ADR 0113: Notifications to persons through an outbox, the task list and mail

## Context

FA-39 asks that `notify` reaches persons over channels, with mail and the
task list in 1.0. Until now `notify@1` existed in the schema only: a stand-in
in the worker logged the step and delivered nothing. ADR 0077 left the
reminder of an approval as a mark on the task and said that sending it waits
for the notification channels. Persons learned of a task only by asking
`GET /me/tasks`.

Constraints that shape the decision:

- Workers have no database (B-04), and flow-control never joins a provider
  network. Mail leaves only through the provider `mail` over an approved
  connection, with the egress rules of that connection.
- `mail/send` is at most once: a call whose answer is lost may have sent.
- Event data is untrusted. A workflow must not become a way to send mail to
  an address that an event carries.
- A message can carry run data of any data class; a mailbox is outside the
  installation.
- The assistant module and other clients call the API; nothing existing may
  change its meaning.

## Decision

### 1. Outbox, never inline delivery

flow-control executes `notify@1` itself at the claim, like `state.*`
(ADR 0076): `WorkerProtocol.notifications` records the message and reports
the step. Tables of flow-control (migration `0019_notifications.sql`):

- `flow_api.notifications`: one row per message with a unique `dedup_key`
  (`step:<first run of the chain>:<step path>` or
  `approval:<task>:<event>[:<stage>]`),
  kind, run, workflow, folder, data class, urgency, subject and text, the
  number of recipients, warnings as codes and counts.
- `flow_api.notification_deliveries`: one row per notification, person and
  channel (unique), with mode `full|pointer`, state
  `pending|held|sent|failed|suppressed|read`, attempts, `not_before`, an
  error code, and the lease of a delivery handed to a worker.

Message and deliveries are written in one transaction under an advisory lock
per run. The step succeeds once they are committed; its output is
`{notification, recipients, accepted: true, delivered: false}`. A repeated
attempt of the step finds the `dedup_key` and returns the same output without
a new row. The key names the run and the step path, as the idempotency key
of the step does; in a run continued at its failed step (ADR 0116) the run
part is the first attempt of the chain (`origin_run`, kept in the row), so a
notify step that runs again there finds the message of the earlier attempt
and records and sends nothing new. The position of the step is no part of
the key: a continued run can plan the same step at another position. A
declared `idempotency_key` is not used either, it is not bound to one run.
A failed delivery never fails the step. With
`on_undeliverable: fail` the step fails with `FLOW-NOTIFY-UNDELIVERABLE` when,
at the time of recording, a named recipient is not in the directory, nobody
is reached, the named channel is not available, or a person has no address
for an outbound channel. What happens later in the channel cannot fail a step
that is over.

Without `WorkerProtocol.notifications` the step goes to the worker as before;
the stand-in stays for tests of other parts and the dev stack.

### 2. Channels

- `tasklist` is built in, always on and has no row: its delivery is `sent`
  when recorded, and the person reads it through `GET /me/notifications`
  after sign-in. It is the record of what a person was told.
- Outbound channels are rows of `flow_api.notification_channels` (name, kind,
  connection, `max_data_class`, `external`, `enabled`). Kind `mail` is the
  only kind. `external` is recorded for the operator and decides nothing
  yet; the ceiling decides. A delivery whose channel is turned off when it
  is claimed becomes `held` until an operator sends it again. The installation turns the channel `mail` on by naming the
  approved connection (`FLOW_NOTIFY_MAIL_CONNECTION`,
  `FLOW_NOTIFY_MAIL_MAX_CLASS`, default `internal`); without the setting the
  channel is turned off at the start of flow-control.
- Delivery goes the way a provider action goes. A worker started with
  `FLOW_WORKER_NOTIFICATIONS=1` asks `notifications/claim`; flow-control
  leases due deliveries and hands out, per delivery, the call of
  `mail/send@1`: the target of the accepted provider, the connection (in
  force and bound to the provider, else the delivery fails with
  `connection`), its settings, a one-time secret reference bound to
  (run, `notify:<delivery>.<round>`, attempt) and a token of the service
  identity, never of a person. The worker calls the provider with its
  `ProviderCaller` and reports with the token of the lease
  (`notifications/report`). flow-control opens no SMTP connection.
- The step field `channel` narrows the outbound channels to the one named
  (`tasklist`: none).

### 3. Recipients

Only persons of the directory: `roles` are groups (full path, or the last
segment as for approvals), `persons` and the value of `expression` are
person ids; the person must be active. The mail address comes from the
directory only: `Person.mail`, read from `email` of the identity provider and
from `emails` of a SCIM user, kept in `flow_api.notification_addresses`
through `Directory.on_person`; only the source of the installation writes it,
and a value that is not one plain address removes the entry. A value that
names nobody (for example an address from event data) reaches nobody and is
not stored; the notification records `unresolved` with a count. When nobody
is reached, the starter of the run gets the message on the task list (for an
approval the built-in text "nobody reached") and the warning `no_recipient`
is recorded and logged. A person locked after recording gets no mail
(`person_inactive` at the claim).

### 4. Data class and content

A channel has a ceiling. Above it the delivery is recorded as `pointer`: the
built-in neutral text with the name of the workflow and a link to
`<FLOW_CONSOLE_URL>/notifications/<id>` that needs sign-in; no subject or
text of the step. With the default ceiling `internal` every class above it
sends a pointer by mail. The task list is read in Flow and is always `full`.
Built-in messages of approvals carry no run data and are pointers on every
outbound channel. Subject (one line, 200 characters) and text (4,000
characters) are plain text, control characters removed; nothing is
interpreted as markup. No message carries a token or a link that decides.

### 5. Step surface

Additive and optional on `notify@1`: `subject`, `urgency: info|action|urgent`
(default `info`), `on_undeliverable: continue|fail` (default `continue`).

### 6. Approvals

`Approvals` records through the same outbox, in the transaction of the task:
a new task tells its assignees (urgency `action`); the stage `remind` tells
the assignees who have not voted; the stage `add` tells the added persons.
The starter of the run is never asked. `Approvals.sync` and every decision
call `settle`: open deliveries (pending, held, unread on the task list) of a
task that is decided, cancelled or closed, and those of a person who voted,
become `suppressed`. The `dedup_key` makes every event of a task idempotent
across rounds of flow-control.

### 7. Preferences

`flow_api.notification_preferences` per person: `channels` (the outbound
channels wanted, in order), `mute_info`, `locale` (`de|en`, default of the
installation `FLOW_NOTIFY_LOCALE`). `info` is not sent outbound when muted or
when the list is empty; `action` and `urgent` cannot be muted: with an empty
list every enabled channel is used. `GET` and `PUT
/me/notification-preferences`. The `PUT` replaces the preferences, needs no
idempotency key and is its own command to flow-control.

### 8. Operations

- Cap per run (`FLOW_NOTIFY_RUN_CAP`, default 100 step notifications):
  beyond it the step fails with `FLOW-NOTIFY-RUN-CAP`; the runs of a chain
  (a run and the runs that continue it at its failed step) count together, a
  retry from the start is a new run with a new count; at most 200 recipients
  per notification (`FLOW-NOTIFY-RECIPIENT-LIMIT`).
- `retryable` and `not_sent` are retried with backoff (30 s doubling, at most
  1 h, 5 attempts). Any other failure ends as `failed` with its class. A
  lease that runs out without a report ends as `failed` with
  `unknown_outcome` and is not sent again on its own.
- `GET /notifications?state=failed` lists deliveries without subject or
  text; `POST /notifications/{delivery}/redeliver` makes a failed or held
  delivery due again as a new call (new round). Both need the right to retry
  the run (`retry_run`); a delivery out of reach answers 404.
- `GET /me/notifications`, `POST /me/notifications/{id}/read`: own rows only.
- Metric `flow_notification_deliveries{kind,state}` (`kind` is the channel).
- Governance chain: `notification.sent`, `notification.failed`,
  `notification.redelivered` with delivery, channel, run and error code;
  never text, person or address.
- Subject and text go with the payload of the run (`erasure.erase_side_tables`
  also suppresses what is not yet sent); the rows go with the metadata
  (`drop_side_rows`). A data-subject export lists a person's deliveries,
  address and preferences; an erasure deletes them.
- New codes in both languages: `FLOW-NOTIFY-RUN-CAP`,
  `FLOW-NOTIFY-UNDELIVERABLE`, `FLOW-NOTIFY-RECIPIENT-LIMIT`,
  `FLOW-NOTIFY-CHANNEL-INVALID`, `FLOW-NOTIFY-NOT-REDELIVERABLE`.

## Consequences

- **Positive**: a person is told and reminded without polling; a retried
  step never sends twice; nothing about a run above the ceiling leaves the
  installation by mail; mail keeps every guard of a provider action.
- **Negative**: a delivery lost between the provider and the report stays
  `failed` until an operator sends it again, and the operator may then send a
  mail a second time. A person outside the directory is not reachable, also
  when an approval names them and they can sign in.
- **Neutral**: notifications are listed apart from `GET /me/tasks`. The
  shared task-item format has fixed decision kinds and `decide`; a notice
  kind would change what consumers of that list may assume.

## Alternatives considered

- **Deliver inside the step (worker calls `mail/send` as the step)** —
  rejected: a slow or failing mail server would fail or delay runs, a retried
  step would send again, and several recipients and channels do not fit one
  at-most-once call.
- **flow-control sends mail itself** — rejected: it would open connections
  to a mail server and hold the secret, against ADR 0036 and ADR 0053.
- **Free addresses in `to`** — rejected: event data could then direct mail
  to anyone.
- **Mail address in the directory tables** — not chosen: the hook keeps the
  address in the tables of this decision and needs no migration of the access
  schema; the address is used for nothing else.
- **A notice kind in the shared task item** — rejected for now, see above.

## Checked against a stand-in

The mail channel is checked with the shipped provider `mail` over mTLS and
the worker protocol, with a function of the test in place of the SMTP
server, and with test clocks. Not checked on a live system: a real mail
server, the token of the service identity from the identity provider, the
redemption of the secret reference of a delivery through flow-ingress, and
the address attributes of a live identity provider or SCIM client.

## Open

- A generic `webhook` channel (signed CloudEvents body) and the chat
  template over the provider `http` of FA-39.
- A channel of the assistant module: it needs a channel kind whose provider
  action takes `{person_id, subject, text, href, urgency, locale}` and
  resolves the person itself, so no address leaves Flow.
- Quiet hours and digests (`not_before` from the operating calendar),
  fallback from one outbound channel to the next, a worker pool per channel.
- Managing channels through the API and the CLI; today the installation
  setting writes the row. CLI commands and tools for the new operations.
- Notifications of release slots and of runs that need a review or a new
  sign-in; the console pages behind the links.
- A reminder to deputies of an assignee.
- A notify step that failed with `on_undeliverable: fail` fails again in a
  run continued at that step, also when the missing person is in the
  directory by then: the message is on record and is not recorded anew. The
  deliveries that failed are sent again by an operator, or the run is
  retried from the start.

## References

- ADR 0036 (worker protocol), ADR 0053 (secret references), ADR 0076
  (steps executed by flow-control), ADR 0077 (approval tasks and
  escalation), ADR 0087 and ADR 0088 (subject rights, retention).
- `packages/flow-services/tests/test_notifications.py`,
  `packages/flow-services/tests/test_notification_api.py`.

## Amendments after the security review

1. **Only named worker pools deliver.** A delivery handed to a worker
   carries the address of a person, the message and a one-time reference to
   the secret of the channel's connection. `notifications/claim` and
   `notifications/report` are therefore answered only for workers of the
   pools flow-control names (`WorkerProtocol.notification_pools`, setting
   `FLOW_NOTIFY_WORKER_POOLS`, comma separated); every other worker gets
   `403 pool_not_allowed`, and the refusal is on the governance chain as
   `notification.claim_refused` with the worker and its pool (once per
   worker and hour, so a worker that keeps asking does not fill the chain).
   A worker that is refused stops asking and goes on with its steps.
   Default: without the setting, the pool `default` delivers when the
   channel `mail` is configured (`FLOW_NOTIFY_MAIL_CONNECTION`), and no
   pool otherwise. Reason: an installation that turned mail on before this
   rule has its delivering worker in `default` and keeps its mail; the
   pools an operator separated on purpose are shut out without a further
   step. An installation that wants deliveries apart from ordinary steps
   names a pool of its own. The poller pool never delivers.
   With the channel of kind `webhook` (ADR 0119) the same holds for
   `FLOW_NOTIFY_WEBHOOK_CONNECTION`: its deliveries carry a reference to
   the signing secret of the connection. Both stacks set
   `FLOW_NOTIFY_WORKER_POOLS=default` (ADR 0118), so channels that come
   over the API alone are delivered too; without the setting and without
   a configured channel they stay `pending`. The profile `kritis` adds no
   rule: the setting has no weaker value, and `poller` or a malformed name
   refuses the start in every profile.
   Rejected: no pool at all without the setting (mail would stop silently
   after an update, with deliveries left `pending`).

## Amendment: stored is not delivered

2. **A message without a channel does not count as delivered.** A person for
   whom no outbound channel exists got an entry on the task list, the step
   succeeded, and `on_undeliverable: fail` did not fail. The author asked for
   certainty and got a record nobody was pointed to.
   - For a `notify@1` step a person without a channel now counts as
     undeliverable: no channel is turned on, or none of those the
     preferences of the person name. The message carries the warning
     `no_channel` with the number of persons. With `continue` the run goes on
     and `GET /runs/{run_id}` lists it in `unreached_notices`, with the
     step and the reasons as codes, without a person, a number or a text (a
     number tells who holds a role that one person has). The page of the run
     shows it. It names what was known when the message was recorded and is no
     proof of delivery: a mail that fails later is not in it.
     With `fail` the step fails.
   - **What `fail` means.** `fail` asks that the message goes out to
     everybody it names, without their doing anything. The entry in Flow is a
     way too, but one a person has to look up, and the author cannot know when
     they will. So it never satisfies `fail`, also not with a page for it in
     the console. Rejected: counting the entry once a page exists. The same
     definition would then confirm in one release what it refused in the one
     before, and a workflow that answers "the team has been told" would be
     wrong whenever nobody looks.
   - An author for whom the entry is enough says so: `channel: tasklist`. The
     step then asks for no channel and succeeds.
   - A person who muted information, or chose an empty list of channels for
     it, is no gap while the installation has a channel: their choice stays
     theirs and fails no step.
   - Approvals and the other built-in messages are unchanged: what they
     announce is on the page "Meine Aufgaben".
   - The delivery on the task list is called `listed` where operators and
     persons read it (`GET /notifications?state=`, the personal export),
     never `sent`. The stored state is unchanged.
   - Before a submission, an installation without any channel answers each
     such step with the warning `FLOW-NOTIFY-NO-CHANNEL`, in the editor and on
     the plan. It blocks nothing.
3. **The link of a message leads to a page.** `/notifications/<id>` is a page
   of the console. It reads `GET /me/notifications/{notification}`, which
   answers the recipient and nobody else (`404` for every other person), and
   marks the message read. It shows the text also where a channel held it
   back: the ceiling guards what leaves the installation, and the page is
   read in Flow after the sign-in. A deputy still reads that there is a
   message, not its text (ADR 0119).
   A message that reached nobody goes to the starter of the run, as before.
   It now says so (`nobody_reached`), and its text follows the view of the run:
   a starter who does not see the data of the run gets the pointer only
   (`withheld`).
4. **A page for the own messages.** "Meine Benachrichtigungen"
   (`/notifications`) lists what workflows told the person, the newest first,
   with a mark for what is unread, and leads to each message. What waits for a
   decision is left out of the page and its count: it is on "Meine Aufgaben",
   which also knows when it is done (`tasks=false`; without the parameter
   `GET /me/notifications` answers as before). The navigation shows the number
   of unread messages behind the label, from
   `GET /me/notifications/summary`, at most `99+`. The number is as of the
   load of the page. A page waits for the count
   for one second at most and is shown without it otherwise. The page changes
   nothing about amendment 2: a message that is only there does not count as
   delivered.
   A message of a run whose processing is restricted is shown without its
   title and text, as the page of the run withholds them, until the
   restriction ends (`withheld`). What still waits for a channel when the
   restriction begins (a mail, a digest, an event) leaves as a pointer: the
   delivery looks at the run again when it is handed out. What has left
   before stays where it is.
