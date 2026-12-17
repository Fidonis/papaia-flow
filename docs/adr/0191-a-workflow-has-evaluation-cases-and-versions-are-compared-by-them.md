---
adr: 0191
title: A workflow has evaluation cases and versions are compared by them
status: Accepted
date: 2026-12-17
deciders:
  - WilhelmSebastian
tags:
  - release
  - test-run
supersedes: null
superseded_by: null
---

# ADR 0191: A workflow has evaluation cases and versions are compared by them

> Extends ADR 0083 (test sets of a model step) to the whole workflow, using
> the regression replay of `regression.py`.

## Context

A model step has a test set that gates its release. A workflow as a whole
has none: whether a new version answers the known cases as well as the old
one is checked by hand. Authors want to keep a set of cases and compare two
versions on it.

## Decision

1. **Cases of a workflow.** A workflow keeps up to 50 evaluation cases in
   `spec.ui.evaluations` (outside the behaviour, like test data, ADR 0185):
   trigger input, scripted results of the steps that call systems, and the
   expectation.
2. **Four kinds of checks** on the output of the run or of a step: `exact`
   (equal), `contains` (text or list contains), `schema` (JSON Schema), and
   `judged` (a model route grades the answer against a written criterion
   and gives pass or fail with a reason). `judged` needs a model route the
   workflow may use and counts against its budget (ADR 0083).
3. **Running.** Cases run as regression replays (ADR 0093): no system is
   called, every planned step takes its scripted result, model steps too.
   `GET /workflows/{name}/versions/{version}/evaluation?against=<v>` runs
   the cases of a version on it and on another one; a check looks at the
   output of the run (`output`), of a step (`steps.<id>`) or at the
   rendered configuration of a step (`config.<id>`). Nothing is stored.
4. **Comparing versions.** The console runs the set on two versions and
   shows per case: both results, and whether it got better, worse or stayed.
   A release may require that no case got worse (`FLOW_EVALUATION_GATE`,
   off by default).
5. **Data.** Cases are entered by authors; the console asks not to use real
   personal data, as for test data. A case never reads a real run.

## State of the build

Built: the cases, the checks `exact`, `contains` and `schema`, the replay
on two versions and the table on the versions page. Each version is
replayed with the `env.*` values pinned in its own lock file, as its runs
read them. `FLOW_EVALUATION_GATE=on` on flow-control and flow-api refuses
a release in which a case fails that passed on the active version
(`FLOW-REL-EVALUATION-WORSE`); every path into an environment prepares the
release and so meets the gate. Not built yet: `judged`
runs in the worker as a test set of ADR 0083 does; until then it is
reported as not run and counts neither way, also for the gate.

## Consequences

* A change to a prompt or a branch is checked against the known cases in
  one click.
* The model judge is a model call and costs budget; exact checks cost nothing.

## Alternatives considered

* **Cases from real runs.** Rejected for the reason of ADR 0185 decision 3.
* **Only model tests (ADR 0083).** Rejected: most failures come from the
  steps around the model.
