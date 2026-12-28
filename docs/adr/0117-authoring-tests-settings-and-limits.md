---
adr: 0117
title: Preview, dry run and step test over the API, settings per installation, rate limits and quotas
status: Accepted
date: 2026-11-20
deciders:
  - WilhelmSebastian
tags:
  - api
  - definition
  - expressions
  - operations
supersedes: null
superseded_by: null
---

# ADR 0117: Preview, dry run and step test over the API, settings per installation, rate limits and quotas

> Amended by ADR 0205 on 2026-12-16: the proposer of settings of a workflow
> approves them while `approvals.four_eyes` is off (flagged
> `selbstfreigabe`); a second person approves them while the setting is on.

## Context

An author could check a definition only from the command line: the replay of
regression files (`flow workflow test --regression`, ADR 0093) had no API, an
expression could not be tried without a run, and a single step could not be
tried at all. A value that differs between installations, such as the role
that approves or a threshold, had to be written into the definition, so
changing it meant a new release. And nothing bounded how often one identity
calls the API or how many runs a workflow starts; only trigger subscriptions
had a rate (`rate_per_s`).

## Decision

### Expression preview (FA-29)

`POST /api/v1/expressions/evaluate` takes `expression` or `template` and a
`context` and answers `{ok, value, type}` or `{ok: false, error: {code,
message, line, column}}`. It uses the evaluator of the planner: same subset,
same limits (50 ms, sizes), `$${` stays literal. The context is the object
the caller sends, limited to the known roots, at most 256 KiB; the source at
most 16 KiB. The endpoint reads no run and no deployment, so it cannot show
data of a real run. It needs `edit_draft`. The same function serves the build
tool `evaluate_expression` and `flow expression eval`.

### Dry run with trace

`POST /workflows/test` (definition in the body) and
`POST /workflows/{name}/test` (active deployment) replay regression cases
(`flow.regression/1`, at most 50) and return per case the verdict of the
command line plus a trace: the rendered input of every planned step, the
decisions of control flow and the values computed. The replay runs in an
interpreter of its own that shares only the evaluator, so a tested
definition never becomes a loaded workflow of the API, and no provider is
called: results come from the case.

### Samples and the test of one step

Samples are a regression case without `expect`; there is no second format
and they are not stored in the definition.
`POST /workflows/{name}/steps/{step}/test` computes one step from samples:
`set`, `transform`, `validate` and `switch` return their value or decision; a
step with an effect or a wait returns the rendered call (provider,
capability, connection, idempotency key, configuration) and the sample
result, and calls nothing. Container steps (`for`, `repeat`, `parallel`,
`try`, `block`, `batch`, `subflow`) and `end` are refused: their meaning is
the replay of their body, which the dry run covers.

`POST /runs/{id}/samples` returns a finished run as a regression document.
It needs the regular right to read the payload of that run (no break-glass,
no support view), and refuses erased and restricted runs. When the data
class of the workflow is above `internal`, every leaf value is replaced by a
placeholder of its type (`"<string>"`, `0`, `0.0`, `false`) and the starter
is dropped. Nothing is stored; the caller keeps the document.

### Settings

`spec.settings` declares named settings: type (`string`, `number`,
`integer`, `boolean`, `person`, `role`, `connection`), title in de and en,
default, optional `enum`. Steps read them as root `settings`. The validator
refuses an undeclared name (`FLOW-EXPR-SETTING-UNDECLARED`), a use outside
steps such as trigger filters and the concurrency key
(`FLOW-EXPR-SETTINGS-OUTSIDE`) and a default outside its type
(`FLOW-SETTING-INVALID`). The declaration is in the schema, in the plan
output and in the templates endpoints.

Values belong to the installation, not to the definition:
`PUT /workflows/{name}/settings` proposes a new version of the values,
validated against the declaration of the active deployment
(`FLOW-SETTINGS-REFUSED` with the problems). **A second person decides it**
(`POST /workflows/{name}/settings/versions/{version}/decision`, right
`approve_release`, never the proposer: `FLOW-SETTINGS-SAME-PERSON`). This is
stricter than a plain `PUT`: a value such as the approving role steers a
released workflow, so it gets the same second person as a lookup table
(ADR 0076). Proposal and decision are entries of the governance chain. The
definition, its digest and the export bundle do not change.

A run pins the values in force at its first plan decision
(`flow_api.run_settings`; version 0 means the defaults) and keeps them until
it ends, also across waits. Chunks of a batch take the values of their
parent; a subflow run pins its own. A run continued at its failed step
(ADR 0116) takes the pin of its first attempt: the planner hands the hook
the `origin_run` of the chain and the store copies that row, so the kept
steps and the step that runs again under its old idempotency key see one
set of values. A retry from the start is a new run and pins the values in
force. The pin is written outside the transaction of the engine; when the
engine rolls a continued run back (a refused retry), it tells the planner to
forget the run and the pin is deleted. A stored value that no longer fits a
changed declaration falls back to the default. A setting of type
`connection` is checked against the connections in force, but the
`connection:` field of a step stays static: which connection a step uses
remains visible in the definition and in the release. The pin of a run is
deleted with the metadata of the run (GW-32), like its other side rows.

### Rate limits

Every operation of the API and every call of the tool endpoint passes one
gate. It charges a token bucket per person, or per service identity, in
`flow_api.rate_buckets` with one statement on PostgreSQL. The installation
sets `FLOW_API_RATE_PER_S` and `FLOW_API_RATE_BURST` (default 20) and per
realm role `FLOW_API_RATE_ROLES` (`role=per_s:burst`, comma separated); the
most generous limit among the roles of the caller applies. Without
`FLOW_API_RATE_PER_S` nothing is limited, so existing installations behave
as before. A refused call is `FLOW-API-RATE-LIMITED` (429) with
`Retry-After`, counted in `flow_api_rate_limited_total{operation}`. Never
limited: decisions on approvals and releases, kill switches and the
break-glass operations.

