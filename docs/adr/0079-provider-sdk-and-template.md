---
adr: 0079
title: Provider SDK, template and conformance tool as one package
status: Accepted
date: 2026-11-18
deciders:
  - WilhelmSebastian
tags:
  - providers
  - sdk
  - contract
supersedes: null
superseded_by: null
---

# ADR 0079: Provider SDK, template and conformance tool as one package

## Context

AR-35 ships four things with 1.0:

- the specification;
- `papaia-flow-sdk` (Python);
- `flow-provider-test`;
- a template with a Dockerfile and an add-on manifest (`flow provider init`,
  OP-107).

F10 lists the scope of the SDK:

- a decorator API with schemas from type annotations;
- a client for sessions, subscriptions with lease, delivery, position
  markers, back channel and artifacts;
- buffers per GW-56 (on disk at the network edge);
- event ids per AR-64;
- compaction.

The plan (docs/m4/plan.md, WP4) asks to extract the SDK from the shipped
providers, not to write it ahead of them. Until now the shipped providers
had a private toolkit in `papaia_flow_providers`, and the conformance suite
lived there too.

AR-35 names Apache-2.0 for the SDK. Decision A1 (ENTSCHEIDUNGEN.md) puts the
whole repository, SDK and template included, under MIT, and A1 is the later
and binding decision.

## Decision

1. **One package, `packages/flow-sdk` (`papaia_flow_sdk`), MIT.**
   - `app`: the provider side. It moved from the toolkit.
   - `client`: the Flow side client.
   - `buffer`: memory and disk buffers.
   - `event_ids` and `compaction`.
   - `schema` and `provider`: the decorator API.
   - `stream`: the stream bridge.
   - `backchannel`.
   - `artifacts`: row pages, ADR 0080.
   - `runtime`: the process with mTLS, signing and secret redemption.
   - `init`: the template generator.
   - `conformance`, `flow_stub`, `badprovider`: `flow-provider-test`.

   The shipped providers import the SDK. The conformance image is built from
   it.
2. **The SDK uses only the contract.** The architecture test allows the
   standard library, `httpx`, `starlette`, `uvicorn`, `cryptography`, and
   these modules of `papaia_flow_contract`: `spec`, `limits`, `signing`,
   `sealing`, `context`, `tls` and `pki`. It never imports the engine, the
   ingress, the registry, a service or a shipped provider. No new third-party
   dependency was needed: the disk buffer uses `sqlite3` from the standard
   library.
3. **Template in the package.** `flow provider init` (Flow CLI) and
   `flow-provider-init` (SDK only) write a repository with:
   - the SDK pinned to the exact version;
   - the provider as decorated functions;
   - the conformance job;
   - the registration file `integration/flow/providers/<name>.yaml` (the
     manifest);
   - a Dockerfile that installs from `wheels/` without internet;
   - the add-on bundle (`papaia-app.yaml`, a hardened compose file, an own
     internal network);
   - a CI workflow with the signing step (image signed by digest with the
     customer's own key).

   The template files carry a `.tmpl` suffix, so the repository's Python
   checks do not treat them as code. The Dockerfile template passes hadolint.
   The generated YAML is checked with the repository's yamllint rules in the
   tests.
4. **The runtime serves only over mTLS.** Without certificate settings it
   refuses to start. Towards flow-ingress it signs with the provider's own
   Ed25519 key (`v1a`, SE-91 c), or with the shared secret for a platform
   provider. It redeems secret references with the certificate key.
   `keygen` creates the signing key.
5. **Input checks include the bounds.** The SDK's check before a handler
   covers `Annotated` lengths, ranges and patterns, not only types. Without
   that, the template's own invalid input did not fail `core`.

## Consequences

- B-12 is shown in a test: the template unchanged passes `core` and `pull`
  (`packages/flow-sdk/tests/test_init.py`).
- Open:
  - The SDK depends on `papaia-flow-contract`, which also carries the
    engine-side modules and their dependencies (asyncpg). A provider image
    therefore installs more than it uses. Splitting the contract documents
    into their own package is needed for a lean independent build (WP13,
    B-02).
  - Flow does not yet verify image signatures against a registered publisher
    (SE-96 a). The template signs; the trust-store side is open.
  - A customer add-on runs in its own compose project. Attaching Flow's
    worker and poller to the provider's network (OP-108) is not wired in
    Flow's add-on yet.
  - The independent-build test of AR-35 (WP13) is external and has not been
    done.

## References

- ADR 0032 (shipped providers), ADR 0056 (context assertion), ADR 0074
  (add-on bundle), ADR 0078 (batch), ADR 0080 (export pages)
- docs/providers/handbook.md
