---
adr: 0191
title: A workflow has evaluation cases and versions are compared by them
status: Proposed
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
3. **Running.** Cases run as regression replays (no system is called; the
   steps that call systems take the scripted results); model steps run
   against their pinned route as in ADR 0083. A run of the set is queued and
   kept with its results per case.
4. **Comparing versions.** The console runs the set on two versions and
   shows per case: both results, and whether it got better, worse or stayed.
   A release may require that no case got worse (`FLOW_EVALUATION_GATE`,
   off by default).
5. **Data.** Cases are entered by authors; the console asks not to use real
   personal data, as for test data. A case never reads a real run.

## Consequences

* A change to a prompt or a branch is checked against the known cases in
  one click.
* The model judge is a model call and costs budget; exact checks cost nothing.

## Alternatives considered

* **Cases from real runs.** Rejected for the reason of ADR 0185 decision 3.
* **Only model tests (ADR 0083).** Rejected: most failures come from the
  steps around the model.
