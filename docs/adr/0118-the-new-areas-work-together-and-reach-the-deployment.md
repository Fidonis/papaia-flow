---
adr: 0118
title: Notifications, bundles, links, recovery and limits work together and reach the deployment
status: Accepted
date: 2026-11-20
deciders:
  - WilhelmSebastian
tags:
  - api
  - deployment
  - operations
  - security
supersedes: null
superseded_by: null
---

# 0118. Notifications, bundles, links, recovery and limits work together and reach the deployment

> Amended by ADR 0186 on 2026-12-16: the proposer of a notification channel
> decides it while `approvals.four_eyes` is off (flagged `selbstfreigabe`);
> a second person decides it while the setting is on.

## Context

ADR 0113 to 0117 each added one area: notifications through an outbox,
versions and signed bundles, links of add-ons, recovery of runs, and
authoring tests with settings and limits. Each was built beside the others.
Their "open" sections name the seams: a bundle knows nothing of settings,
failure handlers or links; pins of settings and rate buckets are never
purged; a bulk retry passes the quotas; no compose file sets the new
settings; the command line and the tool endpoint lack most of the new
operations; channels can only be set by the environment.

## Decision

### The areas know each other

1. **Bundle (ADR 0114).** The format stays 2. `requires` gets two
   optional members, present only when not empty, so a bundle of a workflow
   without them keeps its bytes and its digest:
   `settings` (`workflow`, `name`, `type`) and `links` (`addon`, `types`).
   The defaults of settings travel in the signed definition text; values of
   an installation are never exported. The failure handler is named by the
   member `workflows` and the report member `missing_workflows` of the
   review fixes (ADR 0116): one mechanism, which also leaves out a handler
   that travels in the bundle. The import report adds `missing_links`
   (state of the link at the receiver, or `absent`) and `settings`. A
   missing link holds the import back like a missing provider action
   (`ready: false`); a missing handler is a finding and does not.
2. **Retention and erasure.** The pin of a run (`run_settings`) is deleted
   when the payload of the finished run is erased and when its metadata is
   dropped; an unfinished run keeps it. Rate buckets idle for 24 hours are
   deleted by the hourly purge; the erasure of a person deletes theirs.
3. **Quotas.** Bulk retry, bulk resume and the single resume count against
   the quotas like a start. A run a quota refuses is skipped with the code
   of the quota. A cancel never counts. One mechanism serves this
   decision and the amendment of ADR 0116: `LocalControl.start_run` and
   `resume_run`. A run an earlier call of the same retry already started is
   found again (by the key of the bulk command, or as the continuation of
   its run) and is neither counted nor refused.
4. **Templates.** `s1-failure-notice` (trigger `workflow@1`, `notify@1` with
   the redacted facts of the failed run; settings `owner_role`,
   `tell_starter`) and `s2-archive-note-in-crm` (trigger
   `paperless/document_added@1`, actions `crm/find_customer@1` and
   `crm/add_note@1`, `on_failure: failure-notice`; settings `clerk_role`,
   `note_prefix`), both with regression files (ADR 0093). `connection:` of a
   step stays a fixed name (ADR 0117); settings carry roles and texts.

### Deployment

5. Every setting of the five ADRs is set in the dev stack and in the add-on:
   `FLOW_CONSOLE_URL`, `FLOW_NOTIFY_*`, `FLOW_EXPORT_KEY`,
   `FLOW_FAILURE_HANDLER`, `FLOW_PUBLIC_URL`, `FLOW_WATCHDOG_*_S`,
   `FLOW_ADDON_DIR`, `FLOW_LINK_BRIDGES` (flow-control), `FLOW_API_RATE_*`
   (flow-api, 20 per second with a burst of 40 in the add-on),
   `FLOW_WORKER_NOTIFICATIONS=1` (flow-worker; the stand-in of `notify@1`
   left the dev stack), `FLOW_LINK_PORT=8446` (flow-ingress). The add-on
   takes them from `PAPAIA_FLOW_*` variables with placeholders in
   `.env.example`; the manifest asks for the address in notifications, the
   mail connection and the default failure handler.
6. **Key of bundles.** `flow-pki keys` writes `export.pem`; flow-control
   signs bundles with it (`FLOW_EXPORT_KEY`), not with the anchor key of the
   governance chain.
