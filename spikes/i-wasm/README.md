# Spike (i): bounds of a WebAssembly sandbox

Throw-away code (see `spikes/README.md`). It checks the bounds that
ADR 0195 needs before a code step is built: a module without imports runs in
wasmtime with fuel, an epoch deadline and a memory limit; input and output
pass only through its memory; each call can run in a process of its own
without the environment of the host.

The modules are written by hand in the WebAssembly text format. The
JavaScript interpreter (QuickJS compiled to WebAssembly) is not part of the
spike: it is a module like these, with more instructions.

## Reproduce

```sh
cd spikes/i-wasm
uv run --group dev pytest -q -s tests
```

## Results (17.12.2026, dev VM, wasmtime 51.0.0)

| Probe | Result |
| --- | --- |
| Pure function over the memory (reverse of the input) | holds |
| Endless loop, fuel 1 000 000 | ends with a fuel trap in well under 2 s |
| Endless loop, fuel unlimited, epoch deadline 0.5 s | ends by the epoch interrupt after about 0.5 s |
| Memory grows until refused, limits 1, 64 and 256 MiB | the grow is refused at the limit, the module traps |
| Module that imports network, files, clock or random | never instantiated: unknown import with an empty linker |
| Input above 1 MiB | refused before any run |
| One process per call with only `PATH` in the environment | holds; process start and call about 36 ms, the call alone about 2 ms |

## Findings

* Fuel and epoch are both needed: fuel bounds the work, the epoch bounds
  the wall time also when the work is cheap per instruction.
* An empty linker is the simplest form of "no imports": a module that
  asks for anything does not start, so there is nothing to deny at run time.
* The start of a Python process dominates the cost of a call. A pool of
  prepared runner processes, each serving one call and then exiting, would
  keep the isolation and cut the wait.
* Open: the size and start time of the QuickJS module, the memory it needs
  at rest, and the probes of ADR 0135 written against it.
