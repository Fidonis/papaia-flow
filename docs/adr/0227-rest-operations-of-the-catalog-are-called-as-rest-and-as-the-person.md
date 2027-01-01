---
adr: 0227
title: REST operations of the catalog are called as REST and as the person
status: Proposed
date: 2026-12-30
deciders:
  - WilhelmSebastian
tags:
  - links
  - security
  - suite
supersedes: []
superseded_by: null
---

# ADR 0227: REST operations of the catalog are called as REST and as the person

> Amended by ADR 0239 on 2027-01-01: point 6 admits a service account for an
> entry that offers service identities only, under conditions that ADR
> names.

> Takes up the first open point of ADR 0136 (executing a derived action:
> REST route from the catalog) and amends rule 7 there. Amends ADR 0196
> point 5 for REST operations only. ADR 0115 (link bridge), ADR 0157
> (idempotency key of a step), ADR 0159, ADR 0180 and ADR 0199 hold as they
> are.

## Context

Since ADR 0136 every operation of the platform catalog becomes an action of
a link. The derivation wrote every action as a tool call (`via: tools`,
the entry as `server`, the operation as `tool`), also an operation the
catalog declares `via: rest` with a method and a path. The link bridge then
opened an MCP session at the address the operator typed into
`FLOW_LINK_SERVERS`, which a REST interface does not answer. Such a block
was offered and approved, and every call failed.

A module of apps now offers a REST route that a workflow is meant to call
as the person the run acts for: an operation `assign_entry` (`POST
/api/v1/apps/{app}/tables/{table}/entries/{entry}/assignment`) that assigns
an entry of an app to a person or takes it back. The route takes only the
exchanged token of a run (`azp` `flow-engine`, exactly its own audience,
groups in the token) and needs the data class of the run in the body: it
starts its check from that class, so a lower value would weaken its rule
against writing down. Four things were missing in Flow: calling REST
operations as REST, an address that does not have to be typed by hand, an
idempotency key for those calls, and a class of the run that the author
cannot set.

## Decision

1. **A REST operation is a REST action of its entry.** An operation `via:
   rest` of the catalog becomes an action `via: rest` that names its entry
   as `server` and carries the declared `method` and `path` and the
   operation's name as `operation`; it has no `tool` and no `base_url`.
   Method and path are part of the capability (`described` already covers
   them, ADR 0136 rule 4); the address is not. The link schema accepts a
   REST action with either `base_url` (a `flow:` section, ADR 0115) or
   `server` (the catalog), never both and never `tool`.
2. **The address comes with the call.** flow-control is the only process
   that reads the catalog (ADR 0136 rule 1). At the claim of a step of an
   approved REST action that names a `server`, it names the address of the
   entry as the catalog states it now (`address` of the claim, beside
   `internal_target` of ADR 0120); the worker hands it to the bridge as
   `address` of the call. A name in `FLOW_LINK_SERVERS` wins, as
   `FLOW_OIDC_RESOURCES` wins over the catalog in ADR 0196, so an operator
   can point the bridge at a TLS front of the module. Without either,
   nothing is sent (`permanent`, "no address"). The address is checked by
   the bridge before anything is sent: `http` or `https`, a host, no user
   information, no query, no fragment. A test run's reading step gets the
   address in its job the same way.
3. **Clear text stays refused.** An address `http://` never carries a
   person's token, and under `kritis` nothing (ADR 0115, review finding 9).
   For an address of the catalog this is checked at the call; for an
   address in `FLOW_LINK_SERVERS` at the start of the bridge, as for tool
   servers. An `https` address whose host is one service name is checked
   against the platform CA alone (ADR 0198).
