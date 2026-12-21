---
adr: 0120
title: The assistant module as a notification channel inside the installation - an internal target by approval
status: Accepted
date: 2026-11-20
deciders:
  - WilhelmSebastian
tags:
  - notifications
  - providers
  - deployment
  - security
supersedes: null
superseded_by: null
---

# ADR 0120: The assistant module as a notification channel inside the installation - an internal target by approval

> Amended by ADR 0205 on 2026-12-16: the person who names the internal
> target of a channel is a second person while `approvals.four_eyes` is on;
> while it is off the proposer may name and approve it.

## Context

ADR 0119 gave notifications the channel kind `webhook`: one signed event per
delivery through the action `http/event@1` of the provider `http`. The
assistant module built the receiving side (`POST /hooks/flow` on its service
`assist-api`; its ADR 0034) and compared Flow's contract document with
Flow's code (its proposal 0008 to Flow). It found no contradiction and three
things the code does that the document did not say: the `webhook-id` is the
`id` of the envelope; the target must be a dotted, non-internal name with a
global address; and which person identifier is sent.

The second finding is a problem of its own. The assistant module normally
runs in the same installation and is reachable by a service name or a
private address only. The provider `http` refuses both (SE-33, T-06), so the
channel could reach the module only through the public address of the
installation: out through flow-egress and in again through the TLS proxy.

What must hold: flow-control opens no connection (ADR 0036, ADR 0053); a
workflow, its input and a connection can never name a host (SE-33); a second
person decides what leaves the rules (OP-52); nothing else of the provider
`http` is loosened.

Links of add-ons (ADR 0115) already have a scoped exemption of the
internal-host rule: the link bridge calls the address of the declaration a
second person approved, exactly, and the operator names the tool servers of
the bridge process (`FLOW_LINK_SERVERS`). Channels have had proposals with a
second person since ADR 0118 (migration `0026_channel_proposals.sql`).

## Decision

### 1. An internal target is one whole address in one spelling

`papaia_flow_providers.internal_target.canonical` gives
`scheme://host:port/path`: scheme `https` or `http`, the host in lower case,
the port always written, a path of plain segments (`/` when none). No user,
query or fragment; no loopback, link-local, unspecified or IPv6 literal and
not `localhost`. Every place stores, shows and compares this spelling, so
"the same address" is equality of text.

### 2. The channel names it, and a second person names it again

- `POST /notification-channels/{name}` takes the optional field
  `internal_target` for the kind `webhook` (never with `external: true`).
  Such a channel is **always a proposal**, also when it is not external and
  its ceiling is `internal`; a channel in force that has an internal target
  is changed only through a proposal, as is leaving the target. Migration
  `0028_channel_internal_target.sql` adds the column to
  `notification_channels` and `notification_channel_proposals` (NULL by
  default; a check keeps it to webhook channels that are not external).
- `POST /notification-channels/{name}/decision` takes `internal_target`. An
  approval holds only when it names the address of the proposal, letter for
  letter; one that names no address, another one, or an address for a
  proposal without one answers `409 FLOW-NOTIFY-CHANNEL-TARGET-CHANGED` and
  decides nothing. The comparison happens under the row lock of the
  proposal. This is the rule of ADR 0115 (a decision names the digest of the
  declaration) for one value: the second person cannot approve an address
  they did not read, and a proposal replaced between reading and deciding is
  not approved. The proposer never decides (unchanged).
- Clear text: an address `http://...` is admitted because the proposal and
  the approval both spell it; there is no further switch. Under the security
  profile `kritis` flow-control refuses such a proposal.
- The view: `GET /notification-channels` shows `internal_target` of the
  channel in force and of the proposal; `flow channel set
  --internal-target`, `flow channel approve --internal-target`. The entries
  `channel.proposed` and `channel.decided` of the governance chain carry the
  address.
- The channel that `FLOW_NOTIFY_WEBHOOK_NAME` names is written by the
  installation at every start and never has an internal target (the start
  clears it): an internal target comes from an approval only.

### 3. Three places must agree before a request leaves

1. **The approval** (flow-control): the row of the channel in force.
2. **The call**: `Notifications.claim` puts the address of the channel into
   the job of a delivery; `WorkerProtocol._delivery_call` hands it to the
   worker beside the call, and the worker passes it to the provider as the
   member `internal_target` of the action call - beside `input` and
   `connection`, not inside them. Only this path sets it: the claim of a
   step never carries it, the input of a step and the settings of a
   connection cannot, because they are other members of the call.
3. **The provider process**: `FLOW_HTTP_INTERNAL_TARGETS` lists the whole
   addresses this process may reach (the operator's part, like
   `FLOW_LINK_SERVERS` of a link bridge). Without the setting, or for an
   address not listed in exactly that spelling, the call fails with
   `forbidden` and nothing is sent.

Only the action `event` reads `internal_target`. `get` and `request` ignore
it and keep `check_base_url`; a connection whose `base_url` is an internal
name stays refused for every action, `event` included.

### 4. How the request leaves