7. **Security profile `kritis`** additionally refuses: `FLOW_CONSOLE_URL`
   and `FLOW_PUBLIC_URL` that are not `https`; an address in
   `FLOW_LINK_BRIDGES` or `FLOW_LINK_SERVERS` that is not `https`;
   `FLOW_NOTIFY_MAIL_MAX_CLASS` above `internal`; flow-control (recognised by
   `FLOW_GOVERNANCE_KEY`) without an export key apart from the anchor key;
   flow-api (recognised by `FLOW_API_PORT`) without a rate limit. The
   defaults of the add-on pass. `flow-doctor` checks networks of providers,
   not settings; it is unchanged.
8. **Declarations of add-ons** are read from a directory of their own
   (`integration/papaia-flow/addons`, `PAPAIA_FLOW_ADDON_DIR`) that holds
   copies of `papaia-app.yaml` and schema files only. The configuration
   directory of an add-on is never mounted: it holds its environment file.
9. **Listener for events.** flow-ingress listens on `FLOW_LINK_PORT`; the
   relay `flow-link-in` (profile `flow-links`, same image and hardening as
   `flow-idp-link`) is the only other member of the internal network
   `flow-link-in` and the third service on the shared network. It relays
   bytes and holds no key.
10. **Link bridge.** `provider-link` (profile `flow-link`) is hosted like a
    shipped provider: one isolated network `flow-p-link` with flow-worker,
    flow-ingress and flow-egress, its own certificate and signing secret
    from flow-pki-init (issued for the add-on in `FLOW_LINK_ADDON`), the
    approved declaration from a read-only directory. flow-egress names the
    leg after the provider in `FLOW_EGRESS_LINK_PROVIDER` (`name_env` in
    `egress.json`): empty means no listener; the targets are the hosts of the
    approved connections of that provider, as for every provider.
11. **Alerts.** `FlowRunsStuck`, `FlowSchedulesMissed`,
    `FlowNotificationsFailing`, `FlowLinkEventsQuarantined`,
    `FlowQuotaRefusals`, `FlowApiRateLimited`, each with a runbook. The new
    gauge `flow_link_events{state}` counts events of add-ons that were not
    handed over; it names neither the add-on nor any content.

### Command line and tool endpoint

12. `flow notification list|redeliver|mine`, `flow channel
    list|set|approve|reject|disable`, `flow setting get|set|approve|reject`,
    `flow quota list|set`, `flow run bulk cancel|retry|resume`, `flow
    workflow dry-run|step-test`, `flow link discard`. Each is one call of the
    API.
13. Build tools `list_catalogue` (summaries, at most 50 per call; one type in
    full by name) and `import_draft` (drafts and the report; a bundle without
    a trusted signature is refused, the tool cannot accept it);
    `test_workflow` exists since ADR 0117. Use tool `list_notifications`:
    references to the caller's own notifications, at most 25, without the
    text; titles can carry values of events, so the answer is marked
    `content_trust: untrusted`.
14. `POST /links/{addon}/quarantine/{event}/discard` drops a quarantined
    event: the body is deleted at once, the row stays, the chain has
    `link.event_discard`.

### Channels over the API

15. `GET /notification-channels`, `POST /notification-channels/{name}`,
    `.../decision`, `.../disable` (migration `0026_channel_proposals.sql`).
    Whoever may register providers sets a channel; the connection must be an
    approved connection of the provider of its kind. A channel marked
    `external`, a ceiling above `internal`, and every change of a channel in
    force that has either is a proposal. A second person with the right to
    approve providers decides; the proposer never does
    (`FLOW-NOTIFY-CHANNEL-SAME-PERSON`). Until then the channel in force
    stays as it was. Turning a channel off takes one person. Chain:
    `channel.proposed`, `channel.configured`, `channel.decided`,
    `channel.disabled`, written in the transaction of the change.
16. **What `external` decides.** An external channel sends the text of a
    message only up to the class `internal`, whatever its ceiling says;
    above it a pointer. `external` is the default of the API and the command
    line. The channel `mail` of `FLOW_NOTIFY_MAIL_CONNECTION` is the
    operator's decision at deployment and not external: its ceiling is
    `FLOW_NOTIFY_MAIL_MAX_CLASS` as in ADR 0113 (under `kritis` at most
    `internal`).

## Rejected

- **Bundle format 3.** Every reader of format 2 would refuse every new
  bundle. Optional members cost an older reader only the bundles that use
  them (it refuses unknown members of the closed schema).
- **Handlers in the closure of a bundle.** A handler is an operating choice
  of the installation; importing the sender's would overwrite it.
- **Values of settings in a bundle.** They name roles and addresses of one
  installation.
- **Quotas waived for retries.** A bulk retry is the easiest way to start
  five hundred runs at once.
