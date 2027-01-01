# Notifications

`notify@1`, reminders of approvals and the failure handler write to the
outbox of flow-control (ADR 0113). Every message reaches the task list of
its recipient (`GET /me/notifications`, state `listed`); nothing points the
person to that entry. Only a channel does. A `notify@1` step that names a
person without a channel counts as undeliverable: with
`on_undeliverable: fail` it fails, otherwise the page of the run says so (what was
known when the message was recorded; a mail that fails later is under
`flow notification list --state failed`). Where
the entry is enough, the step names `channel: tasklist`. The editor warns with
`FLOW-NOTIFY-NO-CHANNEL` while no channel is turned on. The link of a message
opens it in the console (`/notifications/<id>`), for its recipient only. The
page "Meine Benachrichtigungen" (`/notifications`) lists the messages of the
person without those of tasks; the navigation counts the unread ones. The worker hands `notify@1` to the outbox with
`FLOW_WORKER_NOTIFICATIONS=1` (set in the add-on).

## Settings

| Setting | Meaning |
|---|---|
| `FLOW_CONSOLE_URL` | address persons open from a message (`https`); empty sends no link |
| `FLOW_PUBLIC_URL` | address of flow-api; with `FLOW_CONSOLE_URL` the hosts whose links stay in a message text, in the channels and in the task list (flow-control and flow-api); every other address is removed (ADR 0159) |
| `FLOW_NOTIFY_LOCALE` | language of the texts, `de` or `en` |
| `FLOW_NOTIFY_RUN_CAP` | most messages one run may send (default 100) |
| `FLOW_NOTIFY_IDENTITY` | service identity mails are sent as |
| `FLOW_NOTIFY_MAIL_CONNECTION` | approved connection of the provider `mail`; turns the channel `mail` on, empty keeps it off |
| `FLOW_NOTIFY_MAIL_MAX_CLASS` | highest data class whose text leaves by mail (default `internal`); above it only a pointer to the task list is sent |
| `FLOW_NOTIFY_WEBHOOK_CONNECTION` | approved connection of the provider `http`; turns a channel of kind `webhook` on, empty keeps it off |
| `FLOW_NOTIFY_WEBHOOK_NAME` | name of that channel (default `webhook`) |
| `FLOW_NOTIFY_WEBHOOK_MAX_CLASS` | highest data class whose title is sent to the receiver (default `internal`); above it only the name of the workflow |
| `FLOW_NOTIFY_CONVERSATION_CHANNEL` | the channel of the assistant, for example `assist`: the reply of a run started from a conversation goes there (ADR 0150); empty keeps it on the task list |
| `FLOW_NOTIFY_WORK_CHANNEL` | the channel of papaia-work: the reply of a run started from a conversation there (`origin: work`) goes to it (ADR 0193); empty keeps it on the task list |
| `FLOW_PREFS_URL` | address of the core service `prefs`, for example `http://prefs:8080`: the preference of a person comes from the core (ADR 0153, see below); empty: Flow's own preferences |
| `FLOW_INSTALLATION_NAME`, `FLOW_ME_NOTIFICATIONS_URL` | the mail of the kit: name of the installation in the template and the `https` address of the notifications in My area; both or neither, checked at start; the sender comes from the mail exit of the platform |
| `FLOW_NOTIFY_WORKER_POOLS` | worker pools that may claim deliveries of the channels `mail` and `webhook`, comma separated (both stacks: `default`); every other pool gets `403 pool_not_allowed` and the entry `notification.claim_refused`; never `poller` |
| `FLOW_WORKER_NOTIFICATIONS` | `1`: the worker hands `notify@1` to the outbox |

The add-on takes them from `PAPAIA_FLOW_CONSOLE_URL`,
`PAPAIA_FLOW_NOTIFY_*`. Under the security profile `kritis` the addresses
must be `https` and `FLOW_NOTIFY_MAIL_MAX_CLASS` and
`FLOW_NOTIFY_WEBHOOK_MAX_CLASS` at most `internal`.

## Webhook channel

A channel of kind `webhook` posts one signed event per message to the
`base_url` of its connection (action `http/event@1`, ADR 0119): number,
kind, person id, title, urgency and the link that needs sign-in, never the
text of a step. The receiving side is described in
`docs/providers/notification-webhook.md`. The connection belongs to the
provider `http` and holds the secret `signing_secret`. The hosted provider
redeems the secret reference at flow-ingress and therefore needs
`FLOW_INGRESS_URL`, `FLOW_SERVICE_CA` and `FLOW_SIGNING_SECRET`; the
development stack sets them for the profile `flow-http`. The add-on ships no
`http` provider: register one before the channel is named, as for mail.

