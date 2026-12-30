---
adr: 0230
title: A provider may declare that it needs the context of the run
status: Proposed
date: 2026-12-30
deciders:
  - WilhelmSebastian
tags:
  - providers
  - contract
  - identity
  - privacy
supersedes: []
superseded_by: null
---

# ADR 0230: A provider may declare that it needs the context of the run

> Additive change of the provider contract `v1alpha` (ADR 0008, ADR 0009).
> Builds on ADR 0116 (chain of a continued run), ADR 0125, ADR 0133 (named
> identity of a run), ADR 0180 (test runs) and ADR 0100 (maintenance change).
> ADR 0056 (context assertion) and ADR 0209 hold as they are.

## Context

An action call names `execution_id`, `idempotency_key`, `deadline`, the input
and the connection. It does not say which workflow calls and whom the run
acts as. A provider that holds data of one trigger event, such as the sender
of a message, cannot check that the calling run may have it: Flow delivers an
event to every active subscription, a second workflow can name the same
reference in its input, and the idempotency key is chosen by the author.

The context assertion of ADR 0056 names workflow and subject, but it travels
only with an exchanged token to a provider with an audience. A run under
`svc-flow-events` has none (ADR 0209).

## Decision

1. **Opt-in in the manifest.** `spec.run_context: true` declares that the
   provider needs the context of the run. It is one flag for the provider,
   not one per action or value: what a provider learns about persons is one
   decision of the person who approves it. Without the flag the claim and the
   call are what they were, byte for byte.
2. **What the call then carries.** Every action call has the object
   `run_context`:

   | Field | Value | Record |
   |---|---|---|
   | `workflow` | name of the workflow | run |
   | `version` | digest of the approved version it executes | run |
   | `identity.kind`, `identity.subject` | `person` or `service` and the subject | run identity (ADR 0133) |
   | `run` | id of the run | run |
   | `first_run` | first run of the chain (`origin_run`, ADR 0116) | run |
   | `event.origin`, `event.provider`, `event.type`, `event.subscription`, `event.id` | the event that started the first run of the chain; absent without one | accepted event |
   | `test` | whether the call belongs to a test run | job kind |

3. **Only from records of flow-control.** The values are read at the claim
   from the run, its identity and the event store. Definition, input,
   connection and run input are not read, and the worker takes the object
   from beside the call. A value named `run_context` in the input stays input.
   The event is found through its sequence, which the engine keeps with the
   run, not through the run input: a person who starts a run by hand can
   write an input that looks like an event.
   The sender chooses the id of an event, and it is unique per source only: a
   workflow subscribed to another provider can receive the id of a message
   it never got. So the event names its origin as well, and a provider
   compares both. The origin is the sender by kind and unreduced name:
   `provider:<name>`, `catalog:<entry id>`, `addon:<name>` for a `flow:`
   section, or `link:<link name>` when a catalog link got an event in the
   older signature profile, which names no entry.
   `event.provider` is the registry name (`probe.items` is `probe_items`,
   `archive-standin` is `archive_standin`) and is not unique over senders:
   the registry refuses a *new* link whose name is taken and merges no
   entries, but the events of a second entry `a-b` pass the approved link of
   `a.b` when they carry its signature, a section and a catalog entry of one
   name follow each other in the same link, and a provider may be registered
   and approved under the name of a link. Hence the origin.
   **Limit:** entries whose ids give one link name (`a.b`, `a_b`, `a-b`) share
   that link and its signing secret. The entry id of an event is what the
   signed envelope states, so of such twins either can state the id of the
   other. The origin separates honest twins, not a dishonest one. Every
   other entry has a secret of its own and is refused.
   `event.type` is the declared event name without entry and version
   (`item.added`), whatever the sender writes on the wire.
   Both are written with the event when it is accepted
   (`flow_providers.events.origin`, `.provider`), because a later deployment
   may bind the same subscription to another provider while the event waits.
4. **The subject is the one of the run record.** The same value as in
   `GET /runs/{id}` and in the access rules: the person as Flow knows them, or
   the account `svc-flow-<purpose>`. No name, no address, no second format.
   It goes to a provider of any trust level that declares the need and was
   approved for it; the rule that a person's *token* never goes to `external`
   (SE-93) is unchanged.
5. **The chain.** `first_run` follows ADR 0116 and ADR 0125:

   | Run | `run` | `first_run` | `event` | `identity` |
   |---|---|---|---|---|
   | started by an event | own | own | the event | account, or the owner |
   | continued at the failed step, also repeatedly | own | first of the chain | event of the first run | account; in a run as the caller the person who continues |
   | repeated from the start | own | own | none | as above |
   | replay of an event by an operator | own | own | the replayed event | account, or the owner |
   | started by hand, form, API or module | own | own | none | person or account |
   | subflow child | own | own | none | the child's own account |
   | chunk of a batch | own | own | none | that of the parent |
   | failure handler | own | own | none | its own account |

   A run repeated from the start is started by a person with a copy of the
   input, so no event started it. A child or chunk is a run of its own, as
   for artifacts (ADR 0125 point 4), and its parent is not named. Schedules
   deliver events through a subscription, so a scheduled run names one. A run
   that a signal woke keeps the event that started it, not the signal.
