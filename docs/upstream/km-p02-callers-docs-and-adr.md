# KM-P02: README and ADR: persons and per-workflow service principals

| | |
|---|---|
| Target | `papaia-knowledge-map` at `f62ec8c` (`f62ec8ca07999cb1bc192b1f4bd80958d56b3979`) |
| Status | draft, not filed |
| IDs | KM-01 (documentation part), SE-85 (documentation part); decision C3; panel findings 9 and 12 |
| Dependencies | KM-P01 (the README text describes the one-audience profile). |
| Patch | `km-p02-callers-docs-and-adr.patch` |

## Problem

- `README.md:190-192`: "use the map **with the identity of its user**,
  never with a service account". Workflows that wait for an event run as
  `service` (papaia Flow ADR 0011) and have no user at run time.
- `README.md:197-198`: recommends listing another resource server's
  audience in `OIDC_AUDIENCE`, which KM-P01 removes.
- The repository has no `docs/adr/` directory at `f62ec8c`, so the rule has
  no recorded decision.
- Panel finding 9: `src/mapstore/models.py:63-86` and `src/rbac.py:65-87`
  strip governance keys (`ropa_ref`, `data_subjects`, ...) from every
  response. This is correct, but the README does not tell consumers where to
  get these values instead.

## Proposal

- New `docs/adr/0001-persons-and-per-workflow-service-principals.md`
  (status `proposed`) with the amended rule: "never a shared or broad-role
  service account; per-workflow service principals with owner-approved
  narrow roles are allowed, declared as caller type `service`". It lists the
  acceptance conditions (SE-80), the refusals (SE-82) and the duties for
  `service` callers (KM-04, KM-05, KM-14, KM-02).
- README "Integrating other assistants": the rule, a caller-type table, and
  the note "until the server enforces the `service` conditions, grant map
  access to persons only". The identity step names token exchange plus the
  client allowlist as the only path.
- README "Handling labels": consumers, including workflow steps, get the
  `handling` label only; record-of-processing references and data subjects
  come from the operator's governance file. No code change: the stripping
  stays.

## Acceptance criteria (tests)

- Document check: README no longer says "never with a service account";
  it links the ADR; the ADR states the rule word for word.
- The ADR number `0001` is unique in `docs/adr/`.
- `uv run --frozen --offline pytest -q` stays green (documentation only).
  Checked on a fresh clone at `f62ec8c`: `git apply --check` passes alone
  and after `km-p01-token-profile.patch`; with both applied the suite gives
  `188 passed`.
- The enforcing tests are those of KM-P04 to KM-P08; the ADR's
  "Confirmation" section names them.

## Security impact

Documentation only. It defines the trust boundary for KM-P04 to KM-P08.
The README keeps service principals out until the server enforces the
conditions, so merging this alone opens nothing.
