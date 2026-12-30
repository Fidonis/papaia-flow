---
adr: 0083
title: Release gate for language-model steps
status: Accepted
date: 2026-11-18
deciders:
  - WilhelmSebastian
tags:
  - release
  - llm
  - governance
supersedes: null
superseded_by: null
---

# ADR 0083: Release gate for language-model steps

## Context

Roadmap item 15 of the M3 review panel: a release with an `llm@1` step must
not be approved on a reading of its text alone. What a language model does
with a prompt shows only when it runs.

The specification sets the frame:

- FA-06: `llm` only through the gateway of the platform; the model follows
  the data class; a model that is not allowed fails before the call.
- SE-50, DS-06: `special` and `professional_secret` only to local models.
- SE-70: the default is "LLM local"; every relaxation is a logged policy
  change (T-63).
- SE-11, T-65: the deployment digest covers prompts and model bindings; a
  change of behaviour needs a new approval.
- F2, B-04: flow-control processes no foreign data; the worker has no
  database access.

The suite already has a routing policy. papaia Studio keeps a catalogue of
model aliases of the platform gateway, each with a location (`local`, `eu`,
`third_country`) and the highest data class it may receive (`LlmModelEntry`),
and presets that say which locations each data class may use (`llm_routing`:
`small`, `midsize`, `large`, `codetermined`, `strict`, `public_sector`). A
second policy in Flow would drift from it.

## Decision

### 1. Model routes: Studio's policy, read from the environment

`papaia_flow_release.routes` holds Studio's presets unchanged and Flow's
default `local` (every class only `local`, no alias known). An installation
names its routes in the `model_routes` part of the environment file:

```json
"model_routes": {
  "preset": "midsize",
  "models": [{"alias": "local-small", "location": "local", "max_class": "professional_secret"}]
}
```

A route is allowed for a run when its location is allowed for the data class
of the run by the preset and the class does not exceed `max_class`. An
unknown data class counts as the highest (SE-50).

The floors of the presets are checked when the file is loaded: `special` and
`professional_secret` only `local`; no `third_country` from
`partner_contact` up; a higher class never gets a location a lower class
does not have. A file that breaks a floor does not load.

flow-control writes the digest of the routes in force to the governance
chain at start (`llm.route_policy`) whenever it differs from the last entry.
The first entry away from the default is the logged relaxation of SE-70.

Until the platform publishes the catalogue itself (upstream proposal
SUITE-P04), the operator copies the aliases from Studio's catalogue into
the environment file.

### 2. Pins in the lock file

The lock file gets a component `llm`, written only when the workflow has an
`llm` step (older digests stay as they are):

- per step (by JSON pointer): the model alias, the route with its digest
  (`null` when the alias is not listed), the digest of the prompt (`system`,
  `prompt`, `input`, `output_schema`), whether the prompt is dynamic, the
  digest of the test set, the number of cases, `min_pass` and `max_tokens`;
- `budget`: the effective budget (ADR 0084).

Because the lock is part of the deployment digest, a change of prompt,
route, test set or budget is a change of behaviour (SE-11, T-65).

When the routes of the installation change later, the drift check reports
the step (`model route changed` or `no longer listed`, AR-45).

A route that the policy forbids for the class of the workflow is a plan
issue (`FLOW-REL-MODEL-ROUTE-FORBIDDEN`): such a workflow is never
submitted.

### 3. Test sets in the definition

`llm@1` gets `tests`: `min_pass` (share of cases that must pass, default 1)
and 1 to 50 `cases`. A case has a `name`, an `input` that replaces the
step's `input`, and `expect` with at least one check:

- `schema: true`: the answer is JSON valid against `output_schema`;
- `contains` / `excludes`: strings that must or must not occur (case
  folded);
- `equals`: the parsed answer (without a schema: the trimmed text) equals
  the value;
- `fields`: the parsed answer has these field values.

The test set never reaches the call configuration.

### 4. Test-set runs

`POST /releases/{id}/evaluation` (`flow release evaluate`) queues a run for
a submitted release. The run stands for an evaluation key: the hash of
environment, workflow and the `llm` pins. A cosmetic change keeps the key,
so an adopted release keeps its evaluation.

