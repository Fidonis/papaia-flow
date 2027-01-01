---
adr: 0239
title: A service account calls REST operations of an entry that offers service identities only
status: Proposed
date: 2027-01-01
deciders:
  - WilhelmSebastian
tags:
  - links
  - security
  - identity
supersedes: []
superseded_by: null
---

# ADR 0239: A service account calls REST operations of an entry that offers service identities only

> Amends ADR 0227 point 6 and takes up the first open point of ADR 0209.
> ADR 0115 (clear text), ADR 0152 (rights on a service account and the slot
> `service_account`), ADR 0196 (run tokens follow the confirmed pairings) and
> ADR 0205 (approvals follow the four-eyes setting) hold as they are.

## Context

ADR 0227 point 6 lets a REST operation of the platform catalog be called as
the person of the run only. The reason was sound for a module that checks
the rights of the person in the exchanged token. An add-on that offers
service-only actions has no person in the call: it acts for an account it
has bound to the service account of a run, and it lets in only the callers
the core renders as `azp` of its catalog entry, after the operator
confirmed each pairing. For such an entry the rule left no way in: the step
was refused before a token was asked for, and the only other route, a
static secret in a connection, would have given the add-on no account at
all.

ADR 0209 named the step against a platform module as a service account as
open: the account `svc-flow-events` has no audience on purpose, so that the
shared account of every self-starting run reaches no module. That reason
stays; it does not apply to an account of its own purpose that a module
names as its caller.

## Decision

1. **A service account may call a REST action of a catalog link when all
   of the following hold.**
   - The catalog entry offers exactly the identity `service`, so it
     declares no `person`.
   - The entry declares an `audience` that is not one of Flow's own, that
     no other entry of the catalog names, and that the naming register of
     the platform kit, where it lists the audience, lists for the module of
     the entry. It declares REST operations only. The derived action
     carries that audience (it did for persons alone before). An entry that
     also declares tool calls keeps today's derivation: its service actions
     use the secret of a connection, and its REST operations stay refused.
   - The step runs as `service` in a run as a service account. The
     service section of a run as the person does not count: that run's
     identity stays the person's, and the token is refused for it
     (`acts_as`, ADR 0152 point 4).
   - The account the step runs as is named among the callers the entry
     admits (`azp`). The callers are read from the catalog when the call
     is claimed and when the token is asked for; they are no part of the
     declaration and of the capability digest, so a withdrawn pairing
     stops the next call without a new approval.
2. **One path only.** The run token of a service account exists on exactly
   one path: a derived action of the platform catalog, checked by the gate
   of point 1 at the claim. An add-on's own declaration with an action
   `identity: service` and an `audience` is no link (reason `run_token`),
   and a stored declaration of another source is refused at the claim
   whatever it says. A test run never passes the gate (point 6), a
   compensation and the delivery of a notification never ask for the token
   of such an entry.
3. **What stays as it is.** An entry that offers `person`, with or without
   `service`, is a person's entry whoever it admits, and its REST
   operations run as the person only (ADR 0227). A run as the person or as
   the owner never calls a service-only entry. The action must still be
   approved, its data class limit holds, the release analysis and the
   claim apply as for every link. A tool call of a service-only entry
   keeps the secret of a connection (ADR 0196 point 5).
4. **The run token.** The token is a client-credentials token of the
   run's own account for the audience of the entry, with the key of that
   account (ADR 0057), verified as every step token (one audience, no
   administration role, at most 300 s, issued to the account itself). It
   is asked for only in a service run and only when the entry admits the
   account; otherwise the step gets none and the gate refuses it.
   These entries are kept apart from the provider-to-audience map of
   `FLOW_OIDC_RESOURCES` and of the pairings of `flow-engine`: that map has
   no account, so an entry in it would hand a token to every account.
   `FLOW_OIDC_RESOURCES` does not admit an account.
5. **Fail closed on the catalog.** The callers count only while the file of
   the catalog can be read and is valid. Other readings of the catalog keep
   the last valid state; this one does not: a file that is missing or
   invalid gives no caller and no token at the next call (the file is
   checked at every call, so the bound is that call). A caller the core
   withdrew therefore never keeps a token because the file went bad or away.
