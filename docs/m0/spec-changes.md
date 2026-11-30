# Changes to the specification from M0

Change list required by the M0 exit criterion (part 5, item 4). Each entry
names the finding, its evidence and the proposed change. The specification
itself is maintained outside this repository (ADR 0023).

| # | Area | Finding (evidence) | Proposed change |
|---|---|---|---|
| 1 | AR-43, P-05 | Exchanged tokens are issued for the full 300 s even when the subject token expires earlier (MP-b) | State that P-05 is enforced by `flow-control`; Keycloak alone does not guarantee it |
| 2 | P-32, SE-39 d | `needs_reauth` 14.8 % with a synthetic remaining-lifetime distribution (MP-b) | Fallback SE-39 d applies until a LibreChat measurement exists (ADR 0011) |
| 3 | OP-07, 1.7 | Provider heartbeat and lease need writes by `flow-ingress`; contract lacks heartbeat rule and lease duration (MP-f) | Extend OP-07; add heartbeat as long poll on `GET subscriptions` and an explicit lease duration to the contract draft |
| 4 | OP-10 | A 15-minute open transaction lets the queue table grow linearly (MP-a) | Require `idle_in_transaction_session_timeout` and an alert on the oldest `xmin` age |
| 5 | GW-24 | Wake-up of 100,000 waiting runs: p95 4.46 s, max 8.97 s (MP-a) | Define the 5 s limit as p95 |
| 6 | B-05, AR-26 | `needs_review` stays within bounds only if the attempt mark is written immediately before the call and a refused connection counts as `not_sent` (MP-a) | Add both rules to B-05; add `not_sent` to the state model |
| 7 | OP-86 | `internal: true` alone lets providers reach the Docker host gateway; isolated gateway mode is required (MP-g) | Require `gateway_mode_ipv4/ipv6: isolated` on internal networks and a doctor check for it |
| 8 | OP-18, B-08 | A cold copy after a clean shutdown keeps all tokens of the `UNLOGGED` table (MP-h) | Bind token rows to the server start time and clear them in the recovery hold; a clean database restart ends running `caller` sections with `needs_reauth` |
| 9 | OP-93, B-06 | Longest pause without `needs_review` with running actions: 30 s (MP-h) | Freeze target ≤ 30 s, to be checked against the measured backup duration |
| 10 | AR-08 | `cel-expr-python` 0.1.4 passes; license texts of statically linked libraries are missing from the wheel (MP-c) | Track the missing notices for the SBOM before 1.0 |
| 11 | FA-13, AR-10 | Round trip holds only with text patching, not with re-serialisation (MP-d) | State that the editor writes by targeted patches |
| 12 | FA-44, CLI | The optional import helper and its CLI command name another product | Remove from 1.0 (ADR 0024) |
| 13 | OS-15, OS-17, C4-16 | Recording the share of tool-generated code in the repository conflicts with company policy | Keep provenance evidence outside the public repository |
| 14 | AR-12, SE-58 | `llm:<model>[:data]` is not defined; `connection:<name>:read` next to `:write` on the same connection is not listed in X1 | Define `:data` as "the call receives run data"; list `read` only for connections not also used to write or send (ADR 0025) |
| 15 | 1.3 | The automaton has no edge to cancel a queued or waiting run and none for a timeout while waiting | Add `queued → cancelled`, `waiting → cancelled`, `waiting → timed_out` (ADR 0026) |
| 16 | P-10, B-05 | With the kill switch on, a worker holding a claim could still write the attempt mark and start a call (WP4, model of ADR 0026) | State in P-10 that no attempt mark is accepted while a run is paused; the claim is marked after the switch is released (ADR 0027) |
| 17 | 1.3, P-10, T-11 | A step that could not be aborted under the kill switch had no way into review; part 1.3 lacks the edge (WP6) | Add `paused → needs_review`; a report of an `at_most_once` step during a pause puts the run into review (ADR 0028) |
| 18 | FA-32, GW-17 | Behaviour of `repeat` when `max` is reached and `until` is still false is not stated (WP5) | State that the step fails with `repeat_limit`, so `try` can catch it (ADR 0030) |
| 19 | 2 (definition), `try` | A `catch` block has no way to read the error of the try block; only earlier step outputs are readable (WP5) | State that a failed step exposes `steps.<id>.error` (class, detail) to `catch` and later steps (ADR 0030) |
| 20 | GW-68, AR-48 | The review rate per provider needs the provider of the reviewed step; the journal records only states (WP6) | Record the provider with the transition to `needs_review` (WP7); until then the rate is per workflow (ADR 0029) |
| 21 | AR-62, part 2 | Part 2 names no expiry for uploaded artifacts that no event or answer refers to (WP7) | Add a GW row: unreferenced uploads expire after 1 h (ADR 0031) |
| 22 | AR-19 | Catch-up rules have no names, "late" is not defined, and a marker of "the last delivered due time" makes a restart decide skipped due times again (WP7) | Name the rules `skip`, `latest`, `all` with a limit; a due time more than 60 s late is missed; the marker is the last due time handled, fired or skipped (ADR 0032) |
| 23 | 1.7, AR-52 | The provider learns neither from the subscription listing nor from a poll request which `source` its events must carry (WP7) | Add `source` to the subscription in `GET /provider/v1/subscriptions` and to the poll request (ADR 0031) |
| 24 | AR-33 | AR-33 asks for the contract documents under Apache-2.0; the repository is MIT (ENTSCHEIDUNGEN, ADR 0001) | Decide the licence of the contract documents; until then MIT |
| 25 | GW-53 | "50/s per provider" can be read as an aggregate limit or as the upper bound of a subscription's rate (WP7) | State which; implemented as the upper bound (ADR 0031) |
| 26 | AR-61, flow-side document | Back-channel jobs are listed as bare `ActionCall`, which carries neither job id nor action name (WP8) | List `ActionJob {id, action, call}` (ADR 0035) |
| 27 | OP-13, GW-57, Teil 2 (services) | Part 2 lets `flow-control` poll `pull` providers, so a service with database access sits in provider networks (WP8) | Pull polling runs in `flow-poller` without database access over the worker protocol; `flow-control` is never in a provider network (ADR 0038) |
| 28 | Teil 2 (services), FA-19 | Part 2 names `flow-api` as its own service, but writes on runs need the leader epoch and the interpreter of `flow-control` (WP9) | In M1 the leader serves the API on a second listener; `flow-api` as its own process with RBAC in M2 (ADR 0039) |
| 29 | R3 (1.11, part 2) | R3 names the trigger `schedule/due@1` and the option `working_days_only`; the shipped provider is `schedule/cron@1` with `business_days_only` (WP7, ADR 0032) | Use `schedule/cron@1` and `business_days_only` in R3 and the type list (ADR 0041) |
| 30 | A5 (1.11), FA-36 | A5 names `files/created@1`, `files/move@1` and `trigger.data.name` and `.artifact`; the provider has `files/new_file@1` with `path`, `size`, `mtime_ns` | Add `files/move_file@1`; A5 uses the shipped names and `trigger.data.path` (ADR 0041) |
| 31 | AR-52, manifest | The manifest declares only the data schema of an event; optional envelope attributes (`time`, `subject`) cannot be checked before run time (WP10 live test) | Add `events[].envelope` to the manifest; validate and plan check trigger reads against it (ADR 0041) |
| 32 | AR-05, AR-42 | The lock pins capabilities but not the environment values read by `env.*`; a value changed during a run changes its replay | Pin the values read by a definition in the lock, with the replay checkpoint (M2) |
| 33 | SE-93, OP-85, AR-57 | SE-93 has the provider redeem its secret reference "over its own mTLS channel at `flow-control`"; providers have no network path to `flow-control` (ADR 0038, `flow-doctor`), only to flow-ingress (M2 WP8) | The provider redeems at flow-ingress over its mTLS channel; flow-ingress relays with `service/ingress` and flow-control checks the provider certificate itself; the answer is sealed to the provider, so flow-ingress never holds a value (ADR 0053) |
| 34 | SE-93, AR-57, SE-06 | SE-93 gives token and assertion to a provider "registered as OIDC resource" but does not say who registers it; a provider that declares itself one would ask for person tokens. The header name of SE-06 is only given as "format of the Studio header" | The installation lists the OIDC resources (`FLOW_OIDC_RESOURCES`); Flow uses the Studio header name and `typ` unchanged so existing verifiers accept Flow with its own issuer (ADR 0056) |
| 35 | 1.7 (X1), AR-67 | The X1 example reads `steps.gate.output.machine_id`; the output of `validate@1` is `{valid, value}` (ADR 0030). With `on_reject: approval` it names nobody who decides (WP12) | X1 reads `steps.gate.output.value.<field>`; `validate@1` names its reviewers in `review` (ADR 0094) |
| 36 | 1.3, AR-16, AR-17 | A due approval or signal ends the run as `timed_out`; part 1.3 compensates only `failed` and `cancelled`, so a run that timed out while waiting keeps its effects (A2: HR record, account and badge stay), and `try` cannot handle a missing answer (WP12) | A wait deadline fails the step with class `timeout`, so `try`, `on_error` and compensation apply; `timed_out` stays for the run deadline. Decided 2026-11-18; new edge `waiting → failed` (ADR 0107) |
| 37 | FA-35, 1.7 | The assignment of incoming events to `wait_signal` is named, but not how an event or a form names the signal, nor its scope (WP12) | Signalling trigger `signal: {name, correlation}` and `POST /workflows/{name}/signals`; a signal wakes only runs of its own workflow (ADR 0095) |

