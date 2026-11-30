---
adr: 0109
title: Integrated by default, standalone as a separable edition
status: Proposed
date: 2026-11-19
deciders:
  - WilhelmSebastian
tags:
  - license
  - governance
  - deployment
supersedes: 0001
superseded_by: 0181
---

# ADR 0109: Integrated by default, standalone as a separable edition

> Supersedes ADR 0001 in part: only its clause "there is no paid edition".
> MIT, inbound = outbound, DCO and "no code that gates features by license"
> stay in force for everything outside `editions/`.
>
> Superseded in part by ADR 0181 on 2026-11-24: point 6 no longer holds.
> The edition is MIT licensed like the rest of the repository; its `LICENSE`
> is the repository's MIT text, it is not kept out of public remotes, and
> `check_foreign_marks.py` no longer accepts a license other than MIT under
> `editions/standalone/` (the last sentence of point 5 no longer holds
> either). The partial supersession of ADR 0001 is withdrawn: its clause
> "there is no paid edition" applies to the whole repository, `editions/`
> included. The option of a commercial edition or a license other than MIT
> (Context) and the notes for the legal review on relicensing and a
> contributor license agreement no longer apply. Separation by packaging, no
> runtime license check and the rest of this record stay.

## Context

The owner requires that Flow also runs without the papaia core: "papaia
integrated first, standalone as a special alternative". The standalone
edition may later carry a license other than MIT, possibly as a commercial
edition; that is undecided. The target market includes operators of critical
infrastructure, who will run Flow on their own hosts, next to their own
identity provider, secret store and backup.

Today the core assumes the platform in a few places:

- the token endpoint is built from the Keycloak path
  (`/protocol/openid-connect/token`) in `login.py`, and the add-on passes
  Keycloak paths for the token and JWKS addresses;
- roles, groups and the person are read from fixed Keycloak claims
  (`realm_access.roles`, `kc_groups`, `person_id`), and the administration
  predicate of a run token lives in `exchange.py`;
- `KeycloakExchange` and `KeycloakDirectory` are constructed inside
  `control.py`, so a deployment cannot pick another adapter without editing
  the core;
- the provider networks carry the `PAPAIA_PROJECT` prefix, and the model
  gateway cost header is fixed.

ADR 0001 rules out a paid edition. The owner wants the option without
deciding it now, and without the integrated path paying for it.

## Decision

1. **Integrated by default.** The add-on (`deploy/papaia-addon/`, ADR 0074)
   stays the reference path. Every default of a new setting reproduces the
   behaviour of the add-on byte for byte; `deploy/tests/test_wiring_addon.py`
   proves that the add-on's environment builds the same adapters as before.
2. **Separate by packaging, never by a runtime license check.** No code path
   asks which edition runs, reads a license file or unlocks a feature. The
   core loads adapters by a named kind (`FLOW_STEP_TOKENS`,
   `FLOW_DIRECTORY_READER`, `FLOW_SECRET_STORE`; defaults `keycloak`,
   `keycloak`, `builtin`) from the built-in set or from an entry point
   `<port>.<kind>` of the group `papaia_flow.adapters`; an unknown kind, two
   entry points of one kind, one that does not load or one that would
   replace a built-in adapter refuse the start (fail closed).
   `FLOW_DIRECTORY_SOURCE` keeps its meaning (`scim` or `idp`, ADR 0061); the
   reader of the reconciliation is the separate port `FLOW_DIRECTORY_READER`.
   The write API of secrets and the custody of subject tokens still need the
   keyring of the built-in store, so a secret store of another kind must give
   that interface until a port for it exists.
3. **Every adapter stays in the MIT core.** Keycloak, generic OIDC
   (discovery, claim mapping), SCIM, the secret stores, the connection
   registry and the model gateway are core code under MIT, so the integrated
   path never depends on the edition.
4. **The edition holds only what is needed to run without the platform.**
   `editions/standalone/` takes deploy artefacts, an installer, backup and
   high-availability tooling, a bundled IdP configuration and the operations
   documentation of a standalone installation. It is its own uv project
   (`papaia-flow-standalone`, package `papaia_flow_standalone`) and not a
   member of the root workspace.
5. **The boundary is checked.** `scripts/check_edition_boundary.py` (in
   `make lint`) fails when code outside `editions/` imports
   `papaia_flow_standalone`, when a `packages/*/pyproject.toml` names an
   edition package, or when core code loads an entry point by an edition
   name. `make core-isolated` builds and tests the core from a tree without
   `editions/`. `check_foreign_marks.py` accepts a non-MIT license notice or
   SPDX identifier only under `editions/standalone/`.
6. **License of the edition: undecided.** The owner decides. Until then the
   edition's `LICENSE` reads "All rights reserved. The license of this
   edition has not been decided yet.", and the edition tree is kept out of
   any public remote. The directory is not named `ee`.

## Notes for the legal review

- **Rights chain.** Relicensing the edition needs every right in it with
  Fidonis GmbH. For employees § 69b UrhG assigns the economic rights to the
  employer; contributors who are not employees need a written grant of
  rights to Fidonis GmbH (rights register, `docs/provenance/`).
- **Versions already published stay MIT.** Code that was ever distributed
  under MIT remains available under MIT to whoever received it; moving it
  into the edition does not withdraw that.
- **Outside contributions to the edition** need a contributor license
  agreement before they are accepted; inbound = outbound under MIT does not
  allow a different outbound license. Until a CLA exists, `editions/` takes
  contributions from Fidonis GmbH only.

## Consequences

- **Positive**: the integrated path is unchanged and tested against the
  add-on; standalone needs no fork; the license of the edition can be decided
  later without touching the core; operators of critical infrastructure can
  bring their own IdP through standard OIDC.
- **Negative**: a second uv project with its own lock and checks; the ports
  (`StepTokenSource`, `DirectorySource`) and the wiring add indirection.
- **Neutral**: the dependency policy (ADR 0019) applies to the edition too.

## Alternatives considered

- **Runtime license key or feature flags in the core** — rejected: a check
  that can be patched out protects nothing, it contradicts C4-04 and it
  makes the integrated path depend on edition code.
- **A fork for standalone** — rejected: two code bases drift, and every
  security fix would have to be ported.
- **Adapters (generic OIDC, SCIM) in the edition** — rejected: the
  integrated path also benefits from them, and they would pull the edition
  into the core.

## References

- ADR 0001 (MIT, DCO), ADR 0012 (token broker), ADR 0018 (delivery),
  ADR 0051 (secret store), ADR 0055 (subject token custody), ADR 0074
  (add-on bundle), ADR 0101 (provider networks).
- `editions/standalone/README.md`.