6. **Test runs.** A reading step of a test run (ADR 0180) gets `workflow`,
   `version` (digest of the text under test), `identity` and `test: true`.
   There is no run record, so `run`, `first_run` and `event` are absent and
   the contract forbids them. The single-step test and the stand-ins of the
   interpreter call no provider and have no such object.
7. **No call rather than a wrong statement.** The step is refused before
   anything is sent
   - with `identity`, when the run names no identity (started before
     ADR 0133), when the step would act as someone else than the run record
     names (the service section of a run as the caller, the rule tokens
     follow already), or when a run as the caller was handed over, so that
     another person continues it than its record names;
   - with `run_context`, when the first run of the chain or the event is no
     longer on record, or the event was accepted before its origin was
     recorded.
   A compensation without a settled context fails closed in the same way.
8. **Approved like every other registration change.** The flag stands in the
   manifest outside `metadata.version` and `spec.conformance`, so it is no
   maintenance change: a new registration, a new image and an add-on's file
   end as `proposed`, and Flow calls by the approved registration until the
   decision. Taking the flag back waits as well. It is in no capability hash:
   it changes neither what a step sends nor what it gets, so no released
   workflow halts when it is added.
   Shipped providers are registered as accepted when flow-control starts. A
   flag there would pass the second person, so none may carry it; a test
   keeps it that way.
9. **Personal data.** The subject is in no log line, error, metric, span or
   access-log row; the argument hash covers the input only. On the back
   channel the call waits in `flow_providers.action_jobs` like its input and
   is deleted 24 hours after its deadline.
10. **SDK and conformance.** `Provider(run_context=True)` writes the flag,
    `run_context(call)` gives typed values whose `repr` leaves the subject
    out. The SDK refuses a call without a valid object (`auth`,
    `run_context_missing`) before the action runs, which also covers the time
    between installing a new image and approving its manifest, and drops the
    object when the manifest does not declare it. The answers it keeps for a
    repeated idempotency key are kept per workflow for such a provider, for
    the chain of the run and for the identity: another workflow cannot fetch
    an answer with the key of the first, and a run that another person
    continues does not repeat an effect the first attempt had. The conformance suite checks a declaring provider in the
    level `core` (`run_context_required`, `run_context_accepted`).
11. **Notifications.** A delivery goes to the shipped mail and webhook
    providers as the service identity of the notifications, not as the run.
    It carries no context, and a delivery to a declaring provider is refused.

## Consequences

- **Positive**: a provider without an audience can bind data to the event,
  the chain, the workflow or the identity; the subject goes only where a
  second person allowed it.
- **Negative**: a step of a subflow or a batch cannot show the event of its
  parent. A provider that insists on the event refuses such a step and a run
  repeated from the start; the workflow reads the data in the run the event
  started and hands it on.
- A Flow before this change refuses a manifest with `run_context`
  (`additionalProperties: false`), so such a provider needs this release.
- Per claim of a declaring provider one read of the event, one of the first
  run of a continued run and one of the hand-overs of a run as the caller.
  One additive migration of the contract tables (`0014_event_origin.sql`):
  two empty columns, no rewrite of the table. flow-control applies it at its
  start, so also on the restored backup of an older version. Events accepted
  before have no origin; it is not derived from the subscription, and a step
  that would have to name one is refused.
- A new image that declares the need and runs before the approval refuses
  every call, so released workflows fail at that step; approve first
  (CHANGELOG, handbooks).
- A replay carries a start key `replay:<sequence>:<random>`, so that its run
  knows its event before the replay is recorded.

## Alternatives considered

- **Bind a reference to the run that uses it first**: the faster of two
  workflows wins.
- **A context assertion without a token**: needs an audience for every such
  provider; the call already travels over mutual TLS from Flow's own worker.
- **Send it to every provider**: the subject of a person would go to systems
  that do not need it.
- **A flag per action, inside the capability hash**: every change would halt
  released workflows although nothing they send changes.
- **Name the CloudEvents source instead of the origin**: the source of a
  subscription is named after the workflow and says nothing about who sent.
- **Take the event from the run input**: a person can write it.
- **Copy the event to a run repeated from the start**: flow-control has no
  record that ties the two runs, and a person decided to start it.

## Open

- Binding a catalog link to the one entry id it was approved for, and
  refusing every other `source`. The link does not record that id today: it
  needs a field of the link next to the declaration, carried from the
  catalog through the scan to the approval, and a rule for links approved
  before. Until then an installation avoids entry ids that differ only in
  `.`, `_` and `-`.
- Naming the parent of a subflow child or a chunk, once a provider needs it.
- The console shows the manifest at the approval of a provider but does not
  yet point out this flag.
- An action of a link gets no context: the declaration of a link has no such
  flag, and the bridge would have nobody to hand it to.
- The version of an event of a link is not stated.
- Trigger calls (poll, stream) carry no context: they belong to a
  subscription, not to a run.

## References

- Issue 246; AR-57, AR-59, AR-60, SE-11, SE-61, SE-93, SE-96, FL-14, D-06.
- `packages/flow-services/tests/test_run_context.py`,
  `packages/flow-services/tests/test_trial_reads.py`,
  `packages/flow-sdk/tests/test_run_context.py`,
  `packages/flow-providers/tests/test_conformance.py`.
