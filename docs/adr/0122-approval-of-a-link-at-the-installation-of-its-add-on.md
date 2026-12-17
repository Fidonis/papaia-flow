---
adr: 0122
title: Approval of a link at the installation of its add-on
status: Accepted
date: 2026-11-20
deciders:
  - WilhelmSebastian
tags:
  - add-ons
  - providers
  - security
  - governance
supersedes: null
superseded_by: null
---

# ADR 0122: Approval of a link at the installation of its add-on

> Amended by ADR 0186 on 2026-12-16: who releases a link follows
> `approvals.four_eyes` only; no function keeps a second person for its data
> class.

## Context

A link of an add-on (ADR 0115) is a proposal that a second person
(`flow-reviewer`) approves, bound to the digest of the declaration. That
follows SE-96: a registration needs a second person. The owner decided
otherwise for links of add-ons: the approval is to happen as part of
installing the add-on, by the administrator who installs it, without a
second person in the normal case (decision A6 of `docs/spec/ENTSCHEIDUNGEN.md`,
local).

What must hold: the approval names the declaration that was shown (no
declaration is approved unread); data classes, `trust: untrusted` of event
data, RBAC, the claim check of flow-control (ADR 0115, amendment 5) and the
release analysis stay as they are; a link that reaches data above a ceiling
or leaves the installation keeps the second person; `kritis` keeps four eyes
everywhere; the installing person is on the governance chain; a changed
declaration is never approved by inheritance.

## Decision

1. **A second way to approve.** `POST /links/{add-on}/install-approval`
   (`flow-admin`, action `register_provider`, idempotent like every write;
   CLI `flow link approve <add-on> --at-install --digest <declaration_digest>
   --addon-version <version> --reason <text>`). The body names the
   `declaration_digest` and the `addon_version` the installer showed. Under
   the row lock flow-control requires a pending proposal
   (`FLOW-LINK-NOT-PROPOSED`), the same digest and version
   (`FLOW-LINK-DECLARATION-CHANGED`) and a person (`FLOW-LINK-SAME-PERSON`
   for an empty actor). The approval itself is the one of a second person
   (same transaction: link row, provider registration, decision fields).
2. **Policy of the installation** (`papaia_flow_services.link_install`):
   - `FLOW_LINK_APPROVE_AT_INSTALL`: empty or `on`, `off`. Empty is on under
     `standard` and off under `kritis`; the profile `kritis` refuses `on` at
     the start (`security_profile`, like every weakening switch).
   - `FLOW_LINK_INSTALL_MAX_CLASS`: the ceiling, default `internal`. An
     unknown value refuses the start of flow-control.
   - One administrator may approve when every action names a
     `data_class_max` at or below the ceiling, no action leaves the
     installation, and every event that names a `data_class_hint` is at or
     below it. An action leaves the installation with `effect: send`, or
     `via: rest` with an address whose host has a dot or is an IP address;
     a single name is a service of the platform's networks; tool servers are
     named and their addresses are set by the operator (`FLOW_LINK_SERVERS`).
     Both identities (`person`, `service`) qualify; the claim check keeps
     refusing a `service` action under a person's rights.
   - Otherwise the call answers `200` with `approved_at_install: false`, the
     `reasons` (`data_class:<name>`, `egress:<name>`, `kritis`,
     `switched_off`, `suspended`) and changes nothing: the proposal waits for
     a second person (`/decision`, unchanged).
3. **The whole declaration, every time.** The policy is checked against
   the complete proposed declaration, never against the difference to the
   approved one, so an upgrade that widens anything is checked again and
   nothing is inherited. `widened` names what the proposal allows beyond the
   approved declaration (`action_added`, `event_added`, `identity`,
   `data_class`, `egress` for another address, `effect`) for the installer
   and the chain.
4. **A person's suspension holds.** A link a person suspended is not put
   back in force by an installation (`suspended`); resuming stays a decision
   of another person. A link suspended because its add-on was gone
   (`suspended_by = flow-control`) is approved at the next installation like
   a new one.
5. **Governance.** The command is chained as `link.install_approval`
   (requested, done or failed), and an approval in its transaction as
   `link.approved_at_install` with `digest`, `version`, `person`, `ceiling`
   and `widened`.
6. **The version that was read.** The file pass now records the add-on
   version of a manifest whose section did not change (no proposal, no
   decision), so the installer can tell that Flow read the version it
   installs; `approved_version` stays the version that was approved.
7. **The installer of the core** (`papaia-ctl addon install`, branch
   `feat/flow-approval-at-install` of the core, CORE-P07 applied there)
   keeps the manifest and the files below `integration/flow/` in
   `$PAPAIA_CONFIG_DIR/addon-manifests/<add-on>/`, waits until Flow shows the
   proposal of the installed version, prints events and actions (identity,
   effect, data class, address), asks for a confirmation
   (`--approve-flow-link` without a terminal) and calls the command line of
   Flow inside the `flow-api` container (`docker exec` with `FLOW_TOKEN` in
   the environment; token from `--flow-token-file` or `PAPAIA_FLOW_TOKEN`).
   Without Flow, without a token, without a confirmation or when Flow does
   not answer, the install completes and prints how to approve later.
   Removal deletes the copy; Flow suspends the link as before.
8. **Settings** in both stacks: `PAPAIA_FLOW_LINK_APPROVE_AT_INSTALL`
   (empty), `PAPAIA_FLOW_LINK_INSTALL_MAX_CLASS` (`internal`), and the dev
   equivalents; `docs/operations/links.md`, `security-profile.md`.

## Rejected

