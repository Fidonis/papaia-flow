# Expressions: subset and bounds

Expressions are written in CEL (ADR 0002). They appear only in the text of a
definition, inside `${...}`, in the fields the editor shows under "Advanced".
Flow allows a fixed subset and bounds every expression (AR-07, AR-08, AR-09,
FLO-54). The lists below are the constants of
`packages/flow-definition/src/papaia_flow_definition/expressions.py` and
`packages/flow-interpreter/src/papaia_flow_interpreter/evaluator.py`; a test
keeps this page and the code equal.

## What an expression reads

The roots `trigger`, `steps`, `env`, `input`, `now`, `item`, `previous` and
`settings`: the data of the run and nothing else. `env` is the environment
block of the workflow, not the environment of a process. There is no root and
no function for files, the network, the process environment or secrets.

What an event, a form or a language model supplies is a value. Only the text
of the definition is parsed for `${...}`; a value that contains `${...}` or
CEL syntax stays text and is never evaluated (FLO-54-A3).

## Allowed operators and functions

| Group | Names |
|---|---|
| Comparison | `==` `!=` `<` `<=` `>` `>=` `in` |
| Logic | `&&` `\|\|` `!` `? :` |
| Arithmetic | `+` `-` `*` `/` `%` |
| Access | `.field` `[index]` `has()` |
| Size and text | `size` `startsWith` `endsWith` `contains` `matches` |
| Conversion | `string` `int` `double` `timestamp` `duration` |
| Bounded text functions (ADR 0103) | `join` `base64.encode` `base64.decode` `htmlEscape` `icalEvent` `table` `htmlTable` |
| Address of an entry of an app (ADR 0227) | `entryLink` gives `{app, page, entry}` of `<origin>/a/<app>/<page>/<entry>`, at most 2048 characters |

Everything else is refused with `FLOW-EXPR-OUTSIDE-SUBSET`: the macros `all`,
`exists`, `exists_one`, `map` and `filter` (they repeat over data), `uint` and
`bytes` literals and every other function. An unknown name is
`FLOW-EXPR-UNDECLARED`.

## Bounds

| Bound | Value | Where | Error |
|---|---|---|---|
| Length | 4096 characters | check of the definition, before parsing | `FLOW-EXPR-TOO-LONG` |
| Nesting | 32 levels of operators, calls, member accesses and literals around the innermost operand | check of the definition | `FLOW-EXPR-TOO-DEEP` |
| Time | 50 ms per evaluation (the platform allows 100 ms); the helper process is killed and replaced, and the expression gets one more attempt with the same limit | evaluation | `FLOW-EXPR-TIMEOUT` |
| Memory | 16 MiB for the expression and the run data it gets | evaluation | `FLOW-EXPR-MEMORY` |

The check runs when a definition is validated, released and deployed, and
again before every evaluation. A refused expression never reaches the process
that evaluates.

Evaluation runs in a helper process of its own with an empty environment. The
time limit is enforced from outside. It is wall-clock time, so on a busy host a
helper that was not scheduled exceeds it without having evaluated anything;
that is why the expression is tried once more in the fresh helper. A second
timeout is final. An expression that fails for another reason during the
evaluation (a missing value, a wrong type) is `FLOW-EXPR-FAILED` and is not
tried again. The run keeps the code (`error_code`) and the log of flow-control
names run, step and code, never the message or a value. The memory limit has two parts: a request
larger than 16 MiB is refused before it is sent, and on Linux, where the
product runs, the helper caps its address space at its size after start plus
16 MiB, so the kernel refuses anything beyond it. A helper that reports the
limit or ends is replaced; no other service is affected. On other systems
(development machines) only the first part applies.

## Attack probes

`tests/security/expression_probes.yaml` is the fixed list of probes for the
expression field: very deep nesting, very long text, large repetition and
access to the environment, files and the network (FLO-54-A2).
`packages/flow-interpreter/tests/test_expression_probes.py` runs every probe:
it is refused by the check with the named code, or its evaluation ends with a
defined error inside the limits, and the same evaluator answers the next
request. A new probe is one entry in the list.

## No code step

No block of the catalogue runs program code or shell commands that a person,
an event or a language model supplies (FLO-54-A1, PLT-63). ADR 0135 fixes the
conditions under which a code step may ever ship; `make check-code-step`
checks them on every build.
