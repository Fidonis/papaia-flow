---
adr: 0045
title: Rights matrix over API and CLI, and the access operations it needs
status: Accepted
date: 2026-11-16
deciders:
  - WilhelmSebastian
tags:
  - m2
  - security
  - api
supersedes: null
superseded_by: null
---

## Context

SE-10 asks for a positive and a negative test per cell of the rights matrix
of part 3.3, over API and command line, as an artefact (M2 WP4). Several rows
had no operation yet: managing bindings, the rights simulation (SE-36) and
the kill switch (AR-22). Other rows belong to later work packages (releases,
promotion, connections, provider approval, break-glass activation).

## Decision

1. **Report.** `make test-matrix` runs
   `packages/flow-services/tests/test_matrix_report.py` against the
   throw-away database and writes `docs/m2/raw/matrix-report.md`: one line
   per action, realm role (the six of 3.3 plus `flow-deployer` and
   `flow-breakglass`) and path (`api`, `cli`), 336 lines. The same test runs
   in `make test-db`, so a failing cell fails the pipeline.
2. **Cases.** Positive: the folder role of the rule on `/demo` and a target
   inside the reach. Negative: outside the reach (another person's run, a
   run not in service mode, a workflow of someone else), without the binding
   for a folder reach, without the role for an installation reach, the
   break-glass role without an activation, and for a cell without a rule the
   role with `owner` on `/demo`. "Allowed" means the request passed the
   access check (not 403 or 404; a state conflict afterwards is reported
   with its code). Payload cells compare the view: the acting person `full`,
   authors and reviewers `redacted` (SE-17); the service payload right
   counts only as a `full` view.
3. **Open cells are named, not hidden.** A cell whose operation or fact
   comes later is reported as `open` with the work package: releases and
   promotion (WP5, WP7), connections and provider approval (WP8), the
   justification and time limit of the support view and the activation of
   break-glass (WP10), the risk level G for `set_trigger` by authors (WP5).
   Their negative cases run already wherever an operation exists.
4. **New operations** (each with its action of the matrix):
   - `GET/POST /access/bindings`, `POST /access/bindings/{id}/revoke`,
     `POST /access/folders` — `manage_bindings` on the folder of the binding
     in the binding's environment (parent folder for a new folder). A
     refused change answers `FLOW-API-ACCESS-CHANGE-REFUSED` with the rule
     that was broken, no object names.
   - `POST /access/simulate` — `audit` ("what may X", SE-36). Realm roles and
     groups of X live in the identity provider; the asker states them, the
     bindings come from the store. "Who may" needs a directory of persons and
     follows with SCIM (WP10).
   - `POST /switches` — `kill_switch` for `folder:/path` and
     `workflow:name`; a reason is required (AR-48). Global, provider and
     capability switches need the installation reach of break-glass and come
     with its activation (WP10). The switch is a command to `flow-control`
     (ADR 0044).
   - CLI: `flow workflow list|get`, `flow access bindings|bind|revoke|folder|
     simulate`, `flow switch SCOPE on|off --reason`.

## Consequences

- The report is evidence for the exit item "rights matrix automated"; it is
  regenerated, never edited by hand.
- Each later work package that brings an operation turns its `open` cells
  into tested ones; the line count stays fixed.
## Addendum (2026-12-31): the environment of a binding

A binding counts in its environment only. API and command take the environment
the installation runs in when none is named; an empty value is refused. The
answer of `POST /access/bindings` holds the binding, and like the list it
names `environment` and `running_environment`. When they differ, the command warns on
stderr: such a right has no effect in this installation. Naming another
environment stays possible.

