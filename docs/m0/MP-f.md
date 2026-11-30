# MP-f: Provider contract (spike f)

Status: measured 2026-11-16. Code: [`spikes/f-contract/`](../../spikes/f-contract/README.md).
Raw data: [`raw/f/`](raw/f/) (`run-1` to `run-3`, `run-<n>.log`, `summary.json`).

## Hypothesis and question (part 5.3 f, frozen)

Contract v1 (1.7) carries a stream bridge, a pull trigger and an action with
stateless providers through hard abort, restart and the takeover of a
subscription by a second instance. Do confirmation, position marker and
backpressure hold in both delivery modes, does the event `id` rule deduplicate
for MQTT, and does a conformance test find built-in violations?

## Setup

| Item | Value |
|---|---|
| Host | reference host of [README](README.md); not the G0-4 reference VM. No load measurement depends on it except the confirmation latency |
| Runtime | Python 3.13.5; asyncpg 0.32.0, httpx 0.28.1, Starlette 1.10.0, uvicorn 0.54.0, paho-mqtt 2.2.0 |
| Containers | compose project `flow-spike-f`: `postgres:18.3` (127.0.0.1:56501), `eclipse-mosquitto:2.1.2@sha256:75d6662d…` (127.0.0.1:56502; digest taken from tag `2`, image `VERSION=2.1.2`), persistence on, autosave every second |
| Flow side (host processes, SIGKILL-able) | `ingress` (sessions, long-poll subscriptions, events, artifacts), `control` (lease assignment, disturbed flag, poll planning, action jobs, back channel, run consumer), `edge` (back channel, no DB), `worker` (fetch pool and actions, no DB) |
| Providers | `mqtt` (stream bridge), `sql` (actions `query`/`execute`, trigger `new_rows` by pull), `edge_device` (outgoing connections only), `bad_provider` (10 switchable violations) |
| Contract | `openapi/flow-side.v1alpha.yaml`, `openapi/provider-side.v1alpha.yaml`, OpenAPI 3.1, written before the code and validated (`validate_openapi.py`) |
| Parameters | heartbeat 15 s, disturbed after 3 misses, lease 20 s, batch ≤ 100, rate 2/s with bucket 200, backlog 10,000 (50 in the backpressure scenario), page 500, position ≤ 4 KiB, poll interval 60 s default and 5 s in the tests (the allowed minimum, GW-57) |

Reproduce: see the [README](../../spikes/f-contract/README.md); per run
`uv run --locked python -m flowspike.harness --run <n>`, then
`uv run --locked python -m flowspike.summarize`. One run: about 7 minutes.

### Design as implemented (findings for 1.7)

1. **Heartbeat = long poll.** 1.7 has no heartbeat endpoint. Every
   `GET /provider/v1/subscriptions` (wait ≤ 15 s; the provider uses 12 s) records
   the heartbeat and renews the leases when the call **arrives**. A first
   version renewed also when the call answered; a call still waiting when its
   provider died then counted as a sign of life and delayed `disturbed` by 12 s
   (found in the trial run, fixed before the three runs).
2. **Lease assignment** runs in flow-control (OP-06, loop every 0.5 s): expired
   lease → live instance of the same provider, epoch + 1, logged. flow-ingress
   only renews leases and records heartbeats. That is a write on registry
   tables, which OP-07 (ingress may only insert events and write markers) does
   not cover.
3. **Pull** is fenced like a stream: each planned poll job raises the
   subscription's epoch; the worker delivers with the job's epoch, so a
   worker that comes back after its job expired gets `stale_lease`.
4. **Events and runs in one transaction**: one run per accepted event and the
   position marker are committed with the events; the answer follows the
   commit (AR-53). A page of 500 is delivered in five batches of 100 (GW-52);
   the marker goes only with the last batch.
5. **MQTT replay by the broker**: persistent session per subscription
   (`client_id` = subscription, clean session off, QoS 1, manual ack). The ack
   goes to the broker after Flow's answer and only on the connection the
   message arrived on (packet ids are per connection; after a reconnect the
   buffered items of the old connection are dropped and the broker redelivers).
6. **SQL idempotency** record in the target database, in the same transaction
   as the effect; deadline as `statement_timeout`; cancel via
   `pg_cancel_backend`.
7. **Artifacts**: HMAC token issued by flow-control (claims: ref, execution,
   expiry), checked by flow-ingress.

### Shortcuts (spike only)

No mTLS and no signed delivery (instance named in a header); deduplication
permanent instead of the 24 h window; fault injection by table, environment
variables and the input field `_spike_fault`; Flow-side tables are a minimal
stand-in.

**Deviation:** the event table and worker protocol of spike (a) were not
reused; (a) ran in parallel. Results on persistence therefore hold for this
stand-in, not for the (a) queue.

## Results

All values from runs 1, 2, 3 (`raw/f/summary.json`; per scenario
`raw/f/run-<n>/<scenario>.json`).

