---
adr: 0138
title: The standalone delivery is installed by one command and ships its smoke test
status: Accepted
date: 2026-11-22
deciders:
  - WilhelmSebastian
tags:
  - deployment
  - standalone
  - operations
supersedes: []
superseded_by: null
---

# ADR 0138: The standalone delivery is installed by one command and ships its smoke test

> Fills the edition of ADR 0109 with its first delivery. The add-on bundle
> (ADR 0074) stays the reference path inside the platform and is unchanged.

## Context

Flow has to run without the platform on a Linux host that has Docker Engine
and Docker Compose v2 and nothing else. The add-on bundle relies on the
identity provider, the reverse proxy, the configuration directory and the
exit of the platform, so it cannot be started alone. Operators expect one
command to install, a smoke test that belongs to the delivery, and a removal
that leaves nothing behind.

## Decision

1. **One directory is the installation.** `editions/standalone/` is unpacked
   on the host. `flowctl` keeps the settings in `config/install.env`, the
   secrets in `secrets/secrets.env` (directory 0700, file 0600) and its
   protocols in `logs/`.
2. **`flowctl` is a shell program.** The host has no Python and no further
   tool. Everything beyond the shell runs in containers of the delivery: the
   keys (`flow-pki-init`), the build of the identity provider
   (`flow-idp-init`), the database role of the identity provider
   (`flow-db-init`), the realm setup (`flow-idp-setup`) and the probes of the
   smoke test (inside `flow-api` and the services themselves).
3. **Preflight before any change.** `install` stops with exit status 3 and a
   plain sentence, having written nothing, when Docker Compose v2 is missing,
   the runtime does not answer, the port of the edge is taken, or containers,
   networks or volumes of the project exist without their secrets.
4. **Secrets are random, local and silent.** Each is 32 bytes from the
   kernel, written once; installing again never changes them. The output of
   the runtime passes a filter that blanks every secret before it reaches the
   log. The runtime is called with an empty environment, so a variable of the
   calling shell cannot replace a setting or a secret.
5. **Its own identity provider, database and edge.** `flow-idp` runs from a
   read-only file system: its server is built once per version into a volume
   for PostgreSQL and the path `/idp`. Its database lives in `flow-db`. Its
   administrator has a random password of the installation. `flow-edge` is
   the only service with a published port; it forwards the API, the MCP
   surfaces, the security file and the realm of Flow, and neither the
   administration of the identity provider, its administrator realm nor a
   probe. Certificates of both come from the service CA of Flow.
6. **The smoke test reads.** `flowctl smoke` runs checkpoints, prints one
   line per checkpoint, writes a protocol (`logs/smoke-<time>.jsonl` with the
   version and the images) and exits 1 when one fails, naming it "nicht
   bestanden" with the services concerned. It creates no person, workflow or
   connection. This version checks the installation: services, readiness,
   the paths of the edge, the refusal of a call without a token.
7. **Removal by label.** `uninstall` stops the delivery in order and then
   removes whatever the runtime still holds under the project;
   `--purge` also removes volumes, secrets and settings. It exits 1 and lists
   what could not be removed.
8. **Local adjustments.** `config/compose.override.yml`, written by the
   operator, is read when present (for example other subnets).

## Consequences

- The delivery duplicates the service definitions of the add-on bundle in a
  form without the platform; `make check-images` holds both to the same
  rules (pinned images, read-only, no capabilities beyond the listed ones).
- The delivery runs eleven long-running containers. Merging them into the
  small profile of at most eight is a change of the services, not of the
  delivery.
- The smoke test does not yet cover the sign-in of a person, a workflow with
  an approval by a second person, the refused schedule without a service
  identity, the refused self-approval, the webhook without a token and the
  verification of the audit chain. They need persons in the identity
  provider, the webhook receiver in the delivery and the console sign-in,
  which come with the identity work of the edition.
- Upgrade, backup and restore are further commands of `flowctl`.

## Alternatives considered

- **Start the add-on bundle with an override file** — rejected: the bundle
  requires directories, networks and an exit that only the platform creates.
- **An installer in Python** — rejected: the host is only required to have
  the container runtime.
- **Create the database of the identity provider by an init file of the
  PostgreSQL image** — rejected: it runs only when the cluster is created and
  a failure there does not stop the start; the one-shot service creates what
  is missing at every start and fails loudly.

## References

- ADR 0109 (integrated by default, standalone as a separable edition)
- ADR 0074 (add-on bundle), ADR 0057 (realm setup), ADR 0034 (Flow CA)
- `editions/standalone/docs/handbuch.md`
