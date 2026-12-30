---
adr: 0115
title: Links of add-ons - declared events and actions as trigger and step types
status: Accepted
date: 2026-11-20
deciders:
  - WilhelmSebastian
tags:
  - providers
  - add-ons
  - ingress
  - api
supersedes: null
superseded_by: null
---

# ADR 0115: Links of add-ons - declared events and actions as trigger and step types

> Amended by ADR 0198 on 2026-12-19: an `https` address inside the
> installation (a single service name) is checked against the CA bundle of the
> platform PKI (`FLOW_LINK_PLATFORM_CA`) and nothing else; without it such an
> address gets no call, and a refused certificate fails the step with a TLS
> error instead of a retry.
>
> Amended by ADR 0228 on 2026-12-30: a string field declared with
> `contentEncoding: base64` also takes an artifact of the run.

## Context

An add-on brings an application into the platform. To use it in a workflow
someone had to write a provider (ADR 0079) or wire generic steps by hand.
Most applications need less: they can call an address when something
happened, and they offer a tool server or an HTTP interface. OP-108 asks
that an add-on can bring its integration along and that its removal does not
leave workflows calling into nothing; OP-52 asks that foreign integrations
enter only by approval.

The rules that must hold: second-person approval, data classes, `trust:
untrusted` for event data, RBAC, and flow-control interprets no foreign data
beyond what it does today.

## Decision

1. **Declaration.** An add-on declares a section `flow:` in its manifest
   `papaia-app.yaml`: `api: 1`, `source: urn:papaia:addon:<name>`, `events`
   (delivery `webhook`, auth `hmac`, format `plain` with a `map` or
   `cloudevents`, data schema, data class hint) and `actions` (`via: tools`
   or `rest`, `identity: person` or `service`, effect, repeatability with
   the default `at_most_once`, schemas, `data_class_max`, timeout). Schema:
   `link.v1.schema.json` in flow-contract-core.
2. **Link registry.** `flow_api.links` (migration `0022_addon_links.sql`)
   with the states `proposed`, `active`, `suspended`, `retired`.
   flow-control's file pass reads `FLOW_ADDON_DIR/<add-on>/papaia-app.yaml`.
   A new or changed section is a proposal; the proposer is the file
   (`file:addon/<add-on>/papaia-app.yaml`, as in ADR 0068). A person with
   the right to approve providers decides; while a change is pending the
   approved declaration stays in force.
3. **An approved link is a provider registration.** On approval the
   declaration is turned into a provider manifest and registered as
   accepted in the same transaction (`registered_by = link:<add-on>`).
   Validation, plan, lock file, subscriptions, deduplication, rate limit,
   backlog and the worker protocol are the existing ones. A link that was
   never approved has no provider row; the registry used for validation,
   plan and catalogue leaves out the types of every link that is not
   active.
4. **Type names.** `<add-on with - as _>/<name with . and - as _>@<version>`,
   because provider and capability names of the contract are
   `[a-z][a-z0-9_]*`. The type pattern of a definition now allows `_` in the
   provider part. Names that collide under the rule are refused.
5. **Receiver.** `POST /links/{add-on}/events/{event}` on a second listener
   of flow-ingress (`FLOW_LINK_PORT`): HMAC over the body with the profile
   of the provider contract, five minutes of tolerance. `401` without a
   valid signature (nothing stored); `403` for a foreign source, an
   undeclared event or a link never approved (a row without the body, put
   on the governance chain by flow-control as `link.event_refused`); `410`
   for a suspended link (event kept) and a retired one (nothing kept);
   `202` otherwise. One envelope per active subscription goes through
   `PgIngress.deliver` with the subscription's own source, so deduplication,
   rate limit and backlog stay per subscription; the envelope carries the
   extension `flowlink` and, as always, `flowtaint: untrusted`.
6. **Quarantine.** A body that does not map or data that violates the
   declared schema answers `202` with `quarantined` and is kept in
   `flow_api.link_events` for 30 days. An administrator asks for a replay;
   the receiver handles the event again against the declaration then in
   force. flow-control never reads the body.