6. **The bridge sends that token and nothing else.** For such an action
   the link bridge sends the bearer it was handed and never the secret of a
   connection, also when the bearer is missing (`auth`). The registration of
   such an action asks for no connection secret. The clear-text rule of
   ADR 0115 and ADR 0227 point 3 holds for this token as for a person's: an
   address `http://` gets no call, at the start of the bridge for an
   address of the operator and at the call for an address of the catalog.
   An in-cluster `http` address is no exception; the core renders
   the address of a module as `http://` in the profile `standard`, so such
   a step fails with `clear text:` until the module is reached over
   `https` with a certificate of the platform PKI. That is a matter of
   transport, handled apart from this decision.
7. **A test run never calls it.** A reading step of a test run asks the
   registry without the account of the run, at the queue and again at the
   claim, and gets no token, so the right of use of the account alone
   reaches no such action. A test run has no release of the workflow to
   require, and the release is what lets the account act. The step stays
   refused with `FLOW-TRIAL-READ-REFUSED`.
8. **A declared account for the purpose.** The manifest declares
   `svc-flow-mail` for runs of this kind: no realm role, no audience, the
   effects `read` and `write`, the key from the core like
   `svc-flow-knowledge`. The realm sync of the core stops at a declared
   account the naming register of its snapshot does not list, and the
   core makes the key folder only for a listed one, so the declaration may
   ship only after the kit that lists `svc-flow-mail` is vendored and the
   core carries it (ordering, see Residual risk).

## What stays forbidden

- A service account calling a person's entry, or any REST operation of an
  entry that does not name it.
- A person's token, or one of a service account, sent over `http://`.
- A token of a test run, of a compensation or of a notification delivery
  for such an entry.
- An add-on's own declaration that names an audience for a service action.
- A token while the catalog cannot be read.
- The shared account of self-starting runs (`svc-flow-events`) reaching a
  module: it is in no entry's callers unless an operator pairs it.
- A secret of a connection in place of the token, and a token where the
  action has no audience.

## Consequences

- The add-on sees the account, not the workflow. Every workflow released
  under the account can do whatever the add-on allows that account. Who may
  act as the account is decided by Flow's own rules: the right `use` on the
  account for the authors, the right `assign` for the person who fills the
  slot `service_account` of a release (ADR 0152), and the release itself.
  That release needs the slot filled by a person with `assign` and has no
  self approval of its level; whether the assigner may be the author is the
  stated limit below.
- Service-only catalog links already approved get a new declaration with
  the next pass (the derived REST actions now carry `audience`). It is a new
  proposal, as after ADR 0227; the descriptions are unchanged, so nothing
  approved is held.
- The schema of link declarations admits `audience` on an action with
  `identity: service` for `via: rest` with `server` only, and without
  `secret`.
- Existing links of an add-on's own declaration are unaffected; only one
  that names an audience on a service action is refused from now on.
- Child runs: a batch chunk runs the same deployment under the same
  identity as its parent and so under the same release. A subflow and the
  handler of a failure (`workflow@1`) start a run of their own deployment,
  which acts as the account its own definition names and has passed its own
  release with its own slot `service_account`; they inherit nothing from the
  parent.

## Stated limit: the two-person rule is not enforced here

This change does **not** enforce that the person who assigns the account
(the slot `service_account`, right `assign`) is another person than the
author of the version. Whether that holds depends on the approval setting of
the installation (ADR 0205):

- `approvals.four_eyes` off (the default outside `kritis`): the author of a
  version may fill the slot of the own version, one person with `use` and
  `assign` on the account can release and run a workflow as the account
  alone. The decision is audited as `selbstfreigabe`, nothing more.
- `approvals.four_eyes` on, or the profile `kritis` (always on): the
  submitter and every author are refused for the slot, and a second person
  is needed.