## Assistant module as a channel

The assistant module of the platform shows a notification as a line in the
chat window of the person (its endpoint `POST /hooks/flow` on the service
`assist-api`). It normally runs in the same installation and is reachable by
a service name only. The provider `http` refuses such names. A channel of
kind `webhook` may therefore name one **internal target**: a whole address
(scheme, host, port and path) that a person approved for exactly this
channel (ADR 0120; a second person while four eyes are on, ADR 0205). Three places must agree on the address, letter for
letter:

| Where | What | Who |
|---|---|---|
| proposal of the channel | `flow channel set <name> --kind webhook --connection <connection> --internal-target <address>` | a person who may register providers |
| approval | `flow channel approve <name> --reason ... --internal-target <address>` | a person who may approve providers; while four eyes are on, not the proposer |
| provider `http` | `FLOW_HTTP_INTERNAL_TARGETS` (add-on: `PAPAIA_FLOW_NOTICE_TARGETS`), comma separated | the operator of the deployment |

An address is always shown and compared in one spelling:
`scheme://host:port/path`, the port written out. An approval that names no
address or another one decides nothing (`FLOW-NOTIFY-CHANNEL-TARGET-CHANGED`);
`flow channel list` shows the address of a proposal and of the channel in
force. A changed address is a new proposal; until it is approved the channel
sends where it sent before. Only the action `http/event@1` of a delivery
uses the address: no step, no connection and no input of a workflow can
name it, and every other call of the provider keeps the rule against
internal names.

### Flow's side

1. Start the relay (add-on):
   `docker compose --profile flow-notice up -d flow-notice-out`.
   `provider-http` runs always and is registered as a shipped provider
   (ADR 0199). The relay `flow-notice-out` is the only
   member of the shared network on that way; it sends bytes to
   `PAPAIA_FLOW_NOTICE_UPSTREAM` (`host:port` of `assist-api` on the shared
   network), listens on `PAPAIA_FLOW_NOTICE_PORT` and is known to the
   provider as `PAPAIA_FLOW_NOTICE_NAME` (default `flow-notice-out`). An
   event to the internal target goes directly through the relay, never
   through the proxy; the other calls of the provider go out through
   flow-egress to the hosts of approved connections only.
2. A connection of the provider `http`, approved as every connection: its
   `base_url` is the public address of the receiver (it is used only when
   the channel has no internal target), `auth` stays `none`, and the secret
   `signing_secret` holds the shared secret (base64, at least 32 bytes,
   optionally with the prefix `whsec_`).
3. Name the address for the provider:
   `PAPAIA_FLOW_NOTICE_TARGETS=http://flow-notice-out:8080/hooks/flow`.
4. Propose and approve the channel as in the table; a channel with
   `--internal-target` is never external. Give the channel a
   name of its own, for example `assist`: the channel that
   `FLOW_NOTIFY_WEBHOOK_NAME` names is set anew at every start of
   flow-control and never has an internal target.
5. `FLOW_NOTIFY_WORKER_POOLS` names the pool of the worker that delivers
   (both stacks: `default`).

`http` and `https`: an address `http://...` is clear text inside the
platform network. It is possible only under the security profile `standard`
and only because the approved address says `http`. Under `kritis` flow-control
refuses such a proposal and the provider refuses to start with such an
address; an `https` address is then checked against the CA of the platform
in `FLOW_HTTP_INTERNAL_CA` (`PAPAIA_FLOW_NOTICE_CA`, a file below `/certs`),
which `kritis` requires. For `https` the name in the address must be a name
of the receiver's certificate: set `PAPAIA_FLOW_NOTICE_NAME` to it. Over
`http` the connection must not carry a credential (`auth: none`).

### Start from a conversation and the reply (ADR 0150)

A workflow is offered to the assistant only when its released version
declares `spec.conversation.startable: true`; the release lists the
capability `conversation:start` (and `conversation:reply` for a reply). The
assistant asks Flow through the module relay
(`GET /api/v1/workflows?startable=true&channel=conversation`) and starts with
`POST /api/v1/runs`, `channel: conversation`, as the person. A run started
there has the origin `assistant` in its identity. Set
`FLOW_NOTIFY_CONVERSATION_CHANNEL` to the name of the assistant's channel
(for example `assist`) so that the reply goes there.

