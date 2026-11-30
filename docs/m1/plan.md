# M1 — Core: work packages

Scope (part 1, section 1.11): format, interpreter, queue, effect classes,
`needs_review`, API, CLI; provider contract `v1alpha` with `schedule` and
`files`, frozen only after spike (f) has passed.
Exit criterion: R3 and A5 run internally in continuous operation; AR-26 green.

Inputs: accepted ADRs 0002–0009, 0011 (fallback SE-39 d in force), 0012,
0021–0024 and the change list [docs/m0/spec-changes.md](../m0/spec-changes.md).
M1 starts with empty packages; spike code is only taken over after review as
new code (part 5).

Identity and governance (broker, folder RBAC, releases with lock file approval,
audit) are M2. In M1 every run uses the `service` mode with the development
service identity; the definition validator already enforces the identity rules
of AR-06 with the fallback of ADR 0011.

## Build order

```
WP1 format ──► WP2 lock file ──► WP5 interpreter ──► WP9 API/CLI ──► WP10 exit
      │                              ▲      ▲               ▲
      └──► WP3 state model ──► WP4 queue/engine      WP7 contract ──► WP8 services
                                     ▲
                               WP6 needs_review
```

## Work packages

### WP1 — Definition format `v1beta1` (package `packages/flow-definition`)

| Covers (MUSS) | AR-10, AR-11, AR-12 (definition side), AR-46, AR-07 (syntax tree and referenced paths), AR-08 (subset and suite), AR-66, AR-27 (version suffix), FA-04 (schema part), FA-05, FA-22 (syntax), FA-32 (bound), AR-06 (validator part, fallback of ADR 0011) |
|---|---|
| Acceptance | AR-10 test set (anchor, alias, duplicate key rejected; reordering, comments and whitespace give the same digest); AR-66 test set (title, comment, layout hint keep the behaviour digest; prompt, `when`, SQL `statement`, recipient, cron expression and validator rule change it); schema has no jump target (AR-11); host name and secret patterns rejected (AR-12, T-02 definition part); typed and text interpolation, escaping and nesting (AR-46); API returns referenced paths for every expression (AR-07); `repeat` without bound rejected (FA-32); `caller` with a waiting step and `approver` rejected (AR-06, ADR 0011); catalogue count ≤ 30 (FA-05) |
| Depends on | ADR 0002 (`cel-expr-python`), ADR 0007, MP-c, MP-d |
| Not provable locally | Round trip over all templates (FA-13) needs the editor (M3) and the template set (FA-03) |

### WP2 — Lock file, deployment digest, capability list and diff

| Covers | AR-42 (parts available in M1: subflow digests, provider capability hashes and major versions, connection ids and contracts, form schemas, governed variables), AR-05, AR-12 (capability list), FA-17 (`--capabilities` machine output), AR-45 (drift detection for provider capabilities) |
|---|---|
| Acceptance | One test per lock file component: its change changes the deployment digest and appears in the capability diff; new image digest with unchanged capability hash does not; capability list of R3 and A5 equals the expected list |
| Depends on | WP1; registry entries from WP7 |
| Deferred | MCP tool schema hashes, model names, map entry text, service identity role list (M2/M4) |

### WP3 — Run state machine as executable model

| Covers | AR-26, AR-04, state automaton of 1.3, `not_sent` (spec-changes 6) |
|---|---|
| Acceptance | Model test: ≥ 10,000 sequences per CI run (crash, lease expiry, signal, cancel, kill switch, outage of `flow-control`, up to 50 events), seed logged; every sequence ends in a state of 1.3; no step re-runs after `succeeded`; counterexamples become fixed regression cases. Nightly ≥ 1,000,000 |
| Depends on | — (pure model); later bound to WP4 by a conformance test |
| Not provable locally | Nightly 1,000,000 runs need the scheduled CI job |

### WP4 — Queue and execution layer on PostgreSQL

| Covers | AR-03, AR-04, AR-13, AR-14, AR-15, AR-16, AR-18, AR-49, OP-08, OP-10 with `idle_in_transaction_session_timeout` and `xmin` age alert (spec-changes 4), AR-02, AR-05 |
|---|---|
| Acceptance | Architecture test: no module outside the execution layer touches queue tables (AR-03); interrupted transition leaves no state without journal entry; write to a terminal run rejected by the database (AR-04); fenced worker result rejected (AR-14); retry only for `retryable`/`rate_limited` and never `at_most_once` (AR-15); attempt mark directly before the call, refused connection is `not_sent` (spec-changes 6); waiting runs hold no worker slot (AR-16); fairness between folders (AR-18) |
| Depends on | WP3, ADR 0004, 0005, 0006 |
| Not provable locally | B-05/OP-43 nightly durability on the reference VM; GW-12 load on the reference VM |

### WP5 — Interpreter

| Covers | AR-11 (all blocks), FA-04 (runtime part), AR-17, FA-32, FA-35, AR-46 (runtime), AR-09, AR-07 (evaluation in its own process, hard stop after P-42) |
|---|---|
| Acceptance | One runtime test per step attribute (FA-04); A2 with forced error: compensations in reverse order, end state `compensated` (AR-17); T-33 (regex bomb stopped within P-42); template stage cannot reach file, network or environment (AR-09); `wait_signal` wakes exactly the correlated run (FA-35) |
| Depends on | WP1, WP4 |

