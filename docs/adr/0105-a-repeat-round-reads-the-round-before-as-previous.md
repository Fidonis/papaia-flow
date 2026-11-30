---
adr: 0105
title: A repeat round reads the round before as previous
status: Accepted
date: 2026-11-18
deciders:
  - WilhelmSebastian
tags:
  - expressions
  - control-flow
supersedes: null
superseded_by: null
---

# ADR 0105: A repeat round reads the round before as previous

## Context

A step in the body of `repeat@1` may read only steps that ran before it in
the same round. A later step of the round before is refused as
`FLOW-EXPR-FORWARD-REFERENCE`. A loop that carries a value from one round
to the next, such as the follow-up question of A12, had to park it in the
workflow state (`state.set` / `state.get`). That is two extra steps per
round, a state key per run, and a value that outlives the run (ADR 0093,
findings).

At run time the planner already kept the latest output of each step under
`steps.<id>`, so a later step of the round before was technically there.
Two ways were open:

- **Allow `steps.<id>` for a later step of the body** and let it mean the
  round before. The same expression would then mean "this round" or "the
  round before" depending on where the step stands in the body. In round 0
  it would fail at run time, and the validator could no longer tell a
  mistake from an intent.
- **An explicit root `previous`**: the steps of the body that ran in the
  round before.

## Decision

1. **New root `previous`.** Inside the body of a `repeat`, `previous.<id>`
   is the result (`output`, `error`) of step `<id>` of that body in the
   round before. Only steps that ran in that round are in it, so a step
   skipped by `when` is absent rather than stale. In round 0 `previous` is
   an empty map. Templates test with `has(previous.<id>)` or
   `'<id>' in previous`.
2. **The innermost repeat counts.** A nested `repeat` starts with an empty
   `previous` in every round of the outer one and restores the outer
   `previous` when it ends. `for`, `switch`, `try` and `block` inside the
   body do not change it.
3. **`steps.<id>` keeps its meaning**: the latest output of the step, from
   whichever round it last ran in. A6 relies on this after its loop, and
   forward references inside the body stay refused.
4. **The validator checks every read.**
   - `previous` outside a repeat body is refused, and so are the header of
     the repeat (`until`, `when`, `max`) and the body of a `batch` inside
     the repeat (its chunks run as their own runs). The code is
     `FLOW-EXPR-PREVIOUS-OUTSIDE`.
   - `previous.<id>` must name a step of the body of the innermost
     enclosing repeat, else `FLOW-EXPR-PREVIOUS-STEP`. An unknown id is
     `FLOW-EXPR-UNKNOWN-STEP`.
5. **No new risk.** `previous` holds step results of the same run that
   `steps` already exposes. It adds no I/O and no cost beyond a map of at
   most the body's steps per round. Its reads appear in the referenced
   paths like `steps` reads (AR-07), so the taint analysis (AR-47) sees
   them.
6. **Replay.** The planner tells from object identity which outputs a round
   recorded. A `for` checkpoint (ADR 0063) now saves and restores only the
   outputs of its own body. Before, it saved all outputs, which would have
   brought outputs of older rounds back as new ones.

## Consequences

- A12 drops its state steps. A `set@1` step `open` in the body picks the
  question: `previous.again` in later rounds, `first` in round 0.
- Definitions that used `previous` as a name of their own cannot: it is a
  root now, like `item`.

## Verification

- `packages/flow-definition/tests/test_validator.py::test_a_repeat_body_reads_the_round_before_as_previous`,
  `::test_previous_is_only_a_step_of_the_enclosing_repeat`,
  `::test_a_later_step_of_the_body_is_still_a_forward_reference`.
- `packages/flow-interpreter/tests/test_planner.py::test_a_round_reads_the_round_before_as_previous`,
  `::test_nested_repeats_keep_their_own_rounds`,
  `::test_checkpoint_keeps_the_rounds_of_a_repeat_with_a_loop`.
- Template `a12-llm-classification`: its regression file compares the
  question of each round.