4. **Path fields.** A segment `{name}` of the path is filled from the input
   field `name`, which the input schema must declare and require (else the
   entry gives no declaration, reason `source`). A value is a string or an
   integer of at most 256 characters, not empty, `.` or `..`, without `/`,
   `\` or control characters (many servers decode an encoded slash before
   they route), and is percent-encoded as one segment: it can add no
   segment, query or fragment and never change the address. The field leaves the body. The
   rest of the input is the JSON body (`POST`, `PUT`, `PATCH`) or the query
   of a reading method (`GET`, `DELETE`, scalar values only), as for every
   REST action.
5. **The class of the run is Flow's.** A top-level property `data_class` of
   the input schema of a REST operation is a field Flow fills
   (`run_fields: [data_class]` of the action). It leaves the schema the
   author fills, so with `additionalProperties: false` a value in the
   definition is refused when it is checked. flow-control writes the data
   class of the workflow into the input of the handed call, over any value
   the input holds; the stored call stays as planned. The bridge checks the
   input without the field against the schema and refuses a call whose
   field holds no data class (`permanent`, nothing sent).
6. **As the person, never as a service account.** A REST action of a
   catalog link gets no call when the run's step acts as a service identity
   (`run_as` `service`, or the service section of ADR 0092), or when the
   entry offers the operation to service identities only:
   `FLOW-LINK-PERSON-ONLY`, before a token is asked for. A run as the
   caller or as the owner (ADR 0214) carries the person's token exchanged
   for the entry's audience with `azp` `flow-engine` (ADR 0196). Flow asks
   for the client scope of that audience (`aud-<audience>`) and nothing
   else; whether the person's groups are in the token is the configuration
   of that scope in the realm, which the core keeps. Tool calls keep
   ADR 0196 point 5 (the template of the knowledge base reads as a service
   identity).
7. **One key per step.** The call carries the idempotency key of the step,
   `<run>:<step>:0` without a declared key, the same in every attempt and
   after a held run goes on (ADR 0157), as `Idempotency-Key`. A REST
   operation declared `retry: idempotent` is still repeated only when the
   step declares a key or a retry; the planner decides as for every action.
8. **Taking a link apart.** The expression function `entryLink(link)`
   gives `{app, page, entry}` of the address of an entry of an app,
   `<origin>/a/<app>/<page>/<entry>`, and fails on anything else. The table
   is no part of that address; it is a setting of the workflow or a field
   of the hand-over. A function was chosen over fields of every hand-over:
   it serves every app that already hands over its link, and the parts are
   checked again by the schema of the step and by the target.

## Consequences

- A REST operation of a module works in a workflow once the pairing
  `flow-engine` → its audience is confirmed, its link is approved, and the
  bridge of the link reaches the address over `https`.
- An approved catalog link whose REST operations were derived as tool calls
  gets a new declaration with the next pass and is a new proposal; the
  descriptions are unchanged, so nothing approved is held (ADR 0136 rule
  5). Its blocks keep their types; the REST blocks call for the first time.
- An entry whose path names a field its input does not require is no
  longer a link (`link.invalid`, reason `source`).
- The release at install (ADR 0122, ADR 0174) cannot see the address of a
  REST action of the catalog, so it counts as leaving the installation
  (`egress:<name>`): such a function stays a proposal until a person
  releases it.
- The provider contract's `ActionCall` gains no field: `address`, like
  `internal_target`, is read by the link bridge only.
- Foreign content stays data (ADR 0159): a value from a trigger or a model
  answer may fill a path field, but only as one segment below the declared
  route at the address flow-control names; the target checks the person's
  rights on that entry.
- A test run never writes: flow-api's walk answers a writing step without a
  call, flow-control never queues it as a read, and the bridge refuses a
  writing action under a grant of a test run (ADR 0180).
- Egress is unchanged: the bridge leaves through flow-egress, and a target
  inside the installation is reached only where the platform joins it to
  the bridge's network or allows it at its exit (ADR 0198, ADR 0199).

## Open points

- A module that needs the person's groups in the token (Studio refuses a
  token without them, `groups_missing`) depends on the core mapping the
  groups into the client scope of its audience. Flow neither adds nor
  checks them.
- A tool call of the catalog (`via: tools`) still sends no idempotency
  key: MCP has no field for it in the platform contract.
- A compensation that names a REST action of the catalog gets neither the
  address nor the class of the run, so it fails before anything is sent.
- After the new declaration of a link is approved, the operator writes
  `declaration.json` again and restarts the bridge (as for every changed
  declaration).

- The platform renders the address of a module's REST entry as `http://`
  in the profile `standard`. The bridge refuses the person's token there,
  so such a step fails until the module is reached over `https` (a TLS
  front with a certificate of the platform PKI, named in
  `FLOW_LINK_SERVERS` or rendered by the core). The core needs to offer
  that front, as it does for the search server (ADR 0198).
- The compose file holds one link bridge; a module of apps beside another
  add-on with actions needs its own bridge and network (open point of
  ADR 0118). The platform has to join the module's front to that network.
- A REST answer is passed on as `{status, body}`; the output schema of the
  operation is not applied to it yet.

## Alternatives considered

- **The address in the approved declaration as `base_url`.** Rejected: an
  `http` address of the `standard` profile makes the whole declaration
  unsound (ADR 0115), so every action of the entry would be held, reads
  included; and an address is no capability (ADR 0136 rule 4).
- **The bridge reads the catalog itself.** Rejected: a second reader of the
  catalog beside flow-control (ADR 0136 rule 1), and a mount the bridge
  does not need.
- **Fields of every hand-over instead of `entryLink`.** Rejected for now:
  every app would declare the same three fields; the function needs no
  change in an app.
- **Applying "only as a person" to tool calls too.** Rejected: it would
  stop the shipped template of the knowledge base, which reads as a
  service identity under ADR 0196 point 5.

## References

- ADR 0056, ADR 0092, ADR 0115, ADR 0118, ADR 0120, ADR 0136, ADR 0157,
  ADR 0159, ADR 0180, ADR 0196, ADR 0198, ADR 0199, ADR 0214
- Catalog contract of the platform, operation fields `via`, `method`, `path`
