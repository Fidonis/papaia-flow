---
adr: 0136
title: Triggers and blocks of other add-ons come from the platform catalog
status: Accepted
date: 2026-11-21
deciders:
  - WilhelmSebastian
tags:
  - links
  - deployment
  - suite
supersedes: []
superseded_by: null
---

# ADR 0136: Triggers and blocks of other add-ons come from the platform catalog

> Changes the source of a link in the stack (ADR 0115 point 3, ADR 0118 point
> 5, ADR 0122 point 2). The registry, the decision of a second person, the
> receiver and the link bridge stay as decided there.
>
> Amended by ADR 0227 on 2026-12-30: an operation `via: rest` becomes a
> REST action that names its entry as `server` with its method and path
> (rule 7); flow-control hands the address of the entry over with each call.

## Context

An add-on offered events and actions to flows in a section `flow:` of its
manifest (ADR 0115). flow-control read copies of those manifests from a
directory an operator filled by hand, or from a directory of kept manifests
the core was asked to provide (ADR 0122). Each add-on therefore described
itself twice: once for Flow and once for every other module.

The platform now has one description: every add-on and core profile declares
`exposes:` with operations and events, and the core renders all of them into
the platform catalog `platform/services.json`. The contract package of the
platform ships the reader every module uses, so an invalid, new, changed or
vanished file behaves the same everywhere. A second source beside the catalog
is not allowed in the stack.

## Decision

1. **The catalog is the one source in the stack.** flow-control reads
   `$PAPAIA_CONFIG_DIR/platform/services.json` (`FLOW_PLATFORM_CATALOG`, the
   directory mounted read-only, never created from the bundle) with the reader
   of the contract package. The bundle no longer mounts or ships a directory
   of copied manifests; `PAPAIA_FLOW_ADDON_DIR` is gone. Only flow-control
   sees the catalog.
2. **One link per entry, nothing made up.** Every entry that declares
   operations or events becomes one link in the registry of ADR 0115: each
   operation one action (a block), each event one event (a trigger). Entries
   without either, user interfaces and the standard operations of a server
   give nothing. The link is named after the entry id (`.` and `_` become
   `-`); an id without such a name, ids that would share a name, names that
   collide and schemas that refer outside themselves are refused with one
   entry `link.invalid`, never merged or repaired. Such an entry has no
   declaration. That is not the same as "nothing changed": when the link of
   that name exists, the registry notes on it why the catalog gives no
   declaration at present (`source_unsound`, migration
   `0029_link_source_unsound.sql`), and rule 5 holds its actions. Flow's own
   entry (audience `flow`) is left out.
3. **An offer, never a permission.** A derived link is a proposal
   (`catalog:<link>` proposes, a person decides), exactly like a link of a
   section. Nothing of it is usable before the decision; the target keeps
   checking the rights of the person on every call.
4. **A decision is bound to the capabilities.** Every derived action and
   event carries `described`, the digest of the declared operation or event
   together with kind, audience and identity kinds of its entry (new optional
   field of the link schema). A changed capability changes the digest a
   decision approves. Address, state and approved callers of an entry are no
   part of it, so starting or stopping an add-on asks for no decision. The
   hash of the whole entry is not used for this reason: it changes with the
   state.
5. **No call with an earlier description.** A step that calls a capability
   of a derived link whose `described` differs from what the catalog
   declares now, or that the catalog no longer declares, gets no call
   (`FLOW-CAPABILITY-CHANGED`); unchanged capabilities stay usable. The rule
   follows what the catalog declares, not whether a decision is open: a
   person who rejects the changed declaration approves nothing, so the
   capability stays without a call after the rejection too. It is usable
   again when a new declaration is approved or when the catalog declares
   again what was approved. The same capabilities are left out of the
   catalogue of blocks, of the types of the link and of the registry that
   validation and planning use. A link that was approved from a copied
   manifest carries no `described`; once the catalog declares its name,
   none of its actions is called or offered before a person decided on the
   declaration of the catalog (migration, one decision per link). While the
   entry of a link gives no declaration (rule 2: a second entry of the same
   link name, a schema that refers outside itself, an operation or event
   that cannot be named, a declaration that is too large, an address in
   clear text under the profile kritis, an error while handling it), nothing
   says what the approved actions are now. Then **every** action of the
   approved declaration is without a call and is left out of catalogue,
   types and the registry of validation and planning, whoever proposed the
   approved declaration; the entry `link.invalid` carries `held: true`. No
   decision is offered, because there is no declaration a person could read;
   the mark is lifted by the pass in which the catalog declares the link
   again: the approved state (usable as approved), or a sound new state
   (a proposal, held by the comparison above until it is approved). An
   upgrade that changes a capability and brings something Flow cannot map,
   or a second add-on whose id shares the link name, therefore never keeps
   an earlier description in use. A link
   whose entry left the catalog is suspended as before and answers
   `FLOW-BLOCK-GONE`. Links of sections keep the rule of ADR 0115 (the
   approved declaration stays in force until the decision). Events are not
   held in this way: the receiver takes an event against the approved
   declaration until the decision, and data that no longer fits its schema
   is quarantined (see Open points).
