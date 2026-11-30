---
adr: 0103
title: Bounded text functions of the template stage
status: Accepted
date: 2026-11-18
deciders:
  - WilhelmSebastian
tags:
  - expressions
  - templates
supersedes: null
superseded_by: null
---

# ADR 0103: Bounded text functions of the template stage

## Context

AR-09 asks for a template stage without side effects for mail bodies,
tables and prompts; its acceptance is that A7 puts a table into the mail
body. The expression subset (ADR 0002) has no comprehension macros
(`map`, `filter`, `all`, `exists`): they would hide reads behind iteration
variables and their cost is only bounded by the fixed budget of the
implementation. Without them a list of rows cannot become text. A7
therefore rendered its table with the `docs` provider (`csv_write`), a
provider round trip for pure formatting, and no template could join a list
or base64-encode a text for a mail attachment (ADR 0093, findings).

## Decision

1. **Six functions join the subset**, declared once in
   `papaia_flow_definition.functions` and used by both the checker and the
   helper process that evaluates:

   | Call | Result |
   | --- | --- |
   | `<list>.join(separator)` | scalar items as text, by the interpolation rules (AR-46); null is empty; a list or map item is an error |
   | `base64.encode(text)` | standard base64 of the UTF-8 bytes |
   | `base64.decode(text)` | the UTF-8 text; line breaks and spaces are ignored; invalid base64 or bytes that are not UTF-8 are an error |
   | `table(rows, columns)` | aligned text: header line, rule, one line per row; line breaks in a cell become spaces; a missing key is an empty cell |
   | `htmlTable(rows, columns)` | an HTML table; every column name and cell is escaped |
   | `htmlEscape(text)` | `& < > " '` escaped |

2. **Bounded.** At most 10 000 items or rows (the comprehension budget of
   ADR 0002) and 32 columns; every result at most 64 KiB of UTF-8 (GW-01, the
   inline step output). Above a bound the evaluation fails with a message
   naming the function; it does not truncate. The size of the result
   (padding, separators and HTML escaping included) is computed before the
   result is built, so an oversized result is never allocated: the time
   limit P-42 does not bound memory. The time limit applies on top: the
   functions run inside the helper process, which is killed from outside.
3. **Pure.** The functions read only their arguments. They reach no file,
   network, environment or clock, and add nothing to the roots of the
   language. The reads of an expression stay those of its arguments, so
   the referenced paths (AR-07) and the taint analysis (AR-47) are
   unchanged.
4. **Macros stay outside the subset.** A table is the case AR-09 names.
   A general `map` would bring back what ADR 0002 left out.
5. **Regression files compare rendered configuration.** `expect.config`
   names a step path and the keys of its rendered configuration to compare.
   A7 shows the table in its mail body this way.

## Consequences

- A7 renders its body with `table` and `htmlTable` and no longer calls
  `docs/csv_write@1`.
- A template that needs a CSV file with formula neutralisation still uses
  `docs/csv_write@1`: `table` is for reading, not for spreadsheets.
- A value interpolated into an HTML body must be wrapped in `htmlEscape`;
  the stage does not escape by context.

## Verification

- `packages/flow-definition/tests/test_functions.py`: results, shapes,
  bounds just below and above 64 KiB, subset and type check.
- `packages/flow-interpreter/tests/test_evaluator.py::test_text_functions_in_the_helper`,
  `::test_a_text_function_beyond_its_bound_fails_the_expression`.
- `packages/flow-interpreter/tests/test_templates.py::test_the_rendered_configuration_of_a_step_is_compared`
  and the A7 regression file.