- **A service identity or a short-lived install grant for the core.**
  `papaia-ctl` would approve as a machine, and the governance chain would
  name a service, not the person who installed. A grant also needs a store
  and an issuer in Flow. The person token of a `flow-admin` keeps RBAC,
  the rate limit and the person on the chain as they are.
- **The core computes the digest itself.** It would have to reproduce
  Flow's canonical form and the inlining of schema files; a deviation would
  approve a different text than the one shown. The core shows the
  declaration as Flow read it and passes Flow's digest back; Flow compares
  it under the row lock.
- **Approving the difference only** (a change that does not widen inherits
  the earlier approval): it needs a complete and stable ordering of every
  field of a declaration, and an error there approves silently. Checking
  the whole declaration costs the installer one confirmation.
- **An error code for "stays a proposal".** The installation itself did
  what it could; a `409` would make the installer parse error texts to tell
  a policy outcome from a failure.
- **Approval by the file pass at install time** (the core writes a marker
  next to the manifest): a file is never a person (ADR 0068); anybody who
  can write the directory would approve.
- **Default off under `standard`:** against the owner's decision; an
  installation that wants four eyes sets `off`.

## Consequences

- One administrator can connect an add-on whose declared actions stay at
  or below the ceiling and inside the installation. Residual risk: one
  compromised administrator account (with a `flow-admin` token) can connect
  such an add-on; the chain names the person, digest and version, the
  declaration cannot exceed the ceiling or leave the installation, and the
  claim check still refuses steps above an action's `data_class_max`.
- `kritis` keeps four eyes for every link: there a single compromised
  account must never widen what workflows can reach.
- New write operation `approve_link_at_install`; no new error code, no
  migration, no new table column.
- `CHANGELOG.md`, `docs/traceability.md`, `docs/upstream/` (CORE-P07
  applied on a local branch of the core, MANAGER-P02) updated; SE-96 and the
  decision list in `docs/spec/` (local, not tracked) are changed with this
  ADR.

## Checked against stand-ins only

- The add-on directories, the add-ons and the API container are stand-ins:
  Flow's tests write manifests into a temporary directory; the core's tests
  replace the `docker` calls and Flow by stand-ins
  (`tools/tests/test_flow_link.py`). No core installed an add-on against a
  running Flow; `docker exec` into `flow-api`, the API address
  `https://flow-api:8444` and the CA path inside the container were not run.
- The manager was read, not changed: it calls `papaia-ctl addon install`
  without a terminal and without the new flags, so a link stays a proposal
  there (MANAGER-P02).

## Amendment of 2026-11-20 (second review): "inside" is a list of the installation

Where this section says otherwise, it wins over decision 2.

The rule "a single name is a service of the platform's networks" took every
host without a dot that is no IP literal as inside. The resolver of the
system reads `http://134744072` and `http://0x8080808` as public addresses,
and a single name nobody knows can resolve through a search domain. The
rule is now an allow-list:

- `FLOW_LINK_INTERNAL_HOSTS` (add-on `PAPAIA_FLOW_LINK_INTERNAL_HOSTS`, dev
  `FLOW_DEV_LINK_INTERNAL_HOSTS`): comma-separated service names inside the
  installation, one label starting with a letter (`[a-z][a-z0-9-]{0,62}`,
  case-insensitive). Empty by default. An entry that is not such a name
  (a number in any notation, an address, a dotted name) refuses the start
  of flow-control.
- A REST action stays inside only when the host of its `base_url` is on the
  list; everything else leaves (`egress:<name>`): numbers in any notation,
  IP literals, dotted names, a trailing dot, names nobody listed,
  `localhost`. `effect: send` leaves as before; tool servers stay named.
- With the default, every REST action of a link waits for a second
  person; an installation lists the services it wants one administrator to
  approve calls to.

Decided: the source is a setting of the installation. Rejected: the
add-on's own components from its manifest (`components[].id` are not the
service names of the compose file, and the manifest outside the `flow:`
section is not covered by the digest of the approval); the names of tool
servers and link bridges (they are addresses of Flow's own bridges, not of
what an action calls). The schema of `base_url` is not tightened: what is
inside is decided by the list, and a narrower pattern would make existing
declarations unsound without adding protection.

Tests: `packages/flow-services/tests/test_link_install.py`
(`test_only_the_services_the_installation_names_stay_inside`,
`test_a_named_service_stays_inside_in_any_case_and_port`, the refusals in
`test_kritis_keeps_four_eyes_and_refuses_the_switch`),
`deploy/tests/test_wiring_addon.py::test_the_approval_at_install_is_a_setting_of_the_installation`.

## Open

- How the installing administrator obtains a person token for Flow on the
  host (the `flow login` of the command line runs inside a container with a
  read-only file system); today the operator supplies it in a file.
- The manager: summary in its install dialog, the confirmation and a Flow
  token for the job (MANAGER-P02).
- Add-ons installed before Flow: their copies become proposals when Flow
  starts reading the directory; they are approved with `flow link approve
  --at-install` by hand or by a second person.
- `PAPAIA_FLOW_ADDON_DIR` still defaults to the manual directory of the
  Flow add-on; it points to `addon-manifests` only when the operator sets
  it, until the core change is accepted.
- No check whether a tool server named by an action is itself inside the
  installation; its address is the operator's (`FLOW_LINK_SERVERS`).

## Amendment of 2026-11-22: four eyes of the platform (ADR 0141)

ADR 0141 changes decisions 2 and the rejected "default off": the switch
`FLOW_LINK_APPROVE_AT_INSTALL` is off unless set `on` (FLO-58); the ceiling
limits only functions that write or send, reads and events are released up
to the class they declare; who releases follows `approvals.four_eyes` of
the platform catalog, and a write from `confidential` up always needs a
second person.