| Measure | Threshold | Measured (run 1 / 2 / 3) | Met | Raw data |
|---|---|---|---|---|
| Stored events after abort and retry (ingress SIGKILL before and after commit, 20 trials) | exactly one | 20/20 / 20/20 / 20/20 trials with 1 event and 1 run | yes | `A_ingress_kill.json` → `trials` |
| Confirmation of a delivery (1,000 sequential) | ≤ 5 s | p95 0.018 / 0.024 / 0.024 s; max 0.035 / 0.051 / 0.052 s | yes | `A_ingress_kill.json` → `ack_latency_s` |
| Restart from marker after SIGKILL, stream (provider killed, then broker killed, 400 messages) | no loss, no second run | 400/400 with exactly one run, 0 duplicates, in all three | yes | `B_stream_restart.json` |
| Restart from marker after SIGKILL, pull | no loss, no second run | 2,700/2,700 rows with exactly one run, in all three | yes | `D_poll.json` |
| Pull: marker and events after worker abort mid-fetch | one transaction, nothing duplicated or lost; interval 60 s, page ≤ 500 | kill after page: 0 runs, marker unchanged; kill after 1st of 5 batches: 100 runs, marker unchanged; repeat absorbed by dedup; page 500, marker 20 bytes; interval 60 s default (tests 5 s) | yes | `D_poll.json` |
| Takeover by the second instance (SIGKILL on holder, 2 msg/s) | ≤ 30 s, from marker, each message one run | new lease 8.2 / 8.2 / 8.2 s after kill, first event 8.3 / 8.4 / 8.3 s; 120/120 one run; old epoch → `rejected: stale_lease`. Upper bound by construction: lease 20 s + 0.5 s loop | yes | `E_takeover.json` |
| MQTT event `id` after redelivery by the broker | same `id`, recognised as duplicate | `payload_field` and `content_hash`: 1 run; `assigned`: 2 runs (as AR-64 states); `assigned` retry from the buffer after ingress kill: 1 run | yes | `C_event_ids.json` |
| Backpressure | 429 with `Retry-After`, no loss; buffer 1,000 events or 10 min | 10 × 429, `Retry-After: 2`, 300/300 one run; buffer full at 1,000 and at > 600 s (unit check) | yes | `F_backpressure.json` |
| Rate per subscription | 2/s sustained, 200 in 10 s | 200 burst accepted, next 10 → 429 (`Retry-After: 5`); 2/s for 30 s all accepted | yes | `G_rate.json` |
| Heartbeat | 15 s, disturbed after 3 misses | interval 12.1 / 12.1 / 12.2 s; disturbed 45.5 / 45.4 / 45.1 s after the last heartbeat | yes | `H_heartbeat.json` |
| Action: same key; unclear effect | same answer; `needs_review` | same answer, 1 row; `at_most_once` with provider killed after commit → `needs_review`; `idempotent` same fault → retried, stored answer, 1 row | yes | `I_actions.json` |
| Conformance test against faulty provider | 10 of 10 found | 10/10 in all three; good provider passes all 10 checks | yes | `J_conformance.json` |
| Back channel (walk-through) | job picked up, result delivered; abort after pickup of `at_most_once` → `needs_review` | round trip `succeeded`; abort → `needs_review` in all three | yes | `I_actions.json` → `backchannel_*` |
| Artifact transfer (walk-through) | upload, reference in event, fetch with token; foreign token rejected | 1.28 MB upload 201, ref in event, fetch 200 byte-identical; foreign 403, expired 401, forged 401, none 401 | yes | `L_artifacts.json` |
| Outside-build probe (Fremdbau-Probe) | `core` and `pull` in ≤ 2 PT | not performed (no second person) | open | — |

The conformance tool covers the levels `core` (8 checks) and `pull` (2 checks).
The level `stream` is not a check of the tool; its content (session, lease,
stale epoch, ack after answer, takeover) is shown by the harness scenarios B, C
and E only.

## Verdict

**Go with conditions**, for the contract draft, not for freezing it.

- Exactly one event, restart from the marker and takeover held with stateless
  providers in all three runs. The contract needed no delivery mode beyond
  push/pull/stream and no **provider-facing** endpoint beyond 1.7.
- It needed two things 1.7 does not state: the heartbeat as a property of the
  long poll (no endpoint), and the writes of flow-ingress on registry tables
  (heartbeat, lease renewal), which OP-07 does not allow. Both are proposed as
  text changes below.
- Not shown: Fremdbau-Probe, mTLS and signed delivery, the 24 h dedup window,
  conformance level `stream` as a tool, the real (a) queue.

## Proposed changes for part 1 (1.7)

1. AR-56/GW-58: "Heartbeat = every call of `GET /provider/v1/subscriptions`,
   counted when the call arrives." Long-poll wait ≤ heartbeat interval.
2. AR-63: lease duration explicit (spike: 20 s, > heartbeat, < GW-29); the
   takeover bound is lease + assignment loop.
3. OP-07: allow flow-ingress to update heartbeat and lease expiry, or move both
   to a registry service; assignment itself stays in flow-control.
4. AR-54: a pull page larger than one batch (GW-57 500 vs GW-52 100) carries
   the marker only with its last batch; state this.
5. AR-64: the MQTT bridge must ack only on the connection the message arrived
   on; "retry from the buffer after hard abort" can only mean an abort on the
   Flow side, because the buffer of a stateless provider is lost with it
   (FA-36).
6. GW-55/AR-55: name a `Retry-After` for rate limiting (spike: time until the
   bucket holds the batch, capped at 60 s).
7. Pull fencing: a poll job carries a lease epoch like a stream instance.
