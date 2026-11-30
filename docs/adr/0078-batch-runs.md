---
adr: 0078
title: Batch over rows in runs of their own
status: Accepted
date: 2026-11-18
deciders:
  - WilhelmSebastian
tags:
  - batch
  - runtime
  - interpreter
supersedes: null
superseded_by: null
---

# ADR 0078: Batch over rows in runs of their own

## Context

`batch@1` was in the definition format and was refused at load (ADR 0030,
"mass channels, M4").

FA-33 asks for `batch` over rows or pages in sub-runs, with an error list and
continuation. Its acceptance is A9 with scattered failing rows and a restart
in the middle: every row is processed exactly once or is on the error list.

GW-16 sets the bounds:

- 1,000,000 rows per run;
- chunks of 500 rows by default, settable from 1 to 5,000;
- 8 chunks at a time by default, at most 32.

Two limits rule out running the rows inside the parent run:

- One run takes at most 50,000 step executions (GW-18).
- The replay walks the definition over all recorded steps of a run
  (ADR 0030), so one run with a million rows would not work.

## Decision

### 1. Definition

```yaml
- id: rows
  type: batch@1
  items: "${steps.export.output.pages}"   # rows, or artifact references
  size: 500          # GW-16: 1..5000
  parallel: 8        # GW-16: 1..32 (new field)
  max_errors: 100    # optional; without it the batch never stops on errors
  steps: [...]       # the body, once per row; `item` is the row
```

The validator refuses two shapes:

- **`FLOW-BATCH-NESTED`:** a batch inside a batch.
- **`FLOW-BATCH-END`:** an `end` inside the body. It would end a whole chunk
  and leave the remaining rows of the chunk unprocessed.

### 2. Two plan steps

The planner splits the step at path `p` into two plan steps, as it does for a
subflow (ADR 0064):

**`p/start`.** It carries:

- the evaluated `items`;
- `size`, `parallel` and `max_errors`;
- the JSON Pointer of the step;
- a *frame*.

The frame holds only what the body reads from outside itself: the outputs of
the earlier steps it names, the trigger if it reads it, and `now` of the
parent. These are found statically from the validator's expression list. A
frame over 64 KiB (GW-01) fails the step with `batch_frame_too_large`.

**`p`.** It waits for the signal `batch.done` with the batch as
correlation.

- Its output is the summary: total, processed, failed, skipped, and the
  first 20 errors.
- A batch that stopped at `max_errors` fails the step with `batch_failed`.
  `try` and `on_error` apply to it.

### 3. Where the rows come from

flow-control executes `p/start` itself; the claim never reaches a worker.

`items` is one of three things:

- **Inline rows:** a list of objects, at most 10,000 (GW-15). Above that the
  step fails with `batch_inline_limit`.
- **An artifact reference:** `{ref, sha256, …}`, as the upload of AR-62
  answers.
- **A list of such references:** pages.

An artifact must belong to this run in one of two ways:

- it was uploaded for an execution of one of the run's steps (execution id
  `<run>:…`); or
- it was uploaded for the subscription of the run's trigger.

Two checks apply to the checksum:

- It is checked on reading (AR-21).
- If the reference names a checksum, it must match the stored one.

Media types:

- `application/json` is an array of rows.
- `application/x-ndjson` is one row per line.

Every row must be an object ("Objekt-Zeilen"). Anything else fails the step:

- `forbidden` for a foreign or altered artifact;
- `invalid_input` for a value that is not rows;
- `batch_too_large` above 1,000,000 rows.

The batch and all its chunks are written in one transaction. A repeated start
finds the batch and loads nothing twice. A crash before the commit leaves
nothing; the step is then reported as not sent.

### 4. Chunk runs

flow-control advances the open batches in each round of the control loop.

A chunk becomes a run of the same deployment. That run has:

- the same run mode and the same starter as the parent;
- no concurrency key, because the parent holds the workflow's key and a
  chunk must not queue behind it;