A bucket row names a person (`person:<id>`) and says when that person last
called the API. It is therefore part of the subject export (`rate_limit`,
Art. 15) and dropped by an erasure request that names the person
(`rate_limit_rows` in the answer, Art. 17); the next call of the person
starts a full bucket. The hourly purge of flow-control drops every bucket
nobody charged for a day, where run retention is configured. A rate whose
burst does not refill within a day is refused at the start, so a dropped
bucket never gives more calls than the limit allows.

### Quotas

`POST /quotas` sets for `workflow:<name>` or `folder:/<path>` (with
subfolders) the started runs per hour and per day and the unfinished runs per
starter; a body without limits removes the quota. It needs
`manage_bindings` on the folder and is an entry of the governance chain.
`GET /quotas` lists them. flow-control enforces them at the `start` command;
runs are counted through a function of the execution layer
(`papaia_flow_engine.quota`), chunk runs of a batch not counted. A refused
start is `FLOW-QUOTA-RUNS-EXCEEDED` or `FLOW-QUOTA-CONCURRENT-EXCEEDED` (429)
with `Retry-After`, counted in `flow_quota_refused_total{code}`.

Migrations: `0020_workflow_settings.sql` and `0021_limits.sql` of the
services runner; no migration of the execution layer.

## Rejected

- **Samples inside the definition**: they would change the digest and carry
  data into every release.
- **Preview against a real run by id**: it would be a second way to read
  payload; the author captures samples with the payload right instead.
- **Settings in trigger filters and concurrency keys**: these are evaluated
  before a run exists, so there is nothing to pin the value to.
- **A single `PUT` that takes effect at once**: one person could redirect an
  approval of a released workflow.
- **A rate limit in the memory of the process**: wrong with more than one
  process of flow-api; a separate store was excluded by the task.
- **A rate limit that is on by default**: it would refuse callers of existing
  installations that poll.

## Consequences

- Positive: an editor can preview, replay and test a step with the API
  alone; a value per installation needs no release and keeps a second
  person; one identity cannot take all capacity of the API.
- Negative: every limited call costs one write on PostgreSQL. A call of the
  tool endpoint is charged for the listing of tools and for the tool, so it
  costs more than one token.
- Neutral: runs started by triggers count in the windows of a quota but are
  never refused by it; they keep the rate of their subscription. Starts under
  a quota are serialised inside flow-control, which is the one process that
  starts them.
- Checked against the test database and the in-process test rig (signed
  test tokens, local command channel); not on a live installation. The
  counter `flow_api_rate_limited_total` is wired in the process entry of
  flow-api, which no test starts; its callback is tested.

## Open

- Synchronous answer of a webhook (`respond`): not built. Today the ingress
  answers 202 before any step runs and returns no internals; an answer from
  run data needs a decision on timeouts and on what untrusted callers may
  see.
- Step `emit@1`: not built.
- The compose files of the add-on do not pass `FLOW_API_RATE_*` yet.
- The command line has `flow expression eval` only; dry run over the API,
  step test, settings and quotas have no command.
- Quotas are set by one person; no second person.

## Amendments after the security review

1. **Quotas hold for every start by a person.** Besides the `start`
   command, flow-control enforces the quotas at the retry from the failed
   step and at both retries of the bulk operation (ADR 0116, amendment 1).
2. **Tests of authors are bounded and run beside the event loop.** The
   expression preview, the dry run and the step test evaluate what the
   caller wrote. They run in a pool of two threads of their own, never on
   the event loop of flow-api, with an evaluator that counts: at most 2,000
   evaluations and ten seconds per call, else `422 FLOW-AUTHORING-LIMIT`
   (new code, both languages). A template of the preview has at most 32
   expressions. When the deadline passes the call is answered at once and
   the thread ends at its next evaluation; a single evaluation keeps its
   own limit of 50 ms.
3. **`env.*` in tests.** A definition that is not stored
   (`POST /workflows/test`) is tested with an empty `env`: the operation
   checks the capability of an author only, and that is no right to read
   the values of the installation; an expression that reads `env.x` fails
   as an expression of the case. A stored workflow (`POST
   /workflows/{name}/test`, `.../steps/{step}/test`) is tested with the
   values pinned in the lock file of its deployment, for callers who see
   the workflow in every folder of its history. Rejected: the declared
   names with placeholder values; a dry run would then show branches no
   run takes.
4. **`env.*` in a plan.** `POST /workflows/plan` (and the build tool on
   it) returned the lock file with the values of every `env.*` the
   definition reads, to every caller with the capability of an author.
   The values go only to a caller who holds `edit_draft` in the folder the
   definition names and in the folder of the active version: that caller
   could store the definition as a draft, whose lock is on record. Every
   other caller gets the entries of `governed` and `values` with `used_by`
   and without `value`; the new field `values_withheld` says which of the
   two was returned. Digests are those of the full lock. Additive: no
   field changed its type; a reader of `value` meets a missing member only
   where it had no right to the value. The assistant module does not call
   the plan. Not changed: a person with `edit_draft` in any folder can
   still read a value by naming that folder; which variables a definition
   may read at all is the rule of governed variables.

## Note (20.11.2026)

The bound of person searches of the settings area (ADR 0124, point 13) is
one more bucket of `flow_api.rate_buckets` (`person-search:<person>`),
charged with the same statement; the subject export and the erasure of a
person cover it.
