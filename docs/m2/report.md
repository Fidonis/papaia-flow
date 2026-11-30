# M2 report (draft)

Status: for the client, 2026-11-17, at commit `281ed4e` plus the documents
of `748cbbe` and this report.
Exit criterion of M2 (part 1, 1.11): rights matrix automated; review of the
threat model; first partial penetration test including the delivery
endpoint. Plan: [`plan.md`](plan.md); requirement by requirement:
[`docs/traceability.md`](../traceability.md); decisions: ADR 0042 to 0068.

## Result in one paragraph

All twelve work packages of M2 are built; the MUSS items of WP5 that were
open at the end of the previous round (T-40, SE-12 c, P-21) are closed. The
rights matrix is automated over API and CLI: 352 lines, all pass
(`make test-matrix`). The two remaining exit items need people outside this
repository: the review of the threat model and the partial penetration test
are **prepared, not done** ([`threat-model.md`](threat-model.md),
[`pentest-scope.md`](pentest-scope.md)). M2 is therefore complete on the
side of this repository and open on the side of the client.

## Exit criteria

| Criterion | State | Evidence |
|---|---|---|
| Rights matrix automated | done | `docs/m2/raw/matrix-report.md`: 352 lines, 352 pass; 16 lines with an open part (cell `confirm_connection_use`, which has no operation of its own: the confirmation is the reviewer slot of a release beyond the author ceiling, ADR 0048, ADR 0052) |
| Review of the threat model | prepared; review open | `docs/m2/threat-model.md` |
| First partial penetration test incl. delivery endpoint | scope and test stand prepared; test open | `docs/m2/pentest-scope.md` (delivery endpoint `flow-ingress` = S3) |

## Tests

At commit `281ed4e`, Apple M3 Max, macOS 26.3, PostgreSQL 18.3 of
`deploy/compose/test` in Docker.

| Suite | Command | Result |
|---|---|---|
| Lint, types, wording, licences, error catalogue | `make lint` | green |
| Unit and static tests | `make test` | 1081 passed, 333 skipped (need the database) |
| Database tests | `make test-db` | 748 passed, coverage 93.69 % (minimum 90 %) |
| Rights matrix over API and CLI | `make test-matrix` | 352 lines, 352 pass |

## Measurements

Only what a script reproduces; raw data under `docs/m2/raw/`.

### Replay checkpoint (ADR 0063)

One run of a `for@1` over 10,000 items with one effect step each; planner
and expression helper only, no database.

    uv run --locked python docs/m2/bench/replay.py --items 10000 > full.json
    uv run --locked python docs/m2/bench/replay.py --items 10000 --checkpoint > checkpoint.json

| | Total planning | Last decision (10,000 steps recorded) | Worst decision | Raw data |
|---|---|---|---|---|
| Full replay | 83.95 s | 8.79 ms | 17.67 ms | `replay-full-for-10000.json` |
| With checkpoint | 24.31 s | 0.02 ms | 6.87 ms | `replay-checkpoint-for-10000.json` |

A test drives a run with and without the checkpoint and checks that every
decision is the same (`packages/flow-interpreter/tests/test_planner.py`).

### Not measured

The time from a lock in the IdP to the lock in Flow (P-11, 15 min) was
checked by hand on the dev stack (48 s and 129 s at a 60 s reconciliation
interval). That is an observation, not a reproducible measurement; P-11
rests on the interval setting and `test_directory.py`.

## Work packages

| WP | Content | State | ADRs |
|---|---|---|---|
| WP1 | Access model, matrix as data, folder tree, SE-16 order, simulation | done | 0042 |
| WP2 | Access store, `person_id` and group claim | done | 0042, 0043 |
| WP3 | Separate `flow-api`, read-only role, commands to the leader | done | 0044 |
| WP4 | Rights matrix over API and CLI | done | 0045 |
| WP5 | Releases, lock file, approval, risk levels, change classes, express path; T-40 for actions; pseudonymised evidence; files only drafts and proposals | done; OP-26 operational parameters open | 0048, 0066, 0067, 0068 |
| WP6 | Governance chain, anchors, export, access log, block protocol, restore hold | done | 0046, 0047 |
| WP7 | One installation per environment, promotion by bundle, rollback | done; signed bundles not built (stricter path), change windows to M3 | 0049 |
| WP8 | Registry with second person, connections, secret store, OpenBao/Vault driver, sealed hand-over, egress, retire | done | 0050 to 0054 |
| WP9 | Broker: subject tokens, `caller` section, per-step tokens, context assertion, IdP setup | done | 0055 to 0057 |
| WP10 | Delegation, escalation, break-glass, support view, joiner/mover/leaver, recertification | done | 0058 to 0062 |
| WP11 | Replay checkpoint, `env.*` in the lock file, retire, `subflow` incl. cancellation of children | done | 0054, 0063, 0064 |
| WP12 | Matrix report, threat model review pack, pentest scope | prepared | — |

Also built: host command for an IdP outage (`flow-outage`, pause and lock
only; ADR 0065).

## Decisions of the last round

1. T-40 (ADR 0066): a pending provider registration leaves the approved one
   in force; a changed or drifted capability halts its step with
   `unapproved` before any call; unchanged capabilities go on.
2. Evidence (ADR 0067): plain text for the registered duty
   (`FLOW_EVIDENCE_PLAIN_YEARS`, default 0), then keyed pseudonym; deletion
   after GW-33 (`FLOW_EVIDENCE_YEARS`, default 10).
3. File paths (ADR 0068): drafts and proposed registrations only; OP-26
   parameters not read yet.
4. Subflows (ADR 0064): a parent that ends cancels its running children.
5. IdP outage command: accepted for M2 as residual risk R-1, subject to the
   review.
6. Signed bundles not built; change windows (AR-32) to M3.

## Open and deferred

| Item | Requirement | Where |
|---|---|---|
| Review of the threat model | M2 exit | client, external reviewer |
| Partial penetration test incl. delivery endpoint | M2 exit | client, external tester |
| New runs of a drifted release are created and halt instead of not starting | AR-45 | M3 |
| Triggers of a provider with a pending registration pause entirely | T-40 (triggers) | M3 |
| Operational parameters of the overlay; tombstone | OP-26, B-22 | M3 |
| Change windows per environment | AR-32 (SOLL) | M3 |
| Person in plain text outside the evidence | SE-57, P-21 | M4 |
| Live OpenBao in the dev stack | SE-25 | M3 |
| `owner` run mode | SE-39 d | after the M0 spike decision |
| 14-day continuous operation of M1 | M1 exit | reference VM, final snapshot 2026-11-30 |
