---
adr: 0135
title: Expressions are bounded and a code step ships only with its sandbox
status: Accepted
date: 2026-11-21
deciders:
  - WilhelmSebastian
tags:
  - security
  - execution
supersedes: null
superseded_by: null
---

# ADR 0135: Expressions are bounded and a code step ships only with its sandbox

> Adds to ADR 0002 (one CEL implementation) and ADR 0016 (code step only
> later). ADR 0016 stays "Proposed": this ADR decides nothing about the
> runtime of a code step, only the conditions without which none may ship.

## Context

The platform requires that nothing a person, an event or a language model
supplies is executed on the server (PLT-63) and that Flow's expressions are
bounded: nesting 32, length 4096 characters, 100 ms, 16 MiB (FLO-54).

Before this decision an expression was checked against a subset and
evaluated in a helper process with a time limit of 50 ms (P-42). Length and
nesting were bounded only by defaults of the CEL library, reported as a
general error; memory was not bounded. That there is no code step was a fact
of the catalogue, written down nowhere a build would notice.

## Decision

1. **Length and nesting at the check.** `expressions.check` refuses an
   expression of more than 4096 characters before it is parsed
   (`FLOW-EXPR-TOO-LONG`) and one nested deeper than 32 levels
   (`FLOW-EXPR-TOO-DEEP`). The levels are counted on the checked syntax
   tree by Flow itself; the limit of the library is a first line, not the
   rule. The helper process compiles nothing longer either.
2. **Time.** The limit of 50 ms stays (stricter than the 100 ms required).
3. **Memory.** A request larger than 16 MiB is refused before it is sent.
   On Linux the helper caps its own address space (`RLIMIT_AS`) at its size
   after warming up plus 16 MiB; a failed allocation is answered with
   `FLOW-EXPR-MEMORY`. A helper that reported the limit or ended is
   replaced, and the request is tried once in the fresh helper unless that
   helper was fresh already, so memory kept from earlier requests never
   fails an expression that fits. A helper that cannot set the cap on Linux
   does not start. On other systems the cap does not exist; the product
   images are Linux.
4. **Values are data.** Only the text of a definition is parsed for
   `${...}`. A value from an event, a form or a model answer is never parsed
   or evaluated, whatever it contains.
5. **Probes.** `tests/security/expression_probes.yaml` is the fixed list of
   attack probes (nesting, length, repetition, environment, files, network).
   A test runs every probe on every build.
6. **No code step, and the conditions for one.** The catalogue of the
   delivery (built-in step and trigger types, actions and triggers of the
   shipped providers) contains no block that runs supplied program code or
   shell commands. `scripts/check_code_step.py` (`make check-code-step`,
   part of `make lint`) fails the build when a block whose name says that it
   runs code enters the catalogue without
   - `tests/security/code_step_sandbox.toml` declaring its own process, no
     network, no file system, no credentials, a time limit and a memory
     limit, and
   - `tests/security/code_step_probes.yaml`, its own collection of attack
     probes with at least three probes each for network, file system,
     credentials, time, memory and process. The probes of the expression
     field do not count.
7. **Acceptance.** Introducing execution on the server later (a code step,
   free queries, a computing environment) needs its own acceptance with its
   own collection of attacks. Passing the check of point 6 is a condition
   for shipping, not that acceptance.

## Consequences

- **Positive**: a breach of a bound has its own error code with a next step
  in German and English; memory of one expression cannot take down a
  service; the rule about code steps is checked by the build.
- **Negative**: run data read by an expression is in effect limited to a few
  MiB, since request, parsed values and the copies of the evaluation share
  the 16 MiB. Large contents belong in artifacts.
- **Negative**: after a memory failure the helper is started again, which
  takes longer than an evaluation.
- **Neutral**: the check of point 6 reads names and declarations. That the
  server code executes nothing is the static suite (`make check-static`).

## Alternatives considered

- **Counting allocations inside the helper** — covers only the Python side,
  not the CEL library.
- **A memory limit of the container** — bounds the service, not one
  expression; a breach would end the service.
- **Only the limits of the library** — they are defaults of a dependency and
  could change with an update without a failing test.

## Addendum 1 (2026-12-30): one more attempt after the time limit (#242)

On a host under load the first run after a start ended for good because one
expression, a plain read of `env`, was aborted after 56.7 ms. The first
evaluation of a fresh helper takes about 1 ms, so the time went to a process
that was not scheduled, and nothing said so.

1. **One more attempt.** An expression that exceeded the 50 ms is evaluated
   once more by the helper that replaces the killed one, with the same limit.
   A second timeout ends the step as before. Expressions are pure, so the
   second attempt repeats no effect. The protection stays: every attempt is
   aborted from outside after 50 ms, and a costly expression gets two of them
   instead of one, never more.
2. **A named reason.** The error of the run carries a code of the catalogue:
   `FLOW-EXPR-TIMEOUT`, `FLOW-EXPR-MEMORY`, or `FLOW-EXPR-FAILED` for an error
   in the expression. The code is stored with the run, shown on its page and
   written to the log. The message of the evaluation can hold data of the run;
   it stays with the payload of the run.
3. **Starting again.** The page offers to go on after a time limit only: what
   succeeded is kept (ADR 0116), so nothing is done twice. For the other
   reasons it asks to check the expression and its values.

Considered and not chosen: a limit in CPU time (it would let a helper that
waits hold the planner for as long as the host is busy, and needs a wall-clock
limit on top) and a longer warm-up of the helper (measured: the first
evaluation is far below the limit).

## References

- `docs/cel-subset.md`
- ADR 0002, ADR 0016, ADR 0103
- FLO-54, PLT-63