### WP6 — `needs_review` and operator flow

| Covers | AR-48, AR-13 (OP-43 part), AR-22 (kill switch, minimal: global, per workflow, per provider and capability) |
|---|---|
| Acceptance | Three decisions on a forced case (occurred, not occurred, cancel with compensation), one audit entry each, metric review rate exported; T-11, T-44 for the kill switch |
| Depends on | WP4, WP5 |

### WP7 — Provider contract `v1alpha`, providers `schedule` and `files`

| Covers | AR-33, AR-51, AR-52, AR-53, AR-54, AR-55, AR-56, AR-63, AR-64, AR-62, AR-57, AR-59 (`/v1alpha`), AR-19, FA-36 (`files` part), amendments of ADR 0008 (heartbeat as long poll on `GET subscriptions`, explicit lease duration, OP-07 extended) |
|---|---|
| Acceptance | Contract conformance cases from spike (f) rebuilt as product tests; AR-19: daylight saving change, outage over several due times with each catch-up rule, holiday from the operating calendar, exactly one trigger per due time (OP-06); `files`: trigger, restart after hard kill, one action, against a directory |
| Depends on | WP4 (event table), WP8 (`flow-ingress`) |
| Not provable locally | Freeze of the contract (third-party build probe, AR-35) |

### WP8 — Services and worker protocol

| Covers | Service split of part 2 for M1 (`flow-control`, `flow-api`, `flow-ingress`, worker pool, `flow-egress` per ADR 0021), OP-13 (worker protocol; mTLS from the start), AR-28 (leader lock; active/passive pair is class M, M5), OP-20 (drain) |
|---|---|
| Acceptance | Compose profile `flow` starts with PostgreSQL and Keycloak only as foreign services (AR-01 part); planned stop without `needs_review` (B-07 part); egress doctor check incl. isolated gateway mode (spec-changes 7) |
| Depends on | WP4, WP7 |

### WP9 — API and CLI

| Covers | FA-19 (resources of M1 with OpenAPI and idempotency keys), FA-12 (CLI for every API action of M1), FA-14 (same error codes in API and CLI), FA-30 (error catalogue in German and English) |
|---|---|
| Acceptance | OpenAPI contains every resource; one test per writing endpoint: repeated `Idempotency-Key` has no second effect; `flow workflow validate` and the API return identical codes and positions; every error code has entries in both language files (CI check) |
| CLI in M1 | `flow version|doctor`, `flow workflow validate|diff|plan|apply|test`, `flow run start|list|get|cancel|retry|review|logs`, `flow provider list|register|verify|test`, `flow subscription list|get|reset-position`, `flow event list|get|replay`. No import command for foreign formats (ADR 0024) |
| Depends on | WP1–WP8 |

### WP10 — Exit

| Covers | R3 (schedule digest) and A5 (file intake on a share) as definitions with expected capability lists; continuous operation on the internal installation; AR-26 green in CI |
|---|---|
| Acceptance | Both flows run on the internal installation without lost run, lost event or duplicate effect over the agreed period; report with measured values and sources |
| Duration | 14 days on the reference VM without lost run, lost event or duplicate effect (client decision, 2026-11-16) |
| Not provable locally | "Continuous operation" needs the internal installation and calendar time |

## Client decisions (2026-11-16)

- Loop variable of `for`: `item` (`loop` is reserved in CEL).
- The step type for delegated model work is not built in M1; it gets a neutral
  name in M4. No exception in the wording check.
- Continuous operation for the M1 exit: 14 days on the reference VM without
  lost run, lost event or duplicate effect.
- No third-party property-test library; WP3 uses its own seeded generator
  (ADR 0026).
- License texts of statically linked libraries for the SBOM remain open until
  the first artefact.

## Open points

1. R3 needs a summary step (`llm`) and delivery (`mail`); both belong to M4 in
   1.11. M1 runs R3 with the delivery as a recording sink unless the client
   decides otherwise.
2. Open from WP8, not MUSS for M1 (client, 2026-11-16):
   - P-41 connection secrets by reference in the `ActionCall` (SE-93, release
     0.6 after F3) and T-69;
   - the signed sequence counter with gap and regression marks of T-39 (SE-98,
     devices at `flow-edge`, M4); repeated and out-of-window deliveries of T-39
     are rejected since WP8. Position markers are opaque to Flow, so a
     regression of a position (SE-97) needs a comparable marker from the
     contract first;
   - the back channel at `flow-edge` (M4);
   - CA rotation under load;
   - restart of the daemon and the host during operation (WP10);
   - the OpenSSL notice for the SBOM (licence texts of statically linked
     libraries, see client decisions).
3. Open from WP9:
   - done: API listener in the dev stack, `flow login`, binding of provider
     triggers on activation and the live test (ADR 0040, `docs/m1/demo.md`);
   - `flow-api` as its own process with the RBAC of M2 (spec change 28);
   - sign-in of the CLI outside the dev realm (device grant, M2);
   - static check of trigger fields used in expressions against the event
     schema of the manifest (the demo found `${trigger.time}` only at run
     time);
   - test section of the format (FA-15: fixtures, virtual clock, regression
     files) belongs to "Testläufe" of M3 in 1.11; M1 keeps the dry run of
     `flow workflow test`.