The same envelope and the same Standard Webhooks signature as for any
webhook channel, with the secret `signing_secret` of the channel's
connection redeemed by one-time reference. The request goes straight to the
approved address: a client that reads no proxy from the environment, follows
no redirect and reads the answer up to 1 MiB. The event has no `path` (one
is `invalid_input`): the address is the approved one, whole. Over `http`
the connection must not carry a credential (`auth` other than `none` is
`forbidden`). An `https` target is checked against the CA file in
`FLOW_HTTP_INTERNAL_CA` when one is named, else against the trust store.

Under `kritis` the provider does not start with an `http` address in
`FLOW_HTTP_INTERNAL_TARGETS` or without `FLOW_HTTP_INTERNAL_CA`
(`security_profile`, and again in `InternalTargets.from_env`); a call that
names an `http` address is refused as well.

The connection of the channel is still a connection of the provider `http`
with an outside `base_url`; it is used when the channel has no internal
target. flow-control never opens the connection.

### 5. Deployment

> Amended by ADR 0199: in the add-on `provider-http` is always on and has a
> leg of flow-egress for its connections outside; the channel below keeps its
> own way through `flow-notice-out`.

flow-egress is not on the way: it is a `CONNECT` proxy for `https` to hosts
outside, and putting it on the shared network of the platform would give
every provider a road inside. Instead, following the relays `flow-idp-link`
and `flow-link-in`:

- `flow-notice-out` (profile `flow-notice`): the same relay image, no key,
  no file. It is on the shared network and on the internal network
  `flow-notice-out`, whose only other member is `provider-http`; it sends
  bytes to one address (`*_NOTICE_UPSTREAM`), listens on `*_NOTICE_PORT`
  and is known to the provider under `*_NOTICE_NAME`.
- `provider-http` gets `FLOW_HTTP_INTERNAL_TARGETS` and
  `FLOW_HTTP_INTERNAL_CA`. In the development stack it is the existing
  provider with one more network. The add-on ships it newly in the profile
  `flow-notice`: with its certificate, a signing secret of its own towards
  flow-ingress, the network `flow-p-http` shared with flow-worker and
  flow-ingress only - and **no leg of flow-egress and no proxy**, so outside
  the installation it reaches nothing.
- Settings with placeholders in both `.env.example` files;
  `docs/operations/notifications.md`, "Assistant module as a channel", says
  what both sides configure (`ASSIST_FLOW_NOTICE_SECRET`,
  `ASSIST_FLOW_CONSOLE_URL` there).

### 6. The answers of the receiver

The assistant module answers `2xx` (accepted, or a repeated id), `404`
(unknown person), `503` (emergency stop) and `401` (signature). Compared
with the outbox rules of ADR 0113 and ADR 0119:

| Answer | Delivery | Changed here |
|---|---|---|
| `2xx` | `sent` | no |
| `404` | `failed` with `not_found`, one attempt; the task-list entry stays, `failed_channels` names the channel, the chain has `notification.failed` | no |
| `503`, no connection | `retryable`: again after 30 s, doubling, five attempts; then `failed` | no |
| `401` | `failed` with **`signature_refused`**, one attempt | the code: before, `auth` |
| `429` | `failed` with `rate_limited`, one attempt | no |

The rule of ADR 0113 and ADR 0119 that a `429` is not retried **is kept**.
The assistant module does not answer `429`; a receiver that does is asking
for fewer requests, and the outbox has no rate per channel that a retry
would respect - an operator sends the delivery again. `Retry-After` is not
read, also not for `503`: the pause is the existing backoff.

`signature_refused` is set where the outcome is recorded, for a channel of
kind `webhook` whose provider reported the class `auth`. It has a gauge of
its own (`flow_notification_signature_refused`, failed deliveries with that
code), the alert `FlowNotificationSignatureRefused` and a runbook: the two
sides no longer share the secret, which is either a rotation half done or
someone else answering at the address.

### 7. The contract document

`docs/providers/notification-webhook.md` now states the three findings:

- the `webhook-id` equals the `id` of the envelope, and a receiver may
  refuse an event where it does not;
- the exact rule for targets (the rule of the provider `http`), and the
  internal target as the way to a receiver without such an address;
- **one person identifier**: `data.person` is Flow's person id, which is the
  id of the person at the identity provider (the claim `person_id`, ADR
  0069). The code sent exactly this before and sends it now
  (`notification_deliveries.person_id`); the `external_id` of the directory
  is never sent, and a test pins that. With the directory source `scim` the
  person id is the `externalId` the provisioning system pushed, which ADR
  0069 requires to be the id of the identity provider and which Flow cannot
  verify; where it is another value, that value is sent and the receiver may
  answer `404`.

### 8. Upstream documents

`addons-p01` and `core-p06` are regenerated from the local branches that
hold the applied changes (`feat/paperless-flow-link` at `2baddeb`,
`docs/flow-section-in-addon-manifest` at `ac0a76c`) and marked "applied on a
local branch, not pushed". The patch of `addons-p01` leaves out the relay
script and uses one line of context (see Consequences).