- **Mounting the configuration directory of add-ons into flow-control.** It
  would hand Flow the environment files of every add-on.
- **flow-ingress on the shared network.** It has the database role of the
  ingress; a relay without a key keeps it off that network.
- **One second person for every channel.** The channel of the environment
  and an internal channel with a ceiling of `internal` add no way out that
  the deployment did not already decide.
- **The text of notifications in a tool answer.** It can carry values of
  events; a reference is enough to point a person to Flow.

## Consequences

- A bundle with settings, a handler or link types is refused by an
  installation older than this decision.
- An installation that signed bundles with the anchor key signs with
  `export.pem` after the update; receivers accept the new key through their
  trust store (two persons) before they import again.
- A proposal of a channel stores who proposed it; like other approval
  records it is not removed by the erasure of a person.
- The dev stack no longer logs `notify@1` through a stand-in: messages reach
  the task list.
- The third service on the shared network is a deliberate change of the
  static test that named two.

Checked against stand-ins only, not on a live system: the compose files,
the key script and the alert rules are checked statically (no container was
started, `promtool` was not run); the link bridge, its certificate, the leg
of flow-egress and the relay were not run as processes; channels are
delivered against the stand-in of the mail server of ADR 0113; template
`s2` runs against stand-in declarations of an archive and a CRM whose output
fields (`count`, `customer_id`) are assumed.

## Brought together with ADR 0119 and the review fixes

The second round (ADR 0119) and the fixes of a correctness review were
written beside this record. Where both solved the same thing one mechanism
is kept:

- **Failure handler in a bundle**: `requires.workflows` and
  `missing_workflows` of the review fixes (they leave out a handler that
  travels in the bundle and also name `requires.channels`); the members
  `handlers` and `missing_handlers` of this record are gone.
- **Buckets of the rate limit**: `limits.purge_buckets`, `erase_person` and
  `of_person` of the review fixes (purge counted per part of the control
  round, the bucket in the subject export); this record's copies are gone.
- **Pins**: `workflow_settings.drop_pins` of this record, called for erased
  payloads and dropped metadata; the second delete of the review fixes in
  `drop_side_rows` is gone. A run continued at its failed step keeps the
  pin of its first attempt (review fixes).
- **Report of an import**: `settings` does not repeat a default of type
  `person`; such a default is counted under `unknown_persons`.
- **Channels**: `POST /notification-channels` takes the kind `webhook` with
  a connection of the provider `http`. A start of flow-control turns off
  only the webhook channel `FLOW_NOTIFY_WEBHOOK_NAME` names, so a channel
  approved over the API stays in force. The text ceiling of an external
  channel applies beside the pointer rules of ADR 0119.
- The migration of channel proposals is `0026_channel_proposals.sql`.
- **Deployment**: `FLOW_NOTIFY_WEBHOOK_CONNECTION`, `_NAME`, `_MAX_CLASS`
  and `FLOW_FAILURE_HANDLER_BURST`, `_WINDOW_S` reach flow-control in both
  stacks; `kritis` refuses a webhook ceiling above `internal`. In the
  development stack the provider `http` gets a signing secret of its own
  and the network of flow-ingress to redeem the secret of a signed event;
  the static test that named the members of that network was changed for
  it. The add-on ships no `http` provider. Checked statically only.
- `flow dead-letter list` and `flow channel set --kind webhook`.

## Open

- TLS on the listener for events of add-ons; today the events are signed,
  the relay carries HTTP inside the platform network.
- The listener binds every network of flow-ingress, not only
  `flow-link-in`; a provider on one of them reaches the port, and only the
  signature of the link decides what is accepted.
- One link bridge per compose file; a second add-on with actions needs a
  copy of the service and its network. No scrape job for `provider-link`.
- The core keeping a directory of manifests (proposal CORE-P07); until then
  the operator copies the files.
- `flow_api.imports` and the origin of an imported deployment keep the id of
  the importer; proposals and approvals of channels keep theirs.
- A web console behind `FLOW_CONSOLE_URL`.
- No `flow` command for the capture of samples from a run.

## References

- ADR 0113, 0114, 0115, 0116, 0117; ADR 0093 (templates), ADR 0098
  (egress channels), ADR 0110 (security profile).
- `docs/operations/notifications.md`, `bundles.md`, `links.md`,
  `recovery.md`, `limits.md`, `security-profile.md`, `runbooks.md`.
- Tests: `packages/flow-release/tests/test_bundle_requirements.py`,
  `packages/flow-services/tests/test_wiring_*.py`,
  `deploy/tests/test_wiring_areas_static.py`.