Refused before anything is queued:

- `FLOW-RELEASE-LLM-ROUTE-UNKNOWN`: a pinned alias is not listed in the
  routes;
- `FLOW-RELEASE-LLM-PROMPT-DYNAMIC`: `system` or `prompt` contains an
  expression; run data belongs in `input`, which each case replaces;
- `FLOW-RELEASE-LLM-TESTSET-MISSING`: a step has no test set.

A worker claims the run (`/worker/v1/evaluations/claim`, one-time token,
lease of 15 minutes), calls the pinned alias once per case with the fixed
prompt and the case input, and checks the answer itself. It reports one
result per case: the name of the first failed check (or empty) and the
tokens. The answer never leaves the worker (F2, SE-61). flow-control
decides per step with `min_pass`; the run passes when every step passes.
Request and verdict are chained (`llm.evaluation_requested`,
`llm.evaluated`).

### 5. The gate

The latest finished run of the release's evaluation key decides. Without a
passed run, `decide` with `approve` (any slot) and `activate` (approved,
self-approved and adopted paths) are refused with
`FLOW-RELEASE-LLM-EVALUATION-REQUIRED`. A later failed run withdraws an
earlier pass. A run answered by the stand-in is refused with
`FLOW-RELEASE-LLM-EVALUATION-STANDIN`, unless flow-control runs with
`FLOW_LLM_ACCEPT_STANDIN=1` (dev stack only).

### 6. Risk

An `llm` step lifts the risk level to at least T (reason `llm_step`), so a
workflow with a language model is never self-approved as G.

## Consequences

- **Positive:**
  - No release with a language model is approved or activated without a
    passed run of exactly the pinned prompt, route and test set.
  - One routing policy for the suite: Studio's presets and floors, Flow's
    default `local`.
  - Relaxations of the routes are in the governance chain.
- **Negative:**
  - The routes are copied into the environment file until the platform
    publishes them (SUITE-P04).
  - A test-set run costs model calls; they count against the gateway, not
    against a workflow budget.
  - Prompts with expressions in `system` or `prompt` cannot be released; run
    data must go through `input`.
- **Not measured:**
  - No test-set run against a real model of the platform was made; the
    tests use a model double and the stand-in.
- **Open:**
  - Group restrictions of Studio's catalogue (`required_groups`) are not
    read; Flow runs as a service principal.

## References

- Roadmap item 15 (`docs/m3/review-panel.md`); FA-06, SE-11, SE-50, SE-51,
  SE-58, SE-61, SE-70, DS-06, T-54, T-63, T-65, AR-45, F2, B-04
- ADR 0073, ADR 0074, ADR 0084
- Upstream proposal SUITE-P04

## Addendum 1 (2026-12-30): the console starts and shows the test-set run

The gate of this ADR could be met on the command line only: the console said
that a passed run was missing and named no place to start one, so a workflow
with a model step could not be released in the browser (#262).

1. **The review page carries the run.** `GET /releases/{id}` adds
   `evaluation`: the state of the newest run (`missing`, `queued`, `running`,
   `passed`, `failed`), the code the gate would answer now, the failed cases by
   the names the definition gives them, and `may_start`, the right of
   `POST /releases/{id}/evaluation`. It is null without a model step. No answer
   of the model is in it. It is display only; flow-control decides the gate as
   before.
2. **An open run does not withdraw a pass.** The gate reads the newest finished
   run, so the page shows both: a second run that is still running, and an
   approval that is possible.
3. **`impossible` offers no run.** Where a pin of the lock keeps every run from
   helping (route unknown, prompt with run data, no test set), the page says
   what to change in the workflow.
4. **The right is unchanged.** Whoever may edit the workflow starts the run. A
   reviewer without that right reads who can; giving the reviewer the button
   would widen a right, which a fix must not do.
5. **A stand-in result is a warning.** Whether it counts is a setting only
   flow-control knows (`FLOW_LLM_ACCEPT_STANDIN`), so the page names it and
   leaves "Freigeben" open; flow-control refuses it where it does not count.

Not started by the submission itself: a run costs model calls, and a version
may be rejected before anyone needs one.