An operator who gives an account like this access to a module must set
`approvals.four_eyes: on` (or run `kritis`), and grant `assign` only to
persons who do not write workflows for the account. Granting `use` and
`assign` for the account in the production environment only keeps the set
smaller still.

A workflow that is a child (sub-workflow) of another one is no separate
route around `use`: the right `use` is checked for the account of the
workflow being saved or released, not for the account of a child it pins.
An author of a parent workflow who has no `use` on the account of a child
that someone else released can still pin that child (it must be an active
deployment of the environment, run as a service account of its own) and
hand it input. What the child does with the account is fixed by the
definition that was released with its own slot `service_account`; the
parent's author controls only the input. Such a child therefore must not
take a mailbox, a recipient or another target from its input unchecked.

**Pinned values are an adoption.** A change that only changes a pinned
`env.*` value counts as cosmetic (`_behaviour_lock`), needs the right `use`
and no slot `service_account`. If such a variable feeds a target of the
action (a mailbox, a recipient), one person with `use` can change the target
without the assigner. Flow does not know which variable feeds the input of
such an action; it does not treat them as controlled. An operator names the
variables that carry a target under `governed` in the environment file, so
a change needs a release; this decision claims no more than that.

## Residual risk and open points

- **The person who assigns the account may be the author of the version.**
  While `approvals.four_eyes` is off, ADR 0205 lets an author fill any slot
  of the own version, the slot `service_account` included; one person with
  `use` and `assign` can then release and run a workflow as the account
  alone (the decision is audited as `selbstfreigabe`). An installation that
  wants two persons for an account that reaches a module sets
  `approvals.four_eyes: on`, or grants `assign` to persons who write no
  workflow. A rule that holds this slot to a second person whatever the
  setting needs more than this change holds and contradicts ADR 0205: a
  marker on the release, fixed when it is prepared, for a workflow that
  uses such an action; the check in the decision of the release, for a
  deputy as well; the same check in the task list of flow-api, in the view
  of the release and in the notice of who can still decide; the assignment
  again at a promotion. It is left out so that it is decided as an
  amendment of ADR 0205, not half-built here.
- **Ordering with the kit and the core.** `svc-flow-mail` is registered in
  the kit's release branch, not in a released kit. Until the kit that lists
  it is vendored here and the core carries that snapshot, the manifest must
  not declare it: the realm sync stops at an unregistered account for the
  whole realm, and the key folder that the bind mount of flow-pki-init needs
  is not made. The code of this decision works without the account: where no
  service-only entry admits an account of Flow, nothing changes. The
  manifest, the mount and the key copy ship after the kit.
- **Rights are per environment, the token is not.** The token names no
  environment; the add-on sees one account. An installation with more than
  one environment grants `use` and `assign` for the account in the
  production environment only.
- **One account for one purpose.** Whatever the add-on has bound to the
  account is reachable for every workflow released under it. One account
  per purpose keeps that set small; one account per workflow needs an entry
  in the register of the kit, a release of the core and a key mount each.
- A claim that the add-on can tell workflows apart needs the context
  assertion of the run to be verified there and a claim for the workflow in
  it; not part of this decision.
- The address of such an entry is `http://` in the profile `standard` until
  the core offers a TLS front for it (open point of ADR 0227).

## Alternatives considered

- **The audience in `FLOW_OIDC_RESOURCES` or in the shared token map.**
  Rejected: the map has no account, so every declared account would get a
  token for the audience.
- **The callers in the declaration.** Rejected: a withdrawn pairing would
  stay in force until the declaration is approved again, and a change of
  pairing would ask for an approval that decides nothing about the
  capability (ADR 0136 rule 4).
- **A secret of a connection for the service-only REST action.** Rejected:
  the add-on then sees a shared secret, not an account it can bind and
  withdraw, and the step needs a connection a person may misuse.
- **A reading step of a test run as the account after a release of the
  workflow.** Rejected: a test run works on a draft and has no release to
  require.

## References

- ADR 0056, ADR 0057, ADR 0115, ADR 0136, ADR 0152, ADR 0196, ADR 0198,
  ADR 0205, ADR 0209, ADR 0227