Notices of the assistant name what happened (`task.created`, `task.closed`,
`run.completed`). When the assistant answers `404` for a person, the next
mail channel of that person gets the message; `flow notification list`
shows `fallback_of` and `fallback_reason`, and the governance chain has
`notification.fallback`.

### The assistant module's side

| Setting | Value |
|---|---|
| `ASSIST_FLOW_NOTICE_SECRET` | the same secret as `signing_secret` of the connection; without it the endpoint does not exist and answers `404` |
| `ASSIST_FLOW_CONSOLE_URL` | the origin of `FLOW_CONSOLE_URL`; a link of an event is shown only when it has exactly this origin |

### What the answers mean

| Answer of the receiver | Delivery in Flow |
|---|---|
| `2xx` (also for a repeated id) | `sent` |
| `404` (the person never opened the chat window, or the endpoint has no secret) | `failed` with `not_found`, no retry; the next mail channel of the person gets the message (`fallback_reason: not_found`), the message stays on the task list, `failed_channels` names the channel |
| `503` (emergency stop at the receiver), no connection | tried again after 30 s, doubling, five attempts in all; then `failed` with `retryable` |
| `401` (secret or clock differ) | `failed` with `signature_refused`, no retry; alert `FlowNotificationSignatureRefused` (runbooks.md) |
| `429`, other `4xx`, a redirect | `failed` with the class of the status, no retry |

`flow notification redeliver <id>` sends a failed delivery again with the
same event id; the receiver shows an id once.

Checked against stand-ins only: no delivery was sent to a running assistant
module, and the compose services of the profile `flow-notice` were checked
statically, not started.

## Preference from the core (ADR 0153)

With `FLOW_PREFS_URL` flow-control reads `preferred_channel`,
`fallback_channel`, `fallback_after`, `quiet_hours` and `time_zone` of the
person with `GET /api/v1/preferences/{sub}` and the service account
`svc-flow-notify` (role `prefs-read`, audience `papaia-prefs`, effect `read`;
the token comes from the IdP adapter of `FLOW_STEP_TOKENS`). An answer is
kept at most 300 s and never stored.

In the add-on bundle this needs no setting:

- The manifest attaches `prefs` (generation 8), and flow-control reaches it
  only through the link `flow-prefs-link` on the internal network
  `flow-prefs`, under the address of the platform `http://prefs:8080`
  (W-16). `PAPAIA_FLOW_PREFS_URL` stays unset; set it to an empty value for
  a core without the profile `me`.
- The manifest declares `svc-flow-notify` under `service_accounts` with the
  read right only; the realm sync of the core creates the client and keeps
  its key in `$PAPAIA_CONFIG_DIR/security/service-accounts/svc-flow-notify/`.
  The persons responsible for it are `PAPAIA_FLOW_NOTIFY_OWNER` and
  `PAPAIA_FLOW_NOTIFY_DEPUTY`; they are also responsible for
  `svc-flow-events`, the account of runs no person starts (ADR 0209).
- `flow-pki-init` copies that key read-only into the folder of
  `FLOW_PREFS_IDENTITY_KEYS` (`flow-pki idp-account`, `kid` = RFC 7638
  thumbprint as the core registers it), apart from the keys of the service
  identities of workflows: no run acts as the account. The copy is made on
  every start; after `papaia-ctl service-account rotate svc-flow-notify`
  restart Flow. Without a key file every read fails closed and the defaults
  apply.
- `GET /api/v1/services` names the source in the stack: `prefs` with the
  state `connected` while the address is set, `absent` with "the defaults
  apply" otherwise. `connected` names the setting, not a live check: when
  `prefs` does not answer, flow-control logs `prefs unavailable` and the
  defaults apply.

Outside the bundle (development, another identity provider) the key lies
with the other identity keys under `FLOW_IDP_IDENTITY_KEYS`. Flow's
own channel list, quiet hours, digest and muting are not read then, and
Flow does not offer them (FLO-38-A5): set `FLOW_PREFS_URL` for flow-api
too (it is only a switch there). Then

- the group `notifications` is left out of the personal settings
  (`GET /me/settings`), and `PUT /me/settings/notifications` answers
  `404 unknown_group`;
