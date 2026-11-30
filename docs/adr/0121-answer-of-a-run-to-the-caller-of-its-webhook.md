---
adr: 0121
title: Answer of a run to the caller of its webhook
status: Accepted
date: 2026-11-20
deciders:
  - WilhelmSebastian
tags:
  - triggers
  - provider-contract
  - security
supersedes: null
superseded_by: null
---

# ADR 0121: Answer of a run to the caller of its webhook

## Context

A caller of a `webhook/receive@1` trigger gets `202` once Flow accepted the
event. Some callers need more: a form that wants "received, your reference
is X", a small lookup built as a workflow, a chat command that wants a
reply. ADR 0119 section 4 did not build this and named the blockers: the
request is held by the provider `webhook`, outside the trust boundary of
flow-control; the provider contract has no path from a run back to a
provider; an answer needs a store with its own retention for data whose
reader is a caller of a webhook; held requests occupy the receiver.

Constraints that shape the decision:

- OP-36: the event is persisted before anything is answered. The answer is
  an additional, bounded wait; nothing runs inline in a receiver.
- SE-40: "a synchronous answer is limited to a fixed confirmation declared in
  the release; otherwise `202` without internals". GW-05: a synchronous
  answer within 10 s, at most 64 KiB, fixed.
- Only flow-engine touches `flow_exec`; flow-ingress has only the grants of
  `roles.ingress_grants`; flow-control opens no connection to the outside.
- Event data stays `untrusted`; data classes are not weakened.

Common practice in automation platforms (read in public documentation for
this decision only, nothing taken over) is a response mode on the trigger
(answer at once, answer from a dedicated step, answer with the result of
the last step), "the first answer step wins", an error status when the run
fails before answering, and documented or undocumented time limits.

## Decision

### 1. Declaration

A `webhook/receive@1` trigger may declare

```yaml
answer:
  mode: ack | step          # required
  timeout_s: 1..30          # default 10
  data_class: public | internal   # default public
  fallback: {status, media_type, body}   # default 202 {"status": "accepted"}
```

- `ack` sends the fallback, a fixed answer of the release, at once after the
  acceptance. This is exactly what SE-40 permits and needs no switch.
- `step` waits for the first `answer@1` step of the run the event started.
- The validator refuses `answer` on another trigger type
  (`FLOW-ANSWER-TRIGGER-TYPE`), an `answer` step without a trigger of mode
  `step` (`FLOW-ANSWER-NO-WAITING-TRIGGER`), a fallback above 16 KiB
  (`FLOW-ANSWER-TOO-LARGE`), and a workflow whose data class is above the
  least audience of its waiting triggers (`FLOW-ANSWER-CLASS-TOO-HIGH`). The
  audience is at most `internal`: personal data never goes back to a caller.

### 2. The step `answer@1`

`{status?, media_type?, headers?, body?}`. Status from `200 201 202 204 400
404 409 422` (a literal or one expression), media type `application/json`
(default) or `text/plain`, headers only `content-language`, `etag`,
`last-modified`, `retry-after`, body at most 16 KiB. No redirect (no open
redirect), no 5xx (the event was accepted; the caller must not retry it),
no HTML (no script in an answer). The same bounds live in
`papaia_flow_contract_core.answer` and in the schema constants; a test keeps
them equal. Every answer carries `cache-control: no-store` and
`x-content-type-options: nosniff`; nothing of the request is reflected.

flow-control executes the step itself, like `state.*`, `notify` and `emit`;
it never goes to a worker. Output: `{answered, status, size, digest}` or
`{answered: false, reason: no_caller | already_answered}`. The data class is
checked again at run time (`answer_class_too_high`, nothing recorded).

### 3. Path from the run to the caller

- **Binding.** The activation copies the trigger's declaration into the
  subscription config under the reserved key `answer`; a key `answer` an
  author put into `config` is dropped. The manifest of the provider
  `webhook` is unchanged, so its registration and digest stay valid.
