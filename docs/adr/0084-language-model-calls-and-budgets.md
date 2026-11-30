---
adr: 0084
title: Language-model calls through the platform gateway, budgets at the claim
status: Accepted
date: 2026-11-18
deciders:
  - WilhelmSebastian
tags:
  - llm
  - worker
  - runtime
supersedes: null
superseded_by: null
---

# ADR 0084: Language-model calls through the platform gateway, budgets at the claim

## Context

Until now the worker answered `llm@1` with a stand-in: a fixed text, no
model (`FLOW_WORKER_STANDINS=llm`). Roadmap item 15 asks for the real call
and for budgets of tokens and cost, per run and per period, enforced with a
named error.

The papaia platform runs one model gateway with the common chat-completions
interface. Its own services reach it at `http://<gateway>:4000/v1` with a
key of their own and name a model by its alias. Flow is an add-on that uses
platform services as they are (ADR 0074); it calls no model directly
(FA-06).

The worker has no database access (B-04). flow-control hands out every step
at the claim and records every result at the report.

## Decision

### 1. The call

The worker sends `llm@1` to `POST {FLOW_LLM_GATEWAY_URL}/chat/completions`
with the key read from the file `FLOW_LLM_GATEWAY_KEY_FILE` (never an
environment value). The request holds:

- `model`: the alias of the step;
- `messages`: `system`, then the fixed `prompt`, then the run data of
  `input` as JSON in a message of its own, prefixed as data and not
  instructions (TB5);
- `max_tokens`: the answer cap of the claim (section 3);
- `response_format` with the JSON schema when the step has
  `output_schema`.

The output of the step is `text`, `data` (the parsed answer with a schema),
`model` and `usage` (tokens, and the cost when the gateway reports it in
`x-litellm-response-cost`).

The answer is untrusted (SE-43). With `output_schema` it must be JSON valid
against it, else the step fails with `invalid_output` (SE-45); its tokens
still count.

Outcomes:

| Answer | Outcome |
|---|---|
| 200 with a valid answer | ok |
| 429, 5xx | retryable (with `Retry-After`) |
| other status | permanent, `gateway_refused` |
| no connection | not sent |
| connection lost after sending | unknown outcome; a model call only reads, so the engine may repeat it |

Selection in the worker: `FLOW_WORKER_STANDINS=llm` keeps the stand-in
(tests, dev stack); else `FLOW_LLM_GATEWAY_URL` turns on the gateway call;
else the worker runs no `llm` step.

### 2. Route at the claim

At the claim flow-control checks the alias of an `llm` step against the
routes in force (ADR 0083) for the data class of the run. A route that is
not listed or not allowed fails the step before anything is sent:
`FLOW-LLM-ROUTE-REFUSED`. The routes in force decide, not those of the
release, so withdrawing a route stops its use at once (FA-06).

### 3. Budgets

The definition may set `llm_budget`: `run_tokens`, `period_tokens`,
`run_cost`, `period_cost`, `period` (`day` or `month`). The installation may
set the same in the environment file. Each limit in force is the lower of
the two; the period is the definition's, else the installation's, else a
month. The effective budget is pinned in the lock file (ADR 0083), so a
change is a change of behaviour.

flow-control enforces it at the claim, before the worker gets the step:

- usage so far is summed per run and per workflow and environment since the
  start of the period (UTC);
- when any limit is reached, the step fails with `FLOW-LLM-BUDGET-EXCEEDED`;
  nothing is sent;
- else the answer cap is the step's `max_tokens`, lowered to what is left
  of the run and period token budgets.

At the report flow-control records tokens and cost of the call in
`flow_api.llm_usage` (run, workflow, environment, step, tokens, cost, time;
no prompt, no answer).

A step refused at the claim carries the reason and its code in the step
output; the worker calls nothing.

### 4. Test-set runs

The worker claims test-set runs (ADR 0083) with the same call. They do not
count against a workflow budget; the gateway's own limits apply.

## Consequences

- **Positive:**
  - One path to every model: the platform gateway with Flow's own key.
  - Route and budget are checked in flow-control before anything is sent;
    the worker needs no database.
  - Each refusal has a named error code in both languages.
- **Negative:**
  - The check is per claim. Steps of the same workflow claimed in parallel
    may each get the remaining cap, so a period can be exceeded by at most
    the answers in flight.
  - Cost is known only after a call; a cost limit stops the next call, not
    the one that crosses it.
  - Cost is recorded only when the gateway reports it.
- **Not measured:**
  - No call against a real model of the platform was made; the tests use a
    gateway double over HTTP.
- **Open:**
  - The add-on bundle does not yet join the worker to the gateway network
    or hand it a key; that needs a per-service key from the platform
    (SUITE-P04).

## References

- Roadmap item 15; FA-06, SE-43, SE-45, SE-61, SE-70, TB5, B-04
- ADR 0074, ADR 0083
- Upstream proposal SUITE-P04
