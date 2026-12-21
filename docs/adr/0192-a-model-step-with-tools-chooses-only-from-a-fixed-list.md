---
adr: 0192
title: A model step with tools chooses only from a fixed list
status: Accepted
date: 2026-12-17
deciders:
  - WilhelmSebastian
tags:
  - model
  - security
supersedes: null
superseded_by: null
---

# ADR 0192: A model step with tools chooses only from a fixed list

> Extends ADR 0159 (foreign content is data; model answers never choose
> targets). Decision 3 of ADR 0159 (no tools are sent) stays for `llm@1`.

## Context

Authors want a step in which a model works on a task in several rounds and
uses tools: look up a customer, read a document, search the knowledge map.
ADR 0159 forbids that a model answer chooses a target. A model that may call
any tool would break that rule.

## Decision

1. **`llm.tools@1` ("Sprachmodell mit Funktionen"; the console says "Funktion" for a tool) is a new built-in step.**
   It takes a model route, a task (system text and prompt), input and
   `tools`: a closed list of tool references fixed in the definition (a
   provider action, an `mcp@1` tool of a pinned server or a link action),
   each with fixed fields the model cannot change (connection, server,
   identity).
2. **The model chooses only among these tools** and only their free
   arguments; the validator treats the tool list like any target field: it
   never comes from a model answer (`FLOW-MODEL-SELECTS-TARGET`). An argument
   the model fills is data; the step is model-dependent (ADR 0159
   decision 2).
3. **Bounds.** `max_rounds` (at most 20), `max_tokens` in total and a time
   limit; a breach ends the step with `tools_limit` and the transcript so far.
4. **Writing tools need a person.** A tool whose effect is `write`, `send` or
   `delete` is called only after an approval of the call (the assignees of
   the step, shown with the arguments); `read` tools run directly. An
   installation may forbid writing tools in this step altogether.
5. **One identity.** Tools run under the identity of the run (ADR 0133),
   never with more rights; each call is a step attempt of its own with audit,
   retries and the egress rules of a normal step.
6. **Output.** The final answer (text or data by `output_schema`), the list
   of tool calls with the size of their results, and usage. The transcript is
   run payload and follows its view rules and retention.

## State of the build

Built: the step type with its form and catalogue entry; the walk plans each
round as `<id>[r]/model` and each call as `<id>[r]/call[i]`, with an
approval `<id>[r]/call[i]/approve` before a tool whose effect is `write`,
`send` or `delete` (or none). Every call is checked against the list
first: a tool not on it, arguments that are not an object, name a fixed
field or do not fit `input_schema`, and more than five calls in a round are
refused and never made; the model reads why in the next round. Arguments
are data and are never rendered as expressions. The gateway sends tools
only for a round of this step, never for `llm@1`. A breach of `max_rounds`
ends with `tools_limit` and the transcript. Every rule on model steps
holds for this step too (`MODEL_TYPES`): its answer counts as the answer of
a model for targets (ADR 0159), each round is admitted on the route and
budget of the run (ADR 0084), the model route is pinned in the lock, and
every tool of the list is pinned like a step of its own (provider,
connection, effect).

`FLOW_MODEL_TOOLS_WRITE=off` lets a model of the installation call reading
tools only; the release check refuses any other
(`FLOW-REL-MODEL-TOOL-WRITES`). The effect a tool declares decides whether
its calls wait for an approval, so it may not be milder than the effect its
provider registered (`FLOW-REL-MODEL-TOOL-EFFECT`).

`max_total_tokens` bounds the tokens of all rounds together as the gateway
counts them: each round may answer with no more than is left, and once it
is spent the step fails with `tools_limit`, the tokens used and the
transcript. The run budget of ADR 0084 admits each round as before.

The run page shows the rounds of the step under "Runden mit Funktionen":
what the model answered in each round, which tools it asked for and
whether each was called, failed, waits or was not called (refused or not
approved). It reads only the step records the page has, so without the
payload of the run it names the rounds and withholds their content.

A run goes through flow-control and the worker as any other: each round
is admitted on the route and budget of the run and its usage is counted per
round, each call is claimed and reported as a step of its own, and the next
round reads what the calls returned.

`packages/flow-services/tests/test_gateway_live.py` runs the step and a
model judge (ADR 0191) with the wiring of the worker against a real
gateway an operator names (`FLOW_LIVE_GATEWAY_URL`,
`FLOW_LIVE_GATEWAY_KEY_FILE`, `FLOW_LIVE_MODEL`); without them it is
skipped. Open: its first run against the gateway of the platform.

## Consequences

* A model can use tools without picking where data goes.
* Every tool call is visible in the run like a step.

## Alternatives considered

* **Any tool of a server.** Rejected: the model would choose the target.
* **Lifting ADR 0159 decision 3.** Rejected: `llm@1` stays a single call
  without tools; the step with tools is a separate, bounded one.
