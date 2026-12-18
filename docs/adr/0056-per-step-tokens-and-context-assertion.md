---
adr: 0056
title: Per-step tokens from the IdP and the context assertion
status: Accepted
date: 2026-11-16
deciders:
  - WilhelmSebastian
tags:
  - identity
  - security
  - providers
supersedes: null
superseded_by: 0129
---

> Superseded in part by ADR 0129 on 2026-11-21: the client policy with
> `downscope-assertion-grant-enforcer` (`flow-downscope`) is removed, the
> client that exchanges is `flow-engine` (not `flow`, which is bearer-only),
> and `flow-doctor --realm` reports such a policy instead of requiring it.
> Everything else stays.
>
> Amended by ADR 0196 on 2026-12-18: besides `FLOW_OIDC_RESOURCES` a link of
> the platform catalog is an OIDC resource when its entry names
> `flow-engine` among its approved callers (`azp`, rendered by the core from
> the confirmed pairings). The setting wins for every provider it names; a
> provider still cannot declare itself a resource.

## Context

Second part of WP9. ADR 0012 makes `flow-control` the only place that
acquires tokens, by Keycloak Standard Token Exchange V2 with one audience
per call (SE-02, SE-52, P-01). SE-06 adds a context assertion to every
downstream call, in the format of the Studio context header (ES256, one
scope, token binding, `jti`; P-03), signed only in `flow-control`. SE-93
says who receives token and assertion: an action provider registered as
OIDC resource; person tokens never go to `external`. Up to now every
provider got the ed25519 audience-token stub of ADR 0036, issued by
`flow-control` itself and verified by no provider.

## Decision

- **No stub.** The audience token of ADR 0036 is removed. A provider gets a
  token only if the installation lists it as OIDC resource
  (`FLOW_OIDC_RESOURCES`, `provider=audience`). A provider cannot declare
  itself one: it would otherwise ask for person tokens. Every other provider
  gets no token and no assertion and works over its approved connection
  (AR-57, SE-93); it is still reached only over mTLS with the provider
  certificate (ADR 0034).
- **Token per step** (`exchange.KeycloakExchange`), never stored:
  - `caller`: exchange of the subject token in custody (ADR 0055) with
    `audience` = `scope` = target. The realm's client policy with
    `downscope-assertion-grant-enforcer` refuses a target the subject token
    does not carry (SE-52, T-27).
  - `service`: client credentials grant of the Keycloak client of the
    service identity (`run_as.identity`), `scope` = target.
  - Both authenticate with `private_key_jwt`, ES256, key `idp-client.pem` of
    `flow-control`; no client secret.
  - Flow checks every answer before it reaches a worker: signature and
    issuer, exactly one audience equal to the target (SE-02), lifetime at
    most 300 s (P-01), no `flow-admin`, `flow-breakglass`, `papaia-admin`,
    `admin` or realm-management role (SE-03, T-14), and for `caller` the
    `sub` of the subject token. A failed check refuses the step.
- **Context assertion** (`papaia_flow_contract.context`): header
  `X-Papaia-Studio-Context`, JOSE `typ: papaia-studio-context+jwt`, claims
  as the Studio header with `act = {"sub": "flow:<workflow>@<digest>"}`,
  `ty_app` = workflow, `ty_ver` = deployment digest, `ty_tenant`,
  `ty_scope = tool:<provider>/<action>:<effect>` (effect class from the
  manifest, `write` when undeclared, SE-70), `ty_tok` = SHA-256 of the
  bearer token, `jti` UUIDv4, lifetime 60 s and never past the lease or the
  token (P-03). The same format lets an MCP server that already verifies the
  Studio header verify Flow by configuring Flow's issuer and keys. Key
  `context.pem` (P-256) only in `flow-control`; the public JWKS is written
  next to it for providers.
- **Verification at the provider** (toolkit `provider_app`, modes `off`,
  `log`, `enforce`): the checks of SE-06 in the normative order (`missing`,
  `malformed`, `signature`, `issuer`, `audience`, `expired`, `lifetime`,
  `replay` within 120 s, `token_binding`, `subject`, `scope`). In `enforce`
  a refused call answers `401` with class `auth` and the code; the handler
  never runs. A provider without a route to the IdP still knows that the
  call comes from `flow-control` and that the bearer token is the one Flow
  obtained for this call.
- **Outcomes at the claim.** No subject token or `invalid_grant` from the
  IdP: the run goes to `needs_reauth` without a switch of identity (SE-08).
  A refused exchange or a failed check: the step fails with `token`,
  nothing is sent. IdP unreachable: `not_sent` (retry). Person token for an
  `external` provider: `identity`. No exchange or no signing key configured
  for an OIDC resource: `token` (fail closed). Compensations use the same
  path.
- **Dev stack.** `make dev-idp` (run by `make dev-flow-up`; since ADR 0057
  through `flow-idp setup`) configures the
  realm over the admin API, not the import, so the built-in scopes stay:
  client `flow` with `private_key_jwt` and the public key of `flow-control`,
  client scope and bearer-only client `provider-sql`, the dev CLI asks for
  that scope, service identity `flow-sa-demo` as `private_key_jwt` client
  with the marker role, and the downscoping policy. The sql stand-in is the
  OIDC resource and runs in `enforce` mode. `make dev-demo-tokens` runs one
  step as `caller` and one as `service`.

## Consequences

- **Positive**: one audience, ≤ 300 s, no admin role, checked by Flow and
  not only by the IdP; the assertion ties each call to a release and a
  scope and is useless with another token or a second time; providers that
  are no OIDC resource never see a run token.
- **Negative** (both resolved by ADR 0057): the service identities share the client key of
  `flow-control` (one key in one place, rotation P-08 rotates all of
  them); a key per identity can follow without changing the protocol. The
  realm setup is a script, not part of the realm import. The provider
  checks the bearer token only through the binding of the assertion, not
  against the IdP.
- **Realm check**: `flow-doctor --realm` reads the realm over the admin API
  (read only, token from a file) and reports the legacy exchange (V1) on or
  V2 off, the `impersonation` role or any administration role at `flow` or
  a service identity, `flow` without `private_key_jwt`, with
  `fullScopeAllowed` or without standard exchange, a service identity with
  `fullScopeAllowed`, and a missing downscoping policy (T-14, T-17, T-27,
  SE-04). `make dev-doctor-realm` runs it against the dev realm.
- **Open**: `flow-sts` (SE-54) stays off and is not built.

## Amendment 2026-11-18: `enforce` is the default

The review panel (`docs/m3/review-panel.md`, finding 1, roadmap item 1)
found that a provider with a verifier but no explicit mode checked nothing.
Accepted by the client on 2026-11-18:

- `provider_app` and the sql stand-in default to `enforce`. `log` and `off`
  must be set explicitly. A provider without a verifier is no OIDC resource
  and receives no run token, as before.
- `flow-provider-host` defaults `FLOW_CONTEXT_MODE` to `enforce` and refuses
  to start when the issuer, audience or JWKS is missing (fail closed).
- The conformance suite has a level `context`: with a test key the provider
  trusts, a call without assertion, with an assertion bound to another token
  or with a replayed assertion must answer `401` with class `auth`. A
  provider that is an OIDC resource must pass it.
- `flow-doctor` warns for every provider container that sets
  `FLOW_CONTEXT_MODE` to `log` or `off`.

## References

- Specification: SE-02, SE-03, SE-04, SE-06, SE-52, SE-93, AR-29, AR-57,
  P-01, P-03; T-04, T-14, T-27
- ADR 0012, 0034, 0036, 0053, 0055