- **Store.** Table `flow_providers.answers` (contract migration
  `0011_webhook_answers.sql`), keyed by `(source, event_id)` — the key of
  deduplication — so the first row wins and a repeated delivery of the same
  event gets the same answer. Rows are `answered` (status, media type,
  headers, body, digest) or `ended` (no answer will come). flow-control
  writes and purges; flow-ingress only reads (`GRANT SELECT`). A row is kept
  one hour (`KEEP_S`), then the hourly purge deletes it.
- **Who writes.** flow-control finds the caller of a run through
  `flow_providers.events.run_id`, which the consumer already sets; no access
  to `flow_exec` outside the engine is needed (run states come from
  `ExecutionLayer.run`).
- **Contract.** New Flow-side call `GET /provider/v1/answers?subscription&event&wait`
  (additive in `v1alpha`; `flow-side.v1alpha.yaml`, SDK
  `FlowClient.await_answer`). Only the provider of the subscription may ask,
  only for an event that subscription delivered. States: `answered` (with
  the answer), `ended`, `pending`, `busy`, `none`. Every state but
  `answered` means: send the fallback. The receiver checks the answer again
  under the shared bounds before it sends it.
- **Wait.** flow-ingress polls the row every 100 ms, at most
  `min(wait, timeout_s, ceiling)`. Polling was chosen over LISTEN/NOTIFY:
  the ingress pool has no dedicated listening connection, and a bounded poll
  of one primary-key row per waiting caller is cheap at the bounds below.
- **End of a run.** Every round flow-control marks events of waiting
  subscriptions from the last 35 s that have no row: consumed without a run
  (filter `when`) → `ended/no_run`; run finished → `ended/<state>`. The
  caller then gets the fallback at once instead of after the wait. A run
  that waits (approval, signal) is not finished: its caller gets the
  fallback after the wait.

### 4. Limits

- Ceiling of the wait `FLOW_ANSWER_TIMEOUT_MAX_S`: default 10 s (GW-05),
  at most 30 s; under `kritis` never above 10 s (the profile refuses a
  higher value).
- Waiting callers: per subscription `FLOW_ANSWER_WAITS_PER_TRIGGER` (20,
  `kritis` 10) and per flow-ingress `FLOW_ANSWER_WAITS_MAX` (100, `kritis`
  50); the receiver bounds its own held requests too (20 per hook, 100).
- **Backpressure answers with the fallback**, not with `503`: the event is
  accepted at that point, and a `503` would ask the sender to deliver again.
  Rate limit and backlog of the subscription keep answering `503` before the
  acceptance, as before.

### 5. Computed answers behind a switch

An answer computed from run data goes beyond SE-40. It is therefore built
but off: flow-control executes `answer` steps only with
`FLOW_ANSWER_COMPUTED=on`; otherwise the step fails with `answer_off`
(`FLOW-ANSWER-OFF`) and the caller gets the fallback. The profile `kritis`
refuses the switch. A release shows an `answer` step as the capability
`webhook:answer`. Changing SE-40 (and GW-05 for the 30 s) is a decision of
the owner of the requirements; until then the switch stays off by default.

*Amended 2026-11-20, see "Amendment" below: on by default under
`standard`.*

### 6. Trail and observability

- The audit of the subscription records `answered` (event, run, step,
  status, size, digest), `answer_ignored` and `answer_refused`; the
  governance chain records `webhook.answered` with status, size and digest.
  Never the content.
- Metrics of flow-ingress: `flow_answer_waiting`,
  `flow_answer_waits_total{outcome}` (`answered`, `ended`, `timeout`,
  `busy`, `none`). Alert `FlowWebhookAnswersTimingOut` when more than half
  of the waits of 15 minutes time out.
- The test of one step shows the answer the caller would get, or the bound
  it breaks. The catalogue lists `answer@1`.
