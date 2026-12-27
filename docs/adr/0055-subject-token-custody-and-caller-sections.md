---
adr: 0055
title: Custody of subject tokens and the section rule of caller
status: Accepted
date: 2026-11-16
deciders:
  - WilhelmSebastian
tags:
  - m2
  - identity
  - security
supersedes: null
superseded_by: null
---

## Context

WP9 builds the token broker in `flow-control` (SE-02, SE-08, SE-39, AR-43).
ADR 0011 is accepted with the fallback of SE-39 d: `caller` only for
synchronous single sections, `approver` and `owner` not offered. ADR 0012
makes `flow-control` the only place where person tokens live and the only
enforcer of P-05, because exchanged tokens outlive the subject token. Up to
M1 a person-started run carried only the person id; the token stayed in
`flow-api`.

This ADR is the first part of WP9: custody and the section rule. The
exchange with Keycloak per step and the context assertion follow in their
own ADR.

## Decision

- **Hand-over.** When a person starts a run of identity `caller` (or retries
  one), `flow-api` puts the verified session token into the start command to
  `flow-control` over mTLS (SE-39 a). It keeps nothing: the token is in no
  stored answer, no idempotency record and no log. A service identity cannot
  start a `caller` run.
- **Check in `flow-control`.** `flow-control` verifies the token again
  (issuer, signature, audience `flow`) and requires the person of the run
  (`person_id` = `started_by`); it does not rely on `flow-api`.
- **Custody.** The token is sealed with AES-256-GCM in the UNLOGGED table
  `flow_broker.subject_tokens`. The key is derived per run (HKDF-SHA256,
  info = run id) from the active master key of the secret keyring (ADR
  0051), which lives outside the database; the run id is associated data, so
  a sealed token moved to another run does not open. Only the owner role of
  `flow-control` has privileges on the schema; the role of `flow-api` has
  none (T-29). UNLOGGED keeps the table out of WAL, physical backups and
  replicas; a logical dump must use `--no-unlogged-table-data` (operations
  manual, `docs/operations/backup.md`).
- **Section.** A `caller` run is one section ending at
  `min(exp, hand-over + 600 s) - 5 s` (P-05). A step is handed to a worker
  only if its deadline (claim + step timeout) lies within the section.
  Otherwise the run goes to `needs_reauth`, the claim is withdrawn and does
  not count as an attempt, and no other step of the run is handed out: there
  is no switch to `service` and no renewal of the subject token (SE-08,
  T-24). Start and deposit happen under one lock with the admission, so no
  step of a new run is claimed before its token is sealed.
- **Re-authentication.** `POST /runs/{id}/reauth` continues a run in
  `needs_reauth` with the token of the request; `flow-control` accepts only
  the person who started the run. Hand-over to another person by
  `flow-admin` or a delegation rule (SE-08, G4-14) comes with WP10.
- **Deletion.** Every control round deletes tokens whose section ended and
  tokens of runs that left the active states. A re-authentication replaces
  the row.
- **Validator.** The step timeouts of a `caller` run (300 s for a step
  without one, GW-21) add up to at most 600 s, else
  `FLOW-IDENTITY-SECTION-TOO-LONG` (T-74). Waiting steps were already
  rejected (ADR 0011).

  *Amendment (#106):* only steps with a step plan of their own count, with
  their time limit or 300 s without one. A container (`try`, `block`,
  `switch`, `for`, `parallel`, `repeat`) counts by its steps. The kinds the
  planner works out itself (`UNPLANNED_KINDS`: the containers, `set`,
  `transform`, `data`, `end`) count 0 s, so a guard made of a try and a
  value step or an end no longer makes a run too long. The count is an
  estimate before the save; the runtime check of the section (a step is
  claimed only when its deadline lies within the section, otherwise the run
  goes to `needs_reauth`) stays the real bound. Known gaps (#107): a loop
  counts its steps once, `llm.tools` counts once despite `max_rounds`, and
  `validate` counts 300 s although its review runs inline.

## Consequences

- **Positive**: the subject token never leaves `flow-control`, is useless
  without the master key and the run id, and cannot outlive the section; an
  expiring section never silently changes the identity.
- **Negative**: with the dev realm's 300 s access tokens a `caller` step
  needs an explicit short timeout (a step with the default 300 s never fits
  the section). A crash of PostgreSQL empties the table: open `caller` runs
  go to `needs_reauth`. The hint of T-74 for sections above 300 s needs a
  warning level in the validator, which does not exist yet; only the hard
  limit of 600 s is enforced.
- **Open**: per-step tokens from the Keycloak exchange and the context
  assertion (SE-02, SE-06, T-04, T-14, T-17, T-27) replace the audience-token
  stub of ADR 0036 in the next part of WP9.

## References

- Specification: SE-02, SE-08, SE-15, SE-39, AR-43, P-05; T-24, T-29, T-74
- ADR 0011, 0012, 0036, 0044, 0051