7. **The map** of a plain event uses Flow's expression language in its
   sandbox, with the root `input` (`input.body`, `input.headers` without
   signature and credentials). The set of roots is unchanged.
8. **Signing secret.** Set by an administrator through the API (`POST
   /links/{add-on}/secret`, value marked secret, base64 of at least 32
   bytes), stored in the built-in secret store under the connection name
   `flow-link-<add-on>`; the secret before stays valid once. flow-ingress
   asks flow-control for it over mTLS with its service certificate
   (`/control/v1/link-secrets`) and keeps it in memory for 60 seconds.
9. **Actions** run through the link bridge
   (`papaia_flow_providers.link_bridge`, `FLOW_PROVIDER=link`): a tool call
   of the add-on's tool server or one HTTP request with a fixed path, no
   redirects. `identity: person` forwards the step token; `identity:
   service` uses a key of the step's connection, redeemed by one-time
   reference.
10. **Refusals.** The release analysis refuses a `service` action in a step
    with a person's rights (`FLOW-REL-LINK-IDENTITY`) and a workflow above
    `data_class_max` (`FLOW-REL-LINK-DATA-CLASS`). flow-control checks
    again at every claim and also refuses steps of a link that is not
    active; the step fails with `permanent` and
    `error.detail = {class, code}` (`link_suspended`, `link_data_class`,
    `link_identity`), which `try@1` catches.
11. **Removal.** When the add-on or its section is gone the link is
    suspended with the reason `removed` and the list of affected workflows;
    after seven days it is retired and its subscriptions end. A proposal
    that was never approved is withdrawn. An add-on that returns is a new
    proposal. One administrator can suspend a link at once; resuming is a
    decision by another person.
12. **Catalogue.** `GET /catalogue` lists every usable trigger and step
    type (built in, accepted providers, active links) with titles, schemas,
    effect, identity, data class and origin.
13. **Interfaces.** API: `GET /links`, `GET /links/{add-on}`, `POST
    /links/{add-on}/decision`, `/suspend`, `/secret`, `GET
    /links/{add-on}/quarantine`, `POST
    /links/{add-on}/quarantine/{event}/replay`, `GET /catalogue`. CLI:
    `flow link list|show|approve|reject|suspend|secret|quarantine|replay`,
    `flow catalogue`. Governance: `link.proposed`, `link.invalid`,
    `link.decided`, `link.suspended`, `link.retired`, `link.withdrawn`,
    `link.secret_set`, `link.event_replay`, `link.event_refused`.

## Rejected

- **Types named `<add-on>/document.added@1`** as the task text wrote them:
  dots and hyphens are not part of provider and capability names; widening
  those would touch the contract, the scopes of step tokens and the lock
  file.
- **A map with bare roots `body` and `headers`:** the roots of the
  expression language are pinned; a new root is a change of the language.
- **One source per add-on in the event path:** deduplication, rate limit
  and backlog are per subscription with its own source; a shared source
  would let one workflow's backlog drop another's events.
- **The receiver in flow-control or flow-api:** both would parse foreign
  bodies. flow-ingress already does.
- **Signing secrets as files of flow-ingress** (as for providers): an
  operator would handle secret files per add-on by hand; the secret store
  already has rotation and governance.
- **A replay lock on `webhook-id`:** a repeated delivery of the same event
  is answered `202 duplicate` by the deduplication of the event path;
  a second lock adds state and no protection. (Revised by amendment 4:
  that holds for what is handed over, not for refused and quarantined
  deliveries, which left a row each time.)
- **Auto-approval of declarations from the curated catalogue:** OP-52.

## Consequences

- An application becomes usable in workflows with a section of YAML and
  one approval; no provider code.
- The provider part of a type name may contain `_` (additive).
- `CapabilityDescriptor` carries `identity` and `data_class_max`
  (not hashed, additive).
- flow-ingress gets a second, HMAC-only listener and reads
  `flow_api.links`; its role gets the grants of `links.ingress_grants`.
- A step refused by flow-control exposes the reason under
  `error.detail.class`, not `error.class`, like the existing refusal
  `connection`.