- Template `s3-form-reference` with a regression file.

## Consequences

- **Positive**: a form gets its reference number; a fixed confirmation as
  SE-40 describes it is available without any switch; the acceptance
  guarantee is unchanged; no run data reaches another caller (the key is the
  delivered event of the asking provider's own subscription).
- **Negative**: a held request occupies the receiver for up to the ceiling;
  run data lives in a second place for an hour; the provider contract has
  one more call; a run that waits for a person gives its caller only the
  fallback.
- **Neutral**: an `answer` step in a run no webhook started succeeds with
  `answered: false`; a run woken by a signal has no caller.

## Alternatives considered

- **Answer with the output of the last step** — rejected: every output of
  the run could reach a weakly authenticated caller; the step makes the
  author choose what goes back.
- **500 when the run fails** — rejected: the event was accepted; a 5xx makes
  senders deliver again. The fallback is sent.
- **503 with `Retry-After` when too many wait** — rejected for the reason
  above; the fallback is sent.
- **The answer in the reply of `POST /events`** — rejected: a delivery is a
  batch and must answer at once after the commit (AR-53).
- **flow-control pushes the answer to the receiver** — rejected:
  flow-control opens no connection to a provider; providers call Flow.
- **A new column on subscriptions for the declaration** — not chosen: the
  config under a reserved key reaches the receiver through the existing
  listing and revision without a change of registry or SDK listing.
- **LISTEN/NOTIFY** — not chosen, see 3.
- **HTML, redirects, free headers, streaming** — rejected for the reasons in
  section 2 and because a stream would hold the request without bound.
- **A result endpoint for long runs** — not built; see Open.

## Checked against a stand-in

- The receiver is tested with a stand-in of Flow (`AnsweringFlow`), and the
  Flow side with the test playing the receiver's contract calls on the test
  database; the HTTP route over ASGI without mTLS. No live receiver, no
  started flow-ingress, flow-control or provider host process.
- The `answer` step is executed by a direct call of the executor, not
  through a claim of the worker protocol; the routing in `_executed_here` is
  not exercised by a test.
- The promtool unit test of the alert ran locally (`FLOW_PROMTOOL=1`).
- Not exercised by a test: the round part and the purge inside
  `ControlLoops.tick`, `AnswerWaits.from_env`, and the receiver's bound
  across hooks (`waits_total`).

## Amendment of 2026-11-20: computed answers on under `standard`

The owner of the requirements decided on 20.11.2026, after the
recommendation to enable computed answers under `standard` and keep them
refused under `kritis`: "mach alles wie du meinst ist der richtige weg".
SE-40 and GW-05 are amended accordingly (the requirement list is kept
outside this repository):

- SE-40: a computed answer is allowed as declared in the release, within
  the bounds of section 2 and of data class at most `internal`; under
  `kritis` only the fixed acknowledgement.
- GW-05: the wait is 10 s by default and at most 30 s; under `kritis` 10 s.

Section 5 changes as follows: `FLOW_ANSWER_COMPUTED` empty (the default of
the add-on and of the process) means on under `standard` and off under
`kritis`; `off` turns computed answers off under `standard`; `on` is still
refused under `kritis` (security profile, ADR 0110). An unknown value counts
as off. Sections 1 to 4 and 6 are unchanged: the validator, the data class
check at run time, the bounds and the capability `webhook:answer` in a
release stay as they are, so a release still shows every workflow that
answers with run data.

Rejected: keeping the default off and asking every installation to switch
on (the owner's decision is the default), and allowing computed answers
under `kritis` with a lower class (the profile keeps the fixed
acknowledgement only).

Test: `packages/flow-services/tests/test_webhook_answers.py::test_computed_answers_are_on_by_default_under_standard_and_never_under_kritis`.

## Amendment of 2026-11-20 (second review): sources of an answer and the pool of the waits

Where this section says otherwise, it wins over the sections above.

1. **Sources of an answer.** The validator checks the class the author
   gave the workflow against the least audience of its waiting triggers;
   that class is a claim of the author. The release analysis
   (`papaia_flow_release.capabilities`, `answer_sources`) now also checks
   every source of a workflow that has an `answer@1` step and a trigger of
   mode `step`: each action step takes data only from a source at or below
   that audience (at most `internal`, as before). A step with a connection
   takes the class of the connection (an approved connection object, ADR
   0052, or the new optional `data_class` of a connection in the
   environment file); an action of a link the `data_class_max` of its
   approved declaration; an action with neither is refused, so is a
   connection without a class. Code `FLOW-REL-ANSWER-SOURCE-CLASS` (de/en),
   at the step's `connection` or `type`. Steps that only shape what the run
   has (`notify`, control steps, `llm`) are no source. A workflow without an
   answer is unchanged. Rejected: trusting the workflow's class (the
   finding), and checking only links (a connection of the installation is
   the commoner source). Consequence: an answering workflow needs its
   connections classified; the template `s3-form-reference` says so.
2. **Waits on a client of their own.** The receiver held its long polls for
   answers on the httpx client it also delivers events and renews leases
   with (default pool 100, waits up to 100): a full set of waits took every
   connection. `FlowClient` takes an optional `answers` client; the webhook
   provider host gives it one with `WAITS_LIMITS` (`WAITS_TOTAL + 4`
   connections), so every wait the receiver allows has a connection and the
   default pool of deliveries and leases stays theirs. Same session token,
   no second session. Test against a stand-in of flow-ingress on the
   loopback: `packages/flow-services/tests/test_webhook_answer_pool.py`.

The triggers of a link that start such a workflow carry the caller's own
data only. Subflows and `state.get` were left open here and are closed by
the next amendment.

## Amendment of 2026-11-20 (third step): subflows and state as sources

Where this section says otherwise, it wins over the sections above.

1. **Subflows.** A `subflow@1` step of an answering workflow counts with
   the sources of the released child, transitively: the child's class must
   be at or below the audience, and its actions, connections, state reads
   and own subflows are checked by the same rule. The walk follows at most
   `SUBFLOW_SOURCE_DEPTH` (5) levels; a cycle or a deeper chain is refused,
   so is a child whose definition the release does not know, cannot read,
   or whose steps do not resolve in the environment (no source nobody
   checked). The refusal names the parent's step (`/spec/steps/<n>`) and
   says which step of which child.
2. **Where the children come from.** The release analysis reads child
   definitions from `Environment.definitions` (digest to text, not in the
   lock file). flow-api fills it before every plan of a definition with an
   `answer@1` step (`papaia_flow_services.answer_sources`): the subflows
   pinned by digest or resolved by workflow and channel, then their
   children, from `flow_api.deployments` by definition digest. Other
   definitions are planned as before, without a read.
3. **State.** Decided: `state.get` with scope `workflow` has the workflow's
   own class (only runs of that workflow write its namespace, and the
   validator holds that class at or below the audience); scope `folder` is
   shared by every workflow of the folder and has no class of its own, so
   it is refused. Rejected: a class per namespace (no such declaration
   exists, and adding one is a change of the state model beyond this
   finding), and the folder's highest workflow class (it changes with every
   release in the folder, after this one was approved). Residual risk: an
   earlier release of the same workflow with a higher class may have
   written its namespace; the class of the namespace is the class of the
   workflow today.

