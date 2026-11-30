---
adr: 0049
title: One installation per environment, promotion by bundle, rollback against the current policy
status: Accepted
date: 2026-11-16
deciders:
  - WilhelmSebastian
tags:
  - m2
  - security
  - governance
supersedes: null
superseded_by: null
---

## Context

M2 WP7 covers AR-36 (environments `prod`, `dev`, `test` separate bindings,
variables, service identities, subscriptions, state and runs), AR-37
(promotion moves the definition digest, the lock file is made anew in the
target, every way into `prod` is a submission approved there, the CI
identity never approves), AR-38 (rollback to an earlier deployment digest
after a check against the current policy) and SE-12 c (overlay, add-on and
bundles from other installations only create drafts). Part 3.3 has the row
"Promotion nach `prod`": the operator executes, a reviewer confirms, the
administrator may do both.

Until M1, flow-api and flow-control already served the one environment of
their `FLOW_ENVIRONMENT` file, and releases carry the environment name. What
was missing: nothing stopped two stacks of different environments from
sharing one database, a promotion path, a rollback, and flow-control still
loaded definitions from `FLOW_WORKFLOWS_DIR` without any approval.

## Decision

1. **One installation serves exactly one environment.** Separation by
   construction: own database (state, runs, subscriptions), own environment
   file (connections and variables), own signing key of flow-control (service
   identity and audience tokens), own PKI. The environment name is one of
   `prod`, `dev`, `test`; any other name stops the service at start.
2. **The database knows its environment.** flow-control records the
   environment in `flow_api.installation` on its first start and refuses any
   later start with another one; flow-api waits for the record and refuses a
   mismatch. A `test` stack pointed at the database of `prod` does not start.
   Bindings keep their environment column (3.3); only those of the
   installation's environment take effect.
3. **Promotion by bundle.** `GET /workflows/{name}/export` (`flow workflow
   export`) writes a `FlowBundle`: workflow, source environment, definition,
   definition digest, deployment digest and the persons of its release. `POST
   /promotions` (`flow workflow promote`) in the target needs
   `execute_promotion` (operator, administrator). The target checks that the
   definition has the digest named, plans it in its own environment (a new
   lock file and deployment digest), classifies it itself and stores a
   submission with `promoted_from`. A bundle from the own environment is
   refused. Nothing is activated by the import.
4. **Approval in the target.** A promoted release needs the slots of its
   level. If the target would need no release (level G, cosmetic change), it
   needs slot `confirm` instead, decided over `POST
   /releases/{id}/confirm` (`flow release confirm`) with `confirm_promotion`
   (reviewer, administrator). The authors named by the bundle are added to
   the authors of the release: they can only exclude approvers, never admit
   one. The promoter is the submitter and never approves. Activation is the
   normal `activate_release` (operator, administrator).
5. **Bundles only create submissions** (SE-12 c). The alternative of SE-12 c
   for signed bundles of a registered publisher (admin acceptance plus a
   second person) is not built; the stricter path holds for every bundle.
6. **No file path activates.** `FLOW_WORKFLOWS_DIR` is removed. Overlay and
   add-on files that create proposals come with GitOps (OP-24, OP-26).
7. **Rollback.** `POST /workflows/{name}/rollback` (`flow workflow rollback`)
   names an earlier deployment digest of the installation. It needs
   `set_trigger` for the release's folder and level. flow-control takes the
   release that was active with that digest and refuses when it is blocked
   or unknown, when a capability it uses is blocked today (kill switch
   `global`, `provider:<name>`, `capability:<cap>`, or a provider that is not
   `accepted`: `FLOW-ROLLBACK-BLOCKED`), or when planning it today gives
   another deployment digest, so its approval no longer covers it
   (`FLOW-ROLLBACK-POLICY-CHANGED`; a new submission is needed). A valid
   rollback activates the old release again, supersedes the current one and
   writes `release.rolled_back` into the governance chain.

## Consequences

- A second environment is a second stack with its own database and keys;
  the dev compose file runs one (`dev`).
- The source installation's claims in a bundle are not trusted for anything
  but the record; the target installation decides alone.
- An installation started once with the wrong environment name has to be
  set up anew; the record is not changed by any command.
- Open: signed bundles with publisher keys (SE-12 c second path), the
  authenticated author list of signed commits (SE-12 a, with GitOps), change
  windows per environment (AR-32, SOLL).
