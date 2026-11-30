---
adr: 0102
title: A lean contract package for providers
status: Accepted
date: 2026-11-18
deciders:
  - WilhelmSebastian
tags:
  - providers
  - sdk
  - packaging
supersedes: null
superseded_by: null
---

# ADR 0102: A lean contract package for providers

## Context

OP-107 asks that a customer can build a provider from the offline package
without internet (B-02). AR-51 says a provider uses only the contract.

The SDK (ADR 0079) imports nine modules of `papaia_flow_contract`: `spec`,
`limits`, `signing`, `sealing`, `context`, `tls`, `pki`, `metrics` and
`tracing`. The distribution `papaia-flow-contract` also carries the Flow side
(ingress, registry, consumer, poller, migrations), so it depends on `asyncpg`
and on `papaia-flow-engine`. A provider image therefore installed the
database driver and the engine, and the template's `wheels/` directory
needed them too. ADR 0079 left the split open.

## Decision

1. **New package `packages/flow-contract-core`.**
   - Distribution `papaia-flow-contract-core`, import name
     `papaia_flow_contract_core`, MIT.
   - It holds the nine modules and the contract documents
     (`documents/`, the OpenAPI and JSON Schema files).
   - It depends on `cryptography`, `httpx`, `jsonschema`, `pyyaml`,
     `starlette` and `uvicorn` only. All of these were already locked, so no
     new third-party dependency was added.
2. **The SDK depends on the core package, not on `papaia-flow-contract`.**
   - SDK sources, tests and the template's conformance test import
     `papaia_flow_contract_core`.
   - The SDK's architecture test allows only this package among the Flow
     packages.
3. **The Flow side keeps its import names.**
   - `papaia_flow_contract.<module>` for the nine modules is now an alias.
   - The alias file replaces itself in `sys.modules` with the core module.
     Both names are therefore the same module object, and state, patches
     and class identity are shared.
   - A star import gives type checkers the public names.
   - Code of the Flow side, the shipped providers and the services is
     unchanged. Merge work with other branches stays small.
4. **`papaia-flow-contract` depends on the core package**, so the Flow side
   installs exactly what it did before.

## Consequences

- A provider installs `papaia-flow-sdk`, `papaia-flow-contract-core` and
  their libraries. There is no `asyncpg` and no Flow-side package.
- `packages/flow-contract-core/tests/test_lean_build.py` shows four things:
  - the locked closure of the SDK has no Flow-side package;
  - the core imports only its libraries;
  - SDK, conformance tool and a generated provider work while every
    Flow-side module is blocked from import;
  - both wheels build with `uv build --offline` and install with
    `uv pip install --offline` into an empty environment that then has none
    of the Flow-side packages.
- `make sdk-wheels` writes both wheels into `dist/sdk-wheels/`. The offline
  package of a release takes them, together with the locked third-party
  wheels. The step that assembles the offline package (OP-64) is not part of
  this decision.
- Shipped providers (`papaia-flow-providers`) still depend on
  `papaia-flow-contract`. They are built from the Flow image, not from the
  offline package.
- The aliases are a transition: new code imports `papaia_flow_contract_core`.

## Alternatives considered

- **Make `asyncpg` and the engine an optional extra of
  `papaia-flow-contract`.** Rejected. The provider image would still carry
  the Flow side's code (ingress, registry, migrations), and a missing extra
  shows up only at import time.
- **Rewrite every import in the repository.** Rejected for now. It touches
  about a hundred files on parallel branches and gains nothing at run time.

## References

- AR-35, AR-51, OP-64, OP-107, B-02; ADR 0019 (dependency policy), ADR 0079