Tests: `packages/flow-release/tests/test_capabilities.py`
(`test_a_subflow_of_an_answer_is_held_to_its_sources_transitively`,
`test_state_of_an_answer_has_the_class_of_its_namespace`),
`packages/flow-services/tests/test_answer_sources.py` (DB, children read
from the deployments through flow-api's plan).

`artifact.get` and `batch` were left open here and are closed by the next
amendment.

## Amendment of 2026-11-20 (fourth step): batches and artifact reads

1. **Batches.** The steps of a `batch@1` step are steps of the same
   definition: the walk of the analysis (`iter_steps`) visits them, in the
   workflow and in every child, so their actions, connections, state reads
   and the subflows they start are sources by the same rule and the same
   depth bound. No code change was needed; tests now prove it, including a
   subflow started inside a batch and a batch inside a child.
2. **`artifact.get` counts as a source of unknown class and is refused.**
   It names a content address (`ref`), not a run. Read in the code: the
   executor of the interpreter (`MemoryArtifacts`) keeps one store per
   executor and returns any blob whose address is known, whatever run put
   it; flow-control does not execute the step itself and the worker has no
   handler for it (`unknown_provider`). Nothing binds what it reads to the
   run's own class, so the claim "only artifacts of the same run" does not
   hold and is not recorded. Artifacts of the run handed to a provider
   step are bound to the run (`input_artifacts`, `artifact_not_of_run`,
   ADR 0096) and are covered by the rule for that provider action.
   Rejected: treating `artifact.get` as bounded by the run (not true of the
   code), and allowing it after an `artifact.put` of the same run (the
   address can be computed by anyone who knows the content).

Tests: `packages/flow-release/tests/test_capabilities.py`
(`test_the_steps_of_a_batch_in_an_answer_are_sources_like_any_other`,
`test_an_artifact_read_in_an_answer_is_a_source_of_unknown_class`, replaced
in the fifth step).

Open: an executor of `artifact.get` bound to the run would let an answer
read the run's own artifacts again. Closed by the next amendment.

## Amendment of 2026-11-20 (fifth step): artifact reads bound to the run

Where this section says otherwise, it wins over point 2 of the fourth step.

flow-control now executes `artifact.get` itself and reads an artifact only
for the run it belongs to: put or uploaded for an execution of the run or of
a run of its chain (ADR 0116), or named by the run's own event; everything
else, also with the exact address and checksum, is refused with
`artifact_not_of_run` (ADR 0125). The address is no longer a content
address. What a read gives therefore has the class of the run, so the
release analysis counts an `artifact.get` of an answering workflow with the
workflow's own class (at or below the audience, which the validator holds)
instead of refusing it; in a child it counts with the child's class. No
artifact passes between a parent and a subflow or a batch chunk.

Rejected: keeping the refusal (the reason for it no longer holds in the
code), and counting artifacts of the trigger's subscription that the run's
own event does not name (another caller's upload).

Tests: `packages/flow-release/tests/test_capabilities.py::test_an_artifact_read_in_an_answer_has_the_class_of_its_own_run`,
`packages/flow-services/tests/test_run_artifacts.py` (DB: a foreign run's
artifact is refused with its address and checksum).

## Open

- ~~A decision on SE-40 and GW-05 for computed answers and a 30 s wait.~~
  Decided 2026-11-20 (Amendment above).
- A run woken by a signal has no caller; an answer step inside a batch or a
  subflow run has none either.
- The receiver has no metrics of its own for held requests.
- A result endpoint (`Location` of a status resource) for runs longer than
  the wait.

## References

- ADR 0119 section 4, ADR 0090, ADR 0110, ADR 0117.
- `docs/operations/webhook-answers.md`, `docs/operations/runbooks.md`.
- Tests: `packages/flow-definition/tests/test_answer.py`,
  `packages/flow-contract-core/tests/test_answer.py`,
  `packages/flow-contract/tests/test_answers.py`,
  `packages/flow-providers/tests/test_webhook_answer.py`,
  `packages/flow-services/tests/test_webhook_answers.py`,
  `packages/flow-release/tests/test_capabilities.py::test_an_answer_to_a_webhook_caller_is_a_capability_of_the_workflow`,
  `packages/flow-interpreter/tests/test_templates.py`,
  `deploy/tests/prometheus/flow-slo.test.yml`.
