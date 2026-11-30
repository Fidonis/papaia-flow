# Answers to the callers of webhooks

A trigger `webhook/receive@1` answers its caller with `202` once Flow has
accepted the event. A trigger may declare another answer (ADR 0121):

```yaml
triggers:
  - id: terminal
    type: webhook/receive@1
    config: {path: hall-fault-reports, profile: standard}
    answer:
      mode: step          # ack: the fixed answer at once; step: wait for an answer step
      timeout_s: 8        # 1 to 30; the installation ceiling applies on top
      data_class: internal  # public (default) or internal: who may read the answer
      fallback: {status: 202, body: {status: received}}
steps:
  - id: reply
    type: answer@1
    status: 201
    headers: {content-language: en}
    body: {status: recorded, reference: "${steps.store.output.rows[0].ref}"}
```

The event is always persisted first. Only then does the receiver hold the
caller, and never longer than the wait. The run goes on whatever the caller
got. The template `s3-form-reference` shows the whole pattern.

A workflow that answers its caller takes data only from sources at or below
the data class of the answer (`FLOW-REL-ANSWER-SOURCE-CLASS`): a connection
needs a data class of its own (an approved connection object, or
`data_class` of the connection in the environment file), an action of an
add-on the `data_class_max` of its approved declaration; an action with
neither is refused. The data class of the workflow alone is not enough.
A subflow counts with the sources of its released child (up to five levels
deep); `state.get` reads only the workflow's own namespace (`scope:
workflow`), the shared namespace of the folder is refused. Steps inside a
`batch` count like any other step; `artifact.get` is refused (it reads by
content address, not by run).

## What the caller can get

| Situation | Answer |
|---|---|
| no `answer` declared | `202 {"status": "accepted"}` as before |
| `mode: ack` | the declared `fallback` (default `202 {"status": "accepted"}`), at once |
| `mode: step`, the run's first `answer` step ran in time | that answer |
| the run ended without an answer, or no run started (filter `when`) | the fallback, at once |
| no answer within the wait | the fallback |
| too many callers wait already | the fallback, at once |
| Flow did not take the event | `503` with `Retry-After`, as before |

Bounds of every answer: status `200`, `201`, `202`, `204`, `400`, `404`,
`409` or `422` (no redirect, no server error); media type
`application/json` or `text/plain` (never HTML); headers only
`content-language`, `etag`, `last-modified`, `retry-after`; body at most
16 KiB. Every answer carries `cache-control: no-store` and
`x-content-type-options: nosniff`. Nothing of the request is reflected.

Only the first answer of a run counts; later `answer` steps succeed with
`answered: false` and are recorded in the audit (`answer_ignored`). A
repeated delivery of the same event id gets the same stored answer for one
hour.

## Settings

| Setting | Service | Meaning |
|---|---|---|
| `FLOW_ANSWER_COMPUTED` | flow-control | lets `answer` steps send data of the run. Empty (default): on under `standard`, off under `kritis`; `off` switches them off, and such a step then fails with `FLOW-ANSWER-OFF` and the caller gets the fallback. A fixed answer (`mode: ack`) needs no switch. `on` is refused under `kritis`. |
| `FLOW_ANSWER_TIMEOUT_MAX_S` | flow-ingress | longest wait of a caller; default 10 (GW-05), at most 30; under `kritis` at most 10 |
| `FLOW_ANSWER_WAITS_PER_TRIGGER` | flow-ingress | callers waiting per subscription; default 20, `kritis` 10 |
| `FLOW_ANSWER_WAITS_MAX` | flow-ingress | callers waiting per process; default 100, `kritis` 50 |

The receiver of webhooks bounds its own held requests as well (20 per hook,
100 in all) and sends the fallback above them.

Why the switch: SE-40 allows a computed answer as declared in the release,
bounded as above and of data class at most `internal`; under `kritis` only
the fixed acknowledgement (owner's decision of 20.11.2026, ADR 0121
amended). The release shows a computed answer as the capability
`webhook:answer`; an installation can still turn it off with
`FLOW_ANSWER_COMPUTED=off`.

## Data classes

The trigger names who reads the answer: `data_class: public` (default) or
`internal`. A workflow of a higher class than that cannot be released with
an `answer` step (`FLOW-ANSWER-CLASS-TOO-HIGH`); the step checks again at
run time. Personal data never goes back as an answer. The governance chain
records `webhook.answered` with status, size and digest of the answer, never
its content; the stored answer is deleted when its hour has passed.

## Metrics and alert

`flow-ingress` serves

* `flow_answer_waiting`: callers waiting now;
* `flow_answer_waits_total{outcome}`: `answered`, `ended`, `timeout`,
  `busy`, `none`.

Fallbacks are `ended + timeout + busy`. The alert
`FlowWebhookAnswersTimingOut` fires when more than half of the waits of
15 minutes ended in a timeout (runbooks.md).

## Checking a step

`flow workflow step-test <workflow> <step> --samples samples.json` shows for
an `answer` step the answer the caller would get (status, media type,
headers, size, body) or the bound it breaks. A dry run with a regression
file plans the step like any other; its scripted output is what the step
returns (`answered`, `status`, `size`, `digest`).
