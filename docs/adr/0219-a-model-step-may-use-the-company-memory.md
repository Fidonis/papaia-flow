---
adr: 0219
title: A model step may use what the company keeps in the memory of the platform
status: Accepted
date: 2026-12-24
deciders:
  - WilhelmSebastian
tags:
  - language-models
  - release
  - security
supersedes: null
superseded_by: null
---

# ADR 0219: A model step may use the company memory

> Adds a setting to the steps of ADR 0084 (`llm@1`) and ADR 0192
> (`llm.tools@1`), a pin to the lock of ADR 0083 and a header next to the
> class of ADR 0155.

## Context

The platform keeps what holds for the whole company: names, terms, rules
for letters. The chat tells it to the model with every question; a workflow
that writes in the name of the same company did not know it, and authors
copied it into every prompt.

The model gateway of the platform adds the entries of the company to a
request of a module when the request asks for them and names its data class.
It adds no entry of a person or a team to such a request, and learns nothing
from it.

## Decision

1. **A setting per step.** `company_memory: true` on `llm@1` and
   `llm.tools@1`. It is a fixed value, never an expression: no value of the
   run decides what a model is told. Absent counts as `false`, so no
   released workflow changes.
2. **Only a header.** The worker sends `x-papaia-memory: company` next to
   `x-papaia-data-class`. The gateway adds the entries up to the lower of
   that class and the class of the route. Flow neither reads nor stores
   them, and the run does not show them. A gateway without the feature, as
   in the standalone edition, ignores the header.
3. **Part of the release.** The setting stands in the definition a second
   person reviews, in the line-by-line compare, and in the lock as
   `company_memory` when it is on. It is part of the evaluation key, so
   switching it on needs a new run of the test set, and that run sends the
   header like the real one.
4. **The editor.** A new model step has it on, under "Firmenwissen
   mitgeben" in the first part of the form. A stored step without the
   setting shows it off. When a step of a connected system that sends (mail,
   web call) reads the result, directly or through steps between them, or
   the model may call such a function itself, the form names that step. An
   answer (`answer@1`) counts when a connected system started the run, as by
   a webhook: it goes back to that system.
   This is a remark, no refusal; values that go through a store, a subflow
   or a condition are not followed.
5. **Templates.** On in `r3-schedule-digest` and in "Neues Dokument
   verschlagworten", whose result goes to colleagues. Off where the result
   is sent to customers (`r1`, `a12`) and where a model reads values out of a
   document (`r2`, `r8`): background there can only get into the values.

## Consequences

- A model that works on a foreign text can be talked into writing what it
  knows into its answer. The class of the workflow bounds what it is told; the
  remark, the review and an approval before the sending step are the rest.
- The entries change without a release. A passed test set shows how the step
  answered with the entries of that day; the pins say that the memory was
  on, not what it held.
- The entries are part of the prompt, so the gateway counts them as tokens
  of the step: against `llm_budget`, and against `max_total_tokens` in every
  round of `llm.tools@1`. A company memory at its limit adds about 10 000
  tokens to a call; the budgets of "Neues Dokument verschlagworten" leave
  room for that.
- The gateway tells functions of `llm.tools@1` public entries only: it asks
  the model again without the others before a call leaves. Such a round can
  take a second model call, whose tokens may be missing in the budget of
  the step.

## Open

- A run as its owner (ADR 0214) could also use what that person and their
  teams keep. That takes a token of the person at the gateway and a proof of
  the module, and is left for a later decision.