- the event `{source: urn:papaia:flow:batch, type: batch, data: {pointer,
  path, offset, rows, frame}, parent}`.

**Starting exactly once.** The engine starts a chunk run under a new
**start key** `batch:<batch>:<chunk>` (`flow_exec.runs.start_key`, unique,
immutable). A start repeated after a crash returns the run started before.
The window between "the engine started the run" and "flow-control noted it"
is safe, and the A9 test cuts exactly this window.

**The rows live once.** As soon as a chunk's run has started, the chunk's
copy of the rows is dropped; the rows then live only in that run.

**No forged chunk runs.** The interpreter plans a run as a chunk only for
this exact source and type. The source cannot come from outside:

- trigger sources are `urn:papaia:flow:<workflow>:<trigger>`;
- manual starts are `urn:papaia:flow:api`;
- subflow children are `urn:papaia:flow:subflow`.

Without this, a forged event could run a body and skip the steps before it,
such as a `validate`. A chunk run is also never retried by hand
(`FLOW-BATCH-CHUNK-RETRY`), because a second run would process its rows
again.

### 5. A chunk run

The chunk run walks the body once per row. Its paths are named after the row
number in the whole batch (`rows[1234]/put`), so idempotency keys stay unique
across chunks (AR-13).

Each row is walked as if inside `try`. A failed step or a failed expression
puts the row on the chunk's error list with:

- the step;
- the error class;
- a detail cut to 500 characters.

The next row continues after that. A step with `on_error: continue` does not
make its row fail.

The replay checkpoint (ADR 0063) keeps the rows already walked, so a replay
does not walk them again.

### 6. Collecting results and finishing

**Collecting.** A finished chunk run hands its failed rows to
`flow_api.batch_errors`. That table has at most one entry per row, so the
error list holds each row at most once.

A chunk run that does not succeed as a whole (cancelled, timed out) puts
every one of its rows on the error list as `chunk_<state>`, with the run.
Its rows may have been processed in part; the list says so and names the
run.

**The error limit.** Once `max_errors` is exceeded, no further chunk starts.
The chunks still waiting are counted as skipped. The batch fails after its
running chunks end.

**A parent that ends takes its chunks along:**

- chunks that ended keep their result;
- running chunk runs are cancelled, and their rows go on the error list;
- chunks not started count as skipped;
- the governance chain gets `run.batch_cancelled`.

**Delivery.** The end of a batch is handed to the waiting step once.

**On hold.** While the installation is on hold after a restore (SE-66), no
chunk run starts.

### 7. Error list

`GET /runs/{run}/batch-errors?step=&after=&limit=` pages the list by row
(at most 500 per page).

- Visibility is that of the run.
- The error detail follows the payload rights of the run (SE-55).

The step output carries only the first 20 errors.

## Consequences

- **Positive:**
  - A9 holds across a restart: every row exactly once or on the error list.
  - The engine's guarantees (lease, idempotency key, review on an unknown
    outcome) apply to each row unchanged.
  - The start key closes the crash window of starting a run.
- **Negative:**
  - A chunk run is a run in the run list. Its parent is in its input.
  - The rows are copied once into the chunk table, then once into the chunk
    run's input.
  - Batch tables hold run data. Their deletion follows the run-data rights
    of WP10, which are not built yet.
- **Not measured:**
  - The throughput at the full amount of GW-16 is not measured. The tests
    cover the mechanics: 100 rows, 15 chunks, a restart, failing rows,
    pages, the limit, cancellation. FA-02's run "with the amount of GW-16"
    belongs to WP10 (measurement) and to A9 in the demo installation (WP12).
- **Open:**
  - The shipped providers do not hand out rows as artifacts yet. `sql`
    `query` and `docs` CSV return rows inline. An export mode
    ("result as artifact pages") is the next step for A9 in the demo installation.

## References

- FA-33, FA-02, GW-01, GW-15, GW-16, GW-18, AR-13, AR-21, AR-62, SE-55, SE-66
- ADR 0030, ADR 0063, ADR 0064