## Decisions of the client

| # | Decision | Date | Recorded in |
|---|---|---|---|
| 17 | Accepted: `paused → needs_review` | 2026-11-16 | ADR 0028 |
| 18 | Accepted: `repeat` reaching `max` fails with `repeat_limit` | 2026-11-16 | ADR 0030 |
| 19 | Accepted into the format: `catch` reads `steps.<id>.error` | 2026-11-16 | ADR 0030 |
| 20 | Review rate per provider, implemented in WP7 | 2026-11-16 | engine migration 0003, `Metrics.provider_review_rates` |
| 21–23, 25 | Accepted as proposed: upload expiry 1 h, catch-up rules, `source` in subscription and poll, per-subscription rate limit | 2026-11-16 | ADR 0031, ADR 0032 |
| 24 | The contract documents stay MIT; ENTSCHEIDUNGEN (licence MIT) takes precedence over AR-33 | 2026-11-16 | ADR 0031 |
| — | `files` trigger tracks files by identity, not by an mtime watermark alone | 2026-11-16 | ADR 0032 amendment |
| 27 | Pull polling outside `flow-control`; restricted ingress login role in the dev stack; uvicorn pinned exactly with a guard test | 2026-11-16 | ADR 0038 |
| 29–31 | R3 in M1 with stand-ins and `schedule/cron`; A5 on `files/new_file` and `files/move_file`; static trigger field check | 2026-11-16 | ADR 0041 |
| — | Replay checkpoint per run belongs to M2 | 2026-11-16 | `docs/m1/report.md` |
| 33 | Redemption through flow-ingress as relay, sealed to the provider; no new path from providers to flow-control | 2026-11-16 | ADR 0053 |
| 34 | OIDC resources set by the installation; Studio header format and name reused | 2026-11-16 | ADR 0056 |

