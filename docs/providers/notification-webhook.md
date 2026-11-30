# Notifications over a webhook channel: the contract of the receiving side

Flow tells persons about messages of workflows and about approvals
(ADR 0113). A notification channel of kind `webhook` hands each of these
deliveries to another module of the platform as one signed event (ADR 0119).
The receiver decides how the person sees it, for example as a line in a chat.
This page is what the receiving side implements. The assistant module of the
platform implements it (`POST /hooks/flow` on its service `assist-api`); how
both sides are configured in one installation is in
`docs/operations/notifications.md`, "Assistant module as a channel".

## What Flow sends

One `POST` per delivery to the address of the channel's connection.

```
POST /hooks/flow HTTP/1.1
Content-Type: application/cloudevents+json
webhook-id: flow-notification-4711
webhook-timestamp: 1795165200
webhook-signature: v1,<base64 of the signature>
```

```json
{
  "specversion": "1.0",
  "id": "flow-notification-4711",
  "source": "https://flow.example.org/notifications",
  "type": "flow.notification",
  "time": "2026-11-20T09:00:00+00:00",
  "datacontenttype": "application/json",
  "data": {
    "notification": 812,
    "kind": "approval",
    "person": "7f6c1a52-0d6e-4f0e-9d51-0c1f1f0a7b11",
    "title": "Freigabe im Ablauf „offer“",
    "urgency": "action",
    "link": "https://flow.example.org/tasks/approvals/93"
  }
}
```

The body is a CloudEvents 1.0 envelope in structured mode.

| Field | Meaning |
|---|---|
| `id` | Names the delivery. It stays the same when Flow sends the delivery again. |
| `type` | Always `flow.notification`. |
| `source` | The address of the Flow console followed by `/notifications`. |
| `time` | When Flow handed the delivery out. |
| `data.notification` | Number of the notification in Flow. |
| `data.kind` | `step` (a `notify` step), `approval`, `reminder`, `added`, `unreached`, `closed`, `completed`. |
| `data.person` | Person id of the recipient: the id of the person at the identity provider (see "The person"). |
| `data.title` | One line of plain text, at most 200 characters, in the language of the person. |
| `data.urgency` | `info`, `action` or `urgent`. |
| `data.link` | Address in the Flow console. It needs sign-in and decides nothing by itself. |
| `data.event` | What happened (ADR 0150): `task.created` (kinds `approval`, `added`, `reminder`), `task.closed` (kind `closed`: the task is decided) or `run.completed` (kind `completed`: the reply of a run the person started in a conversation). Missing for the other kinds. |
| `data.task` | Number of the approval task, with `task.created` and `task.closed`. |

The event carries pointer content only. The text of a `notify` step is never
part of it. The title is the subject of the step when the data class of the
run is within the ceiling of the channel; above the ceiling, and for every
message about an approval, it is a built-in line that names the workflow
only. No event carries a token, an address of a person or a value of a run
beyond that title.

New fields may be added to `data`. A receiver ignores fields it does not know.

## Checking the signature

Flow signs in the Standard Webhooks style with a secret both sides share:

1. Take the headers `webhook-id`, `webhook-timestamp` and the body exactly as
   received.
2. Compute HMAC-SHA256 over `<webhook-id>.<webhook-timestamp>.<body>` with the
   secret (the bytes behind the base64 text, without the prefix `whsec_`).
3. Compare, in constant time, with the base64 value after `v1,` in
   `webhook-signature`. The header may carry several signatures separated by
   blanks; one match is enough.
4. Refuse a timestamp that is more than five minutes away from the own clock.

The header `webhook-id` always equals the field `id` of the envelope: Flow
signs with the id of the event as the message id. A receiver may rely on it
and refuse an event whose `id` is not the signed `webhook-id` (the assistant
module answers `422`); Flow never sends such an event.

The secret has at least 32 bytes. A request that fails the check is answered
with `401` and has no effect.

## What the receiver answers

| Answer | What Flow does |
|---|---|
| `2xx` | The delivery is `sent`. The body of the answer is not used. A repeated id is answered `2xx` as well. |
| `5xx`, no connection | Tried again with a growing pause (30 s, doubling, at most an hour), five attempts in all; then `failed` with `retryable`. A receiver that is stopped for a while answers `503`. |
| `404` | `failed` with `not_found`, no retry: the receiver does not know the person. The next mail channel of the person that has not had the message gets it, with `fallback_reason: not_found`; without one the entry on the task list remains (ADR 0150). |
| `401` | `failed` with `signature_refused`, no retry: secret or clock differ. Flow counts these apart (`flow_notification_signature_refused`, alert `FlowNotificationSignatureRefused`). |
| other `4xx` (also `429`), a redirect | `failed` with the error class of the status (`rate_limited` for `429`), no retry. A `Retry-After` header is not read. |
| no answer after the request left | The delivery is `failed` with `unknown_outcome`. |
| an answer longer than 1 MiB | `failed` with `permanent`; nothing of an answer is kept. |