- `GET /me/notification-preferences` shows only `locale`, `always` and
  `set_in_core` (the keys set in My area);
- `PUT /me/notification-preferences` with `channels`, `mute_info`,
  `quiet_hours` or `digest` is refused with `FLOW-API-INVALID-REQUEST`;
  `locale` alone is stored.

| Channel of `prefs` | Channel of Flow |
|---|---|
| `mail` | the first enabled channel of kind `mail` |
| `chat_window` | the channel of `FLOW_NOTIFY_CONVERSATION_CHANNEL` |

- The task list has every message at once.
- The preferred channel is due when its quiet hours end (`urgent` passes).
- The fallback channel is due `fallback_after` later (again outside the
  quiet hours). It is dropped (`suppressed`, `reacted`) when the person has
  opened the message or the task is decided; it is due at once when the
  preferred channel fails, without the retries of that channel. The
  delivery log names the way (`fallback_of`, `fallback_reason`).
- A preferred channel that is turned off hands over to the fallback channel
  at once; the message carries the warning `preferred_unavailable`.
- Every failed delivery (no address, a mail the kit refuses, a failure the
  worker reports) leaves `notification.failed` in the governance chain,
  every hand-over `notification.fallback`.
- Without an answer (`prefs` down, refused, malformed) the defaults of a
  person who never saved apply: the assistant if the channel is set, else
  mail, the other one after 10 minutes. After a failure `prefs` is not asked
  again for 30 s.

With `FLOW_INSTALLATION_NAME` and `FLOW_ME_NOTIFICATIONS_URL` a mail follows
the template of the kit: subject `Aufgabe: <Titel>` (`Task: <title>`), first
line `Aus Flow`, one link that needs sign-in, the reason and the link to the
notifications in My area in the footer. Title and text are Flow's built-in
lines; no value of a run goes out by mail. Flow does not set the sender: it is
the `from_name` of the mail connection or, in the stack, the mail exit of the
platform. A mail held by quiet hours does not yet carry the line "Verspätet
zugestellt; fällig war …" (follow-up).

## Quiet hours and digest

Persons choose both themselves (`PUT /me/notification-preferences`:
`quiet_hours`, `digest: off|daily`); the installation has no setting for
them. Quiet hours follow the operating calendar of the folder of the
workflow. A message of urgency `urgent` is due at once, and the task list is
never held back. A delivery that waits is `pending` with a later time, not
`held`.

## Channels

```sh
flow channel list
flow channel set chat --kind mail --connection team-mail --max-class internal --external
flow channel approve chat --reason "reviewed the connection"
flow channel disable chat --reason "provider outage"
```

A channel marked `external` hands messages to a service outside the
installation. It is in force only after a person with the right to approve
providers decided (`flow channel approve|reject`); while the four-eyes
setting of the platform is on (always under `kritis`) the proposer never
decides, while it is off the proposer may, flagged `selbstfreigabe`
(ADR 0205). Whatever ceiling it names, an external channel sends the text
of a message only up to the class `internal`, above it a pointer. A channel
that is not external is in force at once. The channel `mail` of
`FLOW_NOTIFY_MAIL_CONNECTION` is set at every start of flow-control and is
not external. `--kind webhook` takes a connection of the provider `http`.
The channel named by `FLOW_NOTIFY_WEBHOOK_NAME` is set at every start as
well and turned off when no connection is named; a channel of another name
keeps what its approval made it.

## Failed deliveries

```sh
flow notification list --state failed
flow notification redeliver <delivery>
flow notification mine
```

`flow dead-letter list` shows failed deliveries next to quarantined link
events, dropped events, runs in review and failed runs, each with the
operation that drives it again (docs/operations/recovery.md).

A delivery is listed with channel, state and error class, never with its
text. The alert `FlowNotificationsFailing` fires while failed deliveries
exist (runbooks.md). Texts and deliveries are erased with the payload of
their run; a person's erasure removes their messages.

## Deletion by the person

A person deletes the notifications sent to them in the personal area
(`POST /api/v1/me/data/notifications/erase`, a sign-in at most 300 s old;
ADR 0142). Their deliveries go, sent or not; the notification of the run
stays with the run. The governance entry `person.notifications_erased`
keeps the receipt id and the count; the block protocol copies it, so after a
restore of an older database the deliveries are deleted again before the
release (`flow-restore release`).
