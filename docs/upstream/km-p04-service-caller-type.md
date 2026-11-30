# KM-P04: Caller type `service`: accept per-workflow principals, refuse shared accounts

| | |
|---|---|
| Target | `papaia-knowledge-map` at `f62ec8c` (`f62ec8ca07999cb1bc192b1f4bd80958d56b3979`) |
| Status | draft, not filed |
| IDs | KM-01 (test part); SE-80, SE-82; T-18; decision C3 |
| Dependencies | KM-P01, KM-P02. KM-P05 to KM-P09 build on it. |
| Patch | None. The patch follows when the map maintainers agree on the design. |

## Problem

- `src/auth/models.py:8-14`: `Caller` has `sub`, `preferred_username` and
  `roles`. There is no caller type and no `azp`.
- `src/auth/oidc.py:126-130` builds the caller from roles only.
- `src/mcp_app/middleware.py:44-63` knows 401 only; nothing answers 403.
- `src/service.py:132-144`: `Viewer` keeps only the roles, so a caller type
  would be lost before trimming and telemetry.

## Proposal

- `Caller` gains `caller_type` (`person` or `service`) and `azp`.
- A token is `service` when it carries the marker role
  (`KM_SERVICE_MARKER_ROLE`, default `flow-service-identity`). It is then
  accepted only when:
  - its issuer and `azp` are on the allowlist (KM-P01, KM-P03);
  - it carries a valid context assertion that binds it to one workflow.
- Refused with 403 (`shared_account`):
  - the platform client itself (`KM_SHARED_CLIENTS`, e.g. `flow`);
  - a `service` token without a workflow binding;
  - a `service` token with an admin role.
- `Viewer` carries `caller_type` and a principal id to the service layer.

## Acceptance criteria (tests)

- A `service` token with marker role, listed `azp` and valid assertion gets
  a trimmed answer.
- One refusal test per missing condition (no marker, unlisted `azp`, no or
  invalid assertion).
- 403 for the `flow` client itself, for a token without workflow binding,
  for a token with an admin role.
- A person token without the marker role behaves as today.

## Security impact

Adds a principal type, fail-closed: anything that is not clearly a
per-workflow principal is either a person (and trimmed as one) or refused.

## Open point

The map has no verifier for the context assertion. Its format, signing key
and claim name are defined by papaia Flow; the map maintainers need to agree
how the map checks it (shared JWKS or token-exchange claim). This is the
main reason there is no patch yet.