- New migration `0022_addon_links.sql` of the services runner.
- New error codes: `FLOW-LINK-NOT-PROPOSED`, `FLOW-LINK-SAME-PERSON`,
  `FLOW-LINK-NOT-ACTIVE`, `FLOW-LINK-NOT-QUARANTINED`,
  `FLOW-LINK-SUSPENDED`, `FLOW-LINK-DATA-CLASS`, `FLOW-LINK-IDENTITY`,
  `FLOW-REL-LINK-IDENTITY`, `FLOW-REL-LINK-DATA-CLASS`.

## Checked against stand-ins only

- The sender (document archive) and the tool server of the CRM are
  stand-ins in the tests (`link_support.py`); no real application sent an
  event or took a call.
- The one-time secret reference of a `service` action is a stand-in in the
  end-to-end test; the bridge's redemption path is the SDK's.
- The second listener of flow-ingress, the `link` branch of the provider
  host and the wiring in flow-control are process entry points without a
  test of their own; the receiver, the secret relay (over mTLS), the
  bridge and the registry they wire are tested.
- The upstream patches apply to the named commits; no core and no add-on
  was run with them.

## Open

- REST actions have no path parameters and no response mapping.
- A replayed plain event has no headers.
- The bridge reads the approved declaration from a file; after an approved
  change it is restarted by hand. The core does not start bridges.
- `FLOW_LINK_BRIDGES` is read at approval; a changed address needs a new
  decision or a provider update.
- Provider files of an add-on (ADR 0068) are not retired with it; only its
  link is.
- No form for links in the editor; no build tool in the MCP endpoint.
- The quarantine has no `discard` command; rows expire after 30 days.
- No metric for refused and quarantined events.
- Events delivered while a link is suspended are kept but not replayed by
  themselves when it returns.

## Amendments after the security review

1. **Reading a manifest is bounded.** A manifest that uses YAML aliases and
   has the section is not built into data and counts as not sound
   (`link.invalid`, reason `alias`); aliases in a manifest without the
   section stay none of Flow's business. Manifest and schema files are read
   up to their size limit only (1 MiB, 256 KiB). The canonical form of a
   resolved declaration has a limit of its own (512 KiB, reason
   `too_large`). The name of an add-on has at most 53 characters, in the
   name rule, in the `source` pattern of `link.v1.schema.json` and in the
   table: with the prefix `flow-link-` it is a connection name of the
   secret store (63). The table was right, so there is no new migration.
   The files are read off the event loop; a pass waits five seconds for
   them, answers `busy` after that and suspends nothing; the read goes on
   and a later pass takes its result, it is never started twice. An error
   in one add-on is that add-on's alone (`link.invalid`, reason `error`,
   outcome `error`), and an error of the whole link pass never keeps the
   workflow files of the directory unread (outcome `link.error`).
   Rejected: the strict reader of definitions for the whole manifest; the
   manifest belongs to the core and its other sections may use what that
   reader refuses (keys that are no strings, YAML 1.1 scalars).
2. **A declared schema never reads outside itself.** A reference in a
   declared schema (`$ref`, `$dynamicRef`) that is not local (`#...`) makes
   the declaration not sound, for inline schemas and for schema files after
   they were inlined. Where data is checked against a declared schema
   (receiver, link bridge) the validator has a registry that retrieves
   nothing: a schema that still refers outside admits nothing (`schema:
   unusable`) and no file or address is read. The same holds for the
   schemas a definition carries (`papaia_flow_definition.closed_schema`):
   `validate@1`, the form of an approval, the schema of a language model
   answer at the call and in the evaluation, and the input schema of a
   typed start tool. A reference out of such a schema is a violation
   (`$ref`) whatever the value; none of these places needs references to
   another document. A test keeps new validators of foreign schemas on
   that module.