A failed delivery is not sent again on its own. An operator may send it again
(`POST /api/v1/notifications/{delivery}/redeliver`); the event then has the
same `id`. The receiver therefore keeps the ids it has shown for at least
seven days and answers a repeat with `2xx` without showing it twice.

The message is on the task list of the person in Flow in every case
(`GET /api/v1/me/notifications`), with `failed_channels` naming the channels
that did not reach them. The receiver need not keep anything for Flow.

## The person

`data.person` is one identifier and always the same one: the **person id**
of Flow, which is the id of the person at the identity provider. It is the
value of the claim `person_id` in the tokens of the person, and that is the
user id of the identity provider (ADR 0069; for the platform's identity
provider also the claim `sub`). Flow sends the person id of the delivery as
it is; the directory's second column (`external_id`, the id a SCIM client
uses for its own records) is never sent, and neither is a user name or an
address.

How Flow comes to know that id depends on the source of its directory:

- Source `idp` (reconciliation with the identity provider): the person id is
  read from the identity provider. It is its user id.
- Source `scim`: the person id is the `externalId` the provisioning system
  pushed. ADR 0069 requires that system to send the user id of the identity
  provider there, and Flow cannot check it for a person who never signed in.
  Where a provisioning system sends another value, that value is what Flow
  holds and sends, and a receiver that knows persons by the id of the
  identity provider answers `404`.

The receiver resolves the id to its own account of that person. A person it
does not know is answered with `404`, so that the operator of Flow sees the
failed delivery (the assistant module does this, also for a person who never
opened its chat window), or with `2xx` and dropped. It never guesses a
recipient from the title.

Quiet hours of a person are kept by Flow before the event leaves: outside
the working time of the workflow's folder, `info` and `action` wait for the
next working start; `urgent` is sent at once. The daily digest applies to
mail only; a webhook channel gets each message as its own event.

## Setting the channel up

1. An approved connection of the provider `http`: `base_url` is the address
   the events go to, and the secret `signing_secret` holds the shared secret
   in base64. The connection's own `auth` (`none`, `bearer`, `basic`,
   `header`) is sent as well when set. The rule for `base_url` is the rule
   of the provider `http` for every target:
   - scheme `https`, no user or password in the address, no query and no
     fragment;
   - a host name with at least one dot that does not end in `.internal`,
     `.local`, `.localhost`, `.localdomain` or `.home.arpa`; a name of a
     service inside the installation (`assist-api`) is refused;
   - a literal address only when it is a global one: loopback, private,
     link-local, unique local and IPv4-mapped addresses are refused;
   - flow-egress lets the request through only to the hosts of approved
     connections of the provider, resolves the name once and refuses a name
     that resolves to a loopback or link-local address or into a provider
     network;
   - redirects are never followed.

   A receiver that has no such address - a module of the same installation -
   is reached through an **internal target** instead: one whole address
   (scheme, host, port, path) that a second person approved for exactly this
   channel and that the provider process lists too
   (`FLOW_HTTP_INTERNAL_TARGETS`; ADR 0120). The event then goes to that
   address and nowhere else, with the same envelope and the same signature;
   `http` is possible only under the security profile `standard` and only
   when the approved address says so. The connection is still needed: it
   holds `signing_secret`.
2. The installation names it: `FLOW_NOTIFY_WEBHOOK_CONNECTION=<connection>`,
   optionally `FLOW_NOTIFY_WEBHOOK_NAME` (name of the channel in the
   preferences of persons, default `webhook`) and
   `FLOW_NOTIFY_WEBHOOK_MAX_CLASS` (highest data class whose subject may be
   the title, default `internal`).
3. A worker with `FLOW_WORKER_NOTIFICATIONS=1` sends the deliveries. The
   request leaves through the provider `http` and the egress of its network,
   never from flow-control.

## Notices of the conversation

A person may start a released workflow from a conversation
(`GET /api/v1/workflows?startable=true&channel=conversation`, then
`POST /api/v1/runs` with `channel: conversation` and an `Idempotency-Key`;
ADR 0150). A workflow that declares a reply sends it, when the run ends
successfully, as one event with `data.event: run.completed` to the person
who started it; within the ceiling of the channel the title is the reply.

A notice about a task carries the way to the task (`data.link`) and never a
decision: the person decides after signing in to Flow or the Studio app.
`task.closed` tells that a task was decided, so that a receiver can update
what it shows.

## Limits

- One event per person and message; there is no batch.
- Order is not guaranteed. `time` and `data.notification` let the receiver sort.
- The receiver cannot answer into the workflow through this channel. A
  decision goes through the API of Flow with the token of the person.
