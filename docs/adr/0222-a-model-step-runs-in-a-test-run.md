---
adr: 0222
title: A model step runs in a test run
status: Accepted
date: 2026-12-29
deciders:
  - WilhelmSebastian
tags:
  - console
  - language-models
  - security
supersedes: null
superseded_by: null
---

# ADR 0222: A model step runs in a test run

> Extends the job kind `trial_read` of ADR 0180 to the model step of
> ADR 0084 (`llm@1`). Builds on ADR 0163 (test run) and ADR 0155 (data class
> at the gateway).

## Context

A test run called only blocks whose declared effect is `read`. A model step
has no provider and no declared effect, so flow-control refused it as a
writing block. An author who tested a workflow with a model step saw the
step fail with "A test run never writes, sends or deletes"; the model was
never asked, and the author could not tell whether the prompt worked.

A model step sends the prompt and the data of the step to the model gateway
of the platform and gets an answer. It writes, sends or deletes nothing in a
system of the company. The gateway already judges every request by its data
class (ADR 0155), and flow-control already checks the route of a model for
the data class of a run (FA-06, ADR 0084).

## Decision

1. **`llm@1` is a reading step of a test run.** flow-api queues it as
   `trial_read` like a reading block, with the type, the configuration and
   the data class of the draft. Test data the author keeps for the step
   still wins over the call (ADR 0185).
2. **The route is checked twice.** flow-control checks the route of the
   model for the data class of the draft when it queues the step and again
   at the claim, against the routes in force. A refused route is a failed
   step with `FLOW-TRIAL-READ-REFUSED` and the reason of the routes
   (`model_route_unknown`, `model_route_forbidden`, `model_class`); nothing
   is sent. Without known routes the step is refused.
3. **No token, Flow's own key.** The claim of a model step carries no token,
   no context assertion and no target. The worker calls its local `llm`
   executor, that is the gateway with Flow's own key, with the data class of
   the claim (never a value of the step's input) and one attempt.
4. **A fixed cap.** The answer is capped at 2000 tokens, or the step's
   `max_tokens` when it is lower. A test run has no run and no deployment,
   so the budgets of ADR 0084 do not apply; the cap and the queue limit of
   ADR 0180 bound what a test run can spend.
5. **Plain reasons.** A failed model call keeps the code the worker reports
   (`FLOW-MODEL-UNREACHABLE`, `FLOW-MODEL-CLASS`, `FLOW-OUTPUT-INVALID` and
   the other codes of the model step), and the console says why in plain
   words.
6. **Audit.** Each claim is one entry of the governance chain and, in the
   stack, one `papaia.audit/1` row with the audience `model-gateway`, the
   person and the result; no prompt and no answer.
7. **`llm.tools@1` stays refused.** Its tools may write. The refusal names
   the class `model_tools`, and the console says that the tools could write.

## Consequences

- An author sees the answer of the model in the test run and can tell a
  prompt that works from one that does not.
- A test run with a model step costs tokens of the gateway. They are not
  recorded in `llm_usage`, which counts the tokens of runs; the gateway
  counts them under Flow's key.
- A route withdrawn while a test run waits ends the step at the claim.