3. **A decision names the declaration.** `POST /links/{add-on}/decision`
   requires `declaration_digest`; flow-control compares it under the row
   lock with the digest the decision is about (the proposal, or the
   approved declaration when a suspended link is resumed; shown as
   `decision_digest` of the link). A mismatch answers `409
   FLOW-LINK-DECLARATION-CHANGED` and decides nothing, for approvals and
   rejections. `flow link approve|reject` take `--digest`, the value `flow
   link show` printed. The field is required although the call existed
   before: a decision without it is exactly the defect, and the call was
   never released.
4. **Receiver** (replaces what decision 5 says about the signature and the
   answers `401` and `404`):
   - *The signature binds add-on and event.* The signed content is
     `<webhook-id>.<webhook-timestamp>.<add-on>/<event>`, one line feed
     and the body (`signing.sign(..., bound=)`, `verify(..., bound=)`;
     HMAC-SHA256, header `webhook-signature: v1,<base64>` as before).
     Before, a captured delivery of a `plain` event could be posted to
     another event of the same add-on within the tolerance. A signature
     over id, timestamp and body alone no longer verifies. The line feed
     cannot be part of a name, so name and body never run into each other;
     the profile of providers is unchanged.
   - *Uniform answer.* An add-on or event name nobody knows, or one that
     is no name at all, answers `401 {"reason": "signature"}` with the
     same status, body and headers as a wrong signature. There is no
     `404`. A MAC is computed in both cases (against a random key of the
     process where there is no secret). The duration is not made equal:
     for a link that exists the kept secret is looked up, and asked from
     flow-control when it is not kept; this was not measured.
   - *Repeated deliveries.* Before a signed delivery is handled, the
     receiver looks its `webhook-id` up among the rows of the add-on of
     the last ten minutes (twice the tolerance of the timestamp;
     `flow_api.link_events`, new index in migration
     `0027_link_event_ids.sql`): a delivery that was refused or
     quarantined gets the answer of the first time and leaves no second
     row. The row is written under an advisory lock per add-on and
     message id, so two arrivals at the same moment leave one row. What
     was handed over is still recognised by the event path. The store is
     the table, not memory: it holds for every instance of flow-ingress
     and across a restart.
   - *Refreshing the secret.* A wrong signature drops the kept secret of
     a link only when it was asked for more than ten seconds ago, an
     unanswered question to flow-control is repeated after ten seconds at
     the earliest, the secret of an add-on without a link is never asked
     for, and the memory holds at most 1,024 add-ons. A changed secret is
     therefore seen after at most ten seconds once a delivery signed with
     it arrives (60 seconds without one).
   - *Octets.* Event name, reason, detail and message id of a kept row
     are cut by octets of UTF-8, as the table counts; the place of a
     schema violation names keys of the event data, and keys outside
     ASCII made the insert fail (`500`) instead of a quarantine.
5. **What is not known is refused at the claim.** `Links.refusal` answered
   "no objection" for an action the approved declaration does not hold and
   for a run whose data class is no known class. Both are refused now:
   `link_action` (`FLOW-LINK-ACTION-NOT-DECLARED`, new) and
   `link_data_class`. This is also the answer to the bridge that serves
   the declaration file it read at its start: the bridge is not made to
   read again; flow-control refuses the step at the claim once the approved
   declaration no longer holds the action, whatever a bridge still serves.
6. **No token of a person in clear text.** A declaration whose `via: rest`
   action with `identity: person` names an address `http://` is no
   proposal (`link.invalid`, reason `clear_text`), and the bridge refuses
   to start with such a declaration or with a tool server `http://` for
   such an action. Under the profile `kritis` both hold for every action
   (`Links.strict` in flow-control, `FLOW_SECURITY_PROFILE` in the bridge).
   A link approved before with such an address keeps its row; its bridge
   no longer starts.
7. **The bridge reads an answer up to its limit.** The REST answer was
   taken whole before its size was looked at. It is read as a stream and
   dropped at 1 MiB (`permanent`); an answer that announces more is not
   read. Checked against a stand-in that never stops sending. The client
   of tool servers (ADR 0075), which the link bridge and the tool bridge
   share, reads an answer the same way (`mcp_bridge.ANSWER_MAX_BYTES`,
   1 MiB per answer, JSON or event stream; a longer one is `permanent`).