## Consequences

- **Positive**: the assistant module is reached inside the platform network
  without a public round trip; the exemption is one address per approval and
  cannot be widened by a workflow, a connection or a redirect; an operator
  sees a broken secret as its own alert.
- **Negative**: three places hold the address and must be changed together.
  A connection with an outside `base_url` is needed although an internal
  target never uses it. The provider `http` of the add-on's profile
  `flow-notice` is registered as the provider `http` but has no way out: its
  actions `get` and `request` fail there for every outside target.
- **Negative**: `flow-notice-out` is a fourth service on the shared network
  of the add-on, and `provider-http` of the development stack has a second
  network; the two static tests that named these sets were changed on
  purpose.
- **Neutral**: a delivery that failed with `auth` before this change keeps
  that code; new ones get `signature_refused`. The dead-letter view shows
  the code as its reason.
- **Neutral**: the tracked patch of `addons-p01` is not the whole change of
  its branch. Three lines of the full difference (two unchanged lines of
  the add-on, one line of the relay script that names an HTTP header) are
  kept out of this repository; the patch therefore has one line of
  context, no text after the hunk headers and not the file
  `paperless/flow-relay/relay.py`. The proposal names the file, its size and
  blob and the command that gives the full difference.

## Alternatives considered

- **A setting of the provider alone (`FLOW_HTTP_INTERNAL_TARGETS`) and an
  ordinary connection with an internal `base_url`** - rejected: every step
  of every workflow that may use the connection could then post to the
  receiver with `http/request`, with a path of its choice. The target must
  belong to the channel, not to a connection.
- **The marker in the settings of the connection** - rejected: the settings
  of a connection are what the approval of a connection covers, and a step
  uses the same connection.
- **A switch `allow_http` beside the address** - rejected: two values that
  must agree; the scheme in the approved address already says it, and the
  second person spells it.
- **A provider of its own for the channel (as the link bridge)** - rejected
  for now: a second manifest, certificate and registration for one action
  that the provider `http` already has, with the same signature code.
- **flow-egress on the shared network** - rejected: every provider with an
  approved connection would get a road to every service of the platform,
  and `http` targets cannot pass a `CONNECT` proxy.
- **flow-control posts the event itself** - rejected by ADR 0036 and ADR
  0053, as in ADR 0119.
- **Retry on `429`** - rejected, see decision 6.
- **Retry on `404`** (the person may open the chat later) - rejected: the
  assistant module chose `404` so that the operator sees it; the message is
  on the task list, and an operator sends it again with the same id.
- **The whole difference of the add-ons branch as the patch, with an
  exemption in the wording check** - rejected: the check has no exemptions
  for files, and a first one would be the way around it.

## Checked against stand-ins

- The receiver is a function of the tests that behaves like the endpoint of
  the assistant module (signature first, `401`; id and type, `422`; stop,
  `503`; unknown person, `404`; repeated id, `200`). **No delivery was sent
  to a running assistant module.**
- The provider `http` runs in the tests over mTLS and the worker protocol;
  the internal target is reached through a transport of the test, not a
  socket. The client that is built without a transport of the test (no
  proxy from the environment, the CA file) is not exercised by a test, and
  neither is TLS to an internal target.
- The secret reference of the call is handed out and redeemed by functions
  of the tests.
- The compose files, the key script and the alert rule are checked
  statically. No container of the profile `flow-notice` was started, the
  relay was not run, `promtool` was not run.
- The patches of the upstream documents apply to the named commits
  (`git apply --check` on an export of those commits); nothing of the other
  repositories was run.

## Open

- A run of the channel against a live assistant module, and the port of
  `assist-api` on the shared network (the default `assist-api:8080` of
  `*_NOTICE_UPSTREAM` is an assumption).
- One relay and one upstream per compose file; a second receiver inside
  needs a copy of the relay with its own network.
- The duplicate name question of the relays: when `*_NOTICE_NAME` is set to
  the name of the upstream itself (for a certificate of that name), the
  relay resolves a name that is also its own alias, as `flow-idp-link`
  does; not checked on a running stack.
- The assistant module's proposal 0008 is answered by this record and the
  changed contract document; the answer was not sent to that repository.
- An address in `FLOW_HTTP_INTERNAL_TARGETS` that no channel uses is not
  reported anywhere.
- Migration `0028_channel_internal_target.sql` is the next free number of
  the services runner on this branch and may be renumbered at the merge.

## References

- ADR 0113, ADR 0118, ADR 0119 (notifications, channels, webhook channel);
  ADR 0115 (links and their approved addresses); ADR 0069 (person id);
  ADR 0110 (security profile).
- `docs/providers/notification-webhook.md`,
  `docs/operations/notifications.md`, `docs/operations/runbooks.md`.
- Tests: `packages/flow-providers/tests/test_http_internal_target.py`,
  `packages/flow-services/tests/test_notification_internal_target.py`,
  `deploy/tests/test_notice_channel_static.py`.
