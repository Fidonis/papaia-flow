---
adr: 0186
title: A built-in step works on lists
status: Accepted
date: 2026-12-17
deciders:
  - WilhelmSebastian
tags:
  - definition
  - interpreter
supersedes: null
superseded_by: null
---

# ADR 0186: A built-in step works on lists

> Extends ADR 0063 (pinned values of a run) and ADR 0159 (model answers are
> data). Lifts the upper bound of FA-05.

## Context

Authors filter, sort, deduplicate, group and combine lists all the time: the
open tasks of a team, the new rows of an export compared with yesterday's,
the orders of a customer next to the customer. So far this needed a `for`
loop with `set` steps around it or a long expression in `transform`. A loop
plans one step per element and is slow and hard to read; the expression
language has macros only in a narrow subset (AR-08) and must stay small.

FA-05 bounded the built-in types at 30. The catalogue held exactly 30, so a
new type did not fit. The bound had no reason of its own; the rule behind it
is that everything which touches a foreign system is a provider action.

## Decision

1. **`data@1`** is a built-in step. It takes `input` (a list) and `ops`, at
   most 20 operations applied in order. Its output is the result of the last
   one. It runs inline like `transform` and touches no system.
2. **Operations.**

   | Operation | Fields | Result |
   |---|---|---|
   | `filter` | an expression that gives `true` or `false` | the elements it keeps |
   | `sort` | `by`, `order` (`asc`, `desc`) | the elements in order |
   | `limit` | a number | the first elements |
   | `dedupe` | `by` (optional) | the first element of each key |
   | `group` | `by` | `[{key, items}]` |
   | `split` | `size` | lists of at most `size` elements |
   | `pick` | field names | objects with those fields only |
   | `join` | `with`, `left`, `right`, `mode` (`inner`, `left`) | `[{left, right}]` |
   | `compare` | `with`, `by` | `{added, removed, changed, same}` |

3. **`item` is the element.** In an expression of an operation, `item` is the
   element at hand; `join` evaluates `left` on its own elements and `right`
   on those of `with`. `with` reads no element. The expression language does
   not change. The validator accepts `item` there and nowhere else in the
   step; the `item` of an enclosing loop comes back after the step.
4. **Deterministic.** The sort is stable and puts elements without a key
   last; keys of one sort are all numbers, all texts or all yes/no, anything
   else fails the step. `dedupe` keeps the first element, `group` the order
   in which keys first appear. Keys compare by their canonical JSON text, so
   `true` and `1` differ and objects can be keys. Nothing reads the clock or
   chance.
5. **Bounded.** A list read by the step has at most 10,000 elements (input,
   each intermediate result, `with`); a join gives at most 10,000 pairs and
   is a hash join; the output is at most 1 MiB as canonical JSON. A breach
   fails the step with `invalid_input`, naming the operation.
6. **Pinned.** The output is kept in the checkpoint of the run under the
   step path (ADR 0063); a replay never computes it again.
7. **Model answers.** `data` derives its output from what it reads, like
   `transform` (ADR 0159): an output computed from a model answer stays one.
8. **FA-05 has no upper bound.** A new built-in type needs an ADR and touches
   no foreign system. The test checks that the schema offers exactly the
   listed types.

## Consequences

* Typical list work is one step instead of a loop with helper steps.
* The step's output is visible in a test run and testable alone like
  `transform` (single-step test, ADR 0117).
* The editor offers "Listen bearbeiten"; the operations are entered as
  JSON for now. A form per operation is a later change of the console.

## Alternatives considered

* **More macros in the expression language** (`filter`, `sortBy`, …).
  Rejected: the subset of AR-08 stays small and checkable; a step has a
  name, bounds and an error of its own.
* **The operations as a field of `transform@1`.** Rejected: one type with two
  meanings; it would only have served the bound of 30.
* **Keeping the bound and raising it.** Rejected: any number is arbitrary;
  the rule about foreign systems is what keeps the core small.
