---
adr: 0195
title: The code step runs JavaScript in a WebAssembly sandbox
status: Proposed
date: 2026-12-17
deciders:
  - WilhelmSebastian
tags:
  - security
  - code-step
supersedes: null
superseded_by: null
---

# ADR 0195: The code step runs JavaScript in a WebAssembly sandbox

> Decides the runtime that ADR 0016 proposed and meets the conditions of
> ADR 0135. Until the check of ADR 0135 passes, no code step ships.

## Context

Some transformations do not fit the built-in steps or the expression
language. ADR 0016 proposed a WebAssembly runtime from 1.1 on; ADR 0135 set
what a code step has to prove before it ships (own process, no network, no
file system, no credentials, time and memory bounds, probes per property).

## Decision

1. **`code@1`** runs a JavaScript function `(input) => output` over JSON. The
   source is at most 16 KiB and part of the behaviour digest; the output is
   checked against an optional `output_schema`.
2. **Runtime.** A JavaScript interpreter compiled to WebAssembly (QuickJS)
   runs in wasmtime inside a separate process of `flow-runner`, one process
   per call, started without credentials and without network namespace.
3. **No imports.** The module gets no WASI file system, no sockets, no clock
   of the host and no random source; input arrives on standard input, output
   leaves on standard output, both JSON of at most 1 MiB.
4. **Bounds.** Fuel and an epoch deadline bound the time (default 1 s, at
   most 10 s); a store limit bounds memory (default 64 MiB, at most 256 MiB).
   A breach ends the step with `code_limit`.
5. **Proof.** `tests/security/code_step_sandbox.toml` and
   `code_step_probes.yaml` (ADR 0135) are written with the step; at least
   three probes per property run in CI against the real runtime.
6. **Prototype first.** A spike (`spikes/i-wasm/`) shows the bounds with
   wasmtime and a module without imports before the step is built.

## Findings of the spike

`spikes/i-wasm/` (wasmtime 51.0.0, 17.12.2026) shows the bounds with hand
written modules: fuel ends an endless loop, the epoch deadline ends it after
about the set time when fuel is unlimited, the store limit refuses memory at
1, 64 and 256 MiB, and a module that imports network, files, clock or random
never starts with an empty linker. A call in its own process with only
`PATH` in the environment takes about 36 ms, the call alone about 2 ms.
Still open before this ADR is accepted: the QuickJS module (size, start
time, memory at rest) and the probes of ADR 0135 against it.

## Consequences

* Authors can write a short function where nothing else fits, without code
  reaching the network, files or secrets.
* One more runtime to keep current; its updates follow the dependency rules.

## Alternatives considered

* **Python in a container.** Rejected: process isolation alone, larger
  surface, slower start.
* **JavaScript in the host interpreter (embedded engine).** Rejected: shares
  the memory of the worker.