6. **Three effects in the release model.** The catalog knows `read`, `write`,
   `send`, `delete` and `check`; release, risk and the environment rules of
   Flow know three. `delete` is rated as `write`, `check` as `read`. The
   declared effect is part of `described`, so a change between `write` and
   `delete` is a changed capability.
7. **How a block is called stays in the catalog.** A derived action names its
   entry as `server` and the operation as `tool`; address, method and path
   are read from the entry by whoever executes the call. The name of an
   operation is written in lower case in the type; the call keeps the
   spelling of the catalog.
8. **Sections stay for a delivery without a platform.** Stand-alone,
   `FLOW_ADDON_DIR` still brings workflow files, provider manifests (ADR 0068)
   and `flow:` sections. Both sources are handled in one pass of the
   registry, so neither suspends what the other declares; where both name a
   link the catalog comes first and the section is not read.
9. **Timing.** With a catalog the file pass of flow-control runs every 30 s
   and looks at the file each time (size, time, inode); a new entry is a
   proposal within 60 s of the end of the command that rendered it, without
   a restart. A file that is not valid changes nothing; a file that was
   never valid since the start, or that is not there at the first read of a
   process (flow-control restarted before the core rendered it), keeps the
   pass from running, so no link is taken for removed and no approval is
   lost. A file that disappears later keeps the last valid state. An empty
   catalog that is there is an answer: its entries are gone.
10. **The contract package is a dependency of the services.** Its wheel lies
    under `vendor/papaia-kit/<version>/` with its SHA-256 in
    `vendor/papaia-kit/kit.lock` and in `uv.lock`, as the check tool under
    `tools/kit` already does for the repository checks.

## Consequences

- Installing, upgrading or removing an add-on changes Flow's blocks and
  triggers without a file of Flow being touched. No code or configuration of
  Flow names an entry of the catalog; a static test searches source and
  bundle for the reference connections.
- An operator who copied manifests into `integration/papaia-flow/addons`
  removes the copies; the links of the same add-ons are proposed again under
  the names of their catalog entries and need a decision. Links whose
  sections are gone are suspended and retired as ADR 0115 describes.
- The proposals to the core about the section and about kept manifests
  (CORE-P06, CORE-P07 under `docs/upstream/`) are overtaken by the catalog
  and stay only as a record.

## Open points

- Executing a derived action (token for the audience of the entry, tool call
  or REST route from the catalog) is not part of this decision; the link
  bridge of ADR 0115 serves sections only. The token for the audience of the
  entry is decided in ADR 0196 (confirmed pairings, `azp`).
- A run that meets `FLOW-CAPABILITY-CHANGED` fails at the step with a typed
  error a workflow can catch. Holding the run until the approval and going on
  afterwards belongs to the handling of held runs.
- The editor shows the three effects of the release model; showing `delete`
  as its own mark needs the declared effect in the catalogue of blocks.
- An entry for service identities only becomes an action with the identity
  `service`, which the link model of ADR 0115 ties to a key of the
  connection. Which service account such a step uses is decided with the
  identities of runs.
- `flow-doctor` does not report the state of the catalog reader yet, nor
  the links whose entry gives no declaration (`source_unsound` is shown by
  `GET /links` and `GET /links/{link}` only).
- A catalog file that is not valid as a whole keeps the last valid state
  (rule 9); the hold of rule 5 is per entry of a valid file.
- Events of a derived link have no hold that corresponds to rule 5: a
  changed description of an event is a new proposal, and until the decision
  the receiver accepts the event against the approved declaration (data
  that does not fit is quarantined). Whether a changed event starts no run
  before the decision is settled together with the held runs and the
  identity of event runs.
