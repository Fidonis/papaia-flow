# M2 — Identity and governance: work packages

Scope (part 1, section 1.11): broker in `flow-control`, folder RBAC, releases
with lock file, environments, audit, registry.
Exit criterion: rights matrix automated; review of the threat model; first
partial penetration test including the delivery endpoint.

Inputs: M1 as reported in [docs/m1/report.md](../m1/report.md), ADRs up to
0041, the change list [docs/m0/spec-changes.md](../m0/spec-changes.md). Part 3
(security) is binding; a requirement that cannot be met stops the work and is
reported, it is not weakened.

The two exit items "review of the threat model" and "partial penetration test"
need people outside this repository. M2 prepares them (WP12) and records the
result; it does not claim them.

## Build order

```
WP1 access model ──► WP2 access store ──► WP3 flow-api process ──► WP4 matrix via API/CLI
        │                    │                     │
        │                    ▼                     ▼
        │            WP6 governance chain   WP5 releases and approval ──► WP7 environments
        │                    ▲                     │
        └──► WP8 registry, connections, secrets ───┘
                             │
WP9 broker in flow-control ──┴──► WP10 break-glass, delegation, support, JML
WP11 M1 carry-overs (independent)          WP12 exit
```

## Work packages

### WP1 — Access model (new package `packages/flow-access`)

A pure library without I/O: realm roles (capability) times folder bindings
(reach), as part 3.3 demands ("a right only arises from realm role and folder
binding").

| Covers (MUSS) | SE-10 (library part), the matrix of 3.3, folder tree (depth ≤ 4, inheritance downwards), bindings of group, person or service identity to a folder role per environment, two `owner` for shared folders, SE-16 `evaluate` with the fixed order of the twelve reason codes, SE-36 (simulation as functions) |
|---|---|
| Acceptance | The matrix is data (`MATRIX`); a generated test produces for every cell one positive and one negative case, plus `flow-deployer`, `flow-breakglass` and folder role `support`; every reason code of SE-16 has a German and English text in the error catalogue; first denial wins (property test over all subsets of denials) |
| Depends on | — |

### WP2 — Access store on PostgreSQL

| Covers | Folders, bindings, environments as tables (schema `flow_access`), group claim `kc_groups` and person attribute `person_id` from the token (SE-12 b), loading a principal's effective bindings |
|---|---|
| Acceptance | DB tests: tree depth > 4 rejected; shared folder with one `owner` rejected; binding per environment does not leak to another (AR-36 part); revoking a binding takes effect on the next request |
| Depends on | WP1 |

### WP3 — Separate `flow-api` process (ADR 0039, second step)

| Covers | API leaves the leader of `flow-control`; own process and container; reaches `flow-control` only for what part 3 keeps there (SE-39 a); every operation authorised through WP1 and WP2 |
|---|---|
| Acceptance | Dev stack with `flow-api` as its own service; M1 API tests stay green against the new process; stopping the leader does not stop reads |
| Depends on | WP1, WP2 |

### WP4 — Rights matrix via API and CLI (SE-10 complete)

| Covers | SE-10: for every matrix cell a positive and negative test over API and CLI; test report as artefact |
|---|---|
| Acceptance | `make test-matrix` writes `docs/m2/raw/matrix-report.md` with one line per cell and path (API, CLI) |
| Depends on | WP3 |

### WP5 — Releases with lock file and approval

Status: done (ADR 0048), express path included; `unapproved` on a changed
capability hash under an active release (T-40, ADR 0066) done for actions.
Pseudonymised evidence after the retention duty (P-21, ADR 0067) done.
Overlay and add-on files create drafts and proposals only (SE-12 c, T-25,
ADR 0068). Open outside the MUSS items: the operational parameters of OP-26.

| Covers | SE-11 (closed digest approved together with the capability diff), SE-12 (separation of duties on `person_id`; `flow-deployer` never approves), SE-13 (risk levels G, T, H, K), SE-56 (change classes), SE-14 (author ceiling), SE-57 (approval evidence), FA-20, AR-37 (submission only) |
|---|---|
| Acceptance | T-02, T-09, T-25, T-28, T-36, T-40, T-60, T-61, T-65 as far as they need no other milestone |
| Depends on | WP3, WP6 |

### WP6 — Governance chain and access log

| Covers | SE-60 (append-only, hash-chained; signed anchor per P-25), SE-61 (access log without payloads), SE-66 (block protocol, separately stored) |
|---|---|
| Acceptance | T-13 (tampering with one entry is detected), T-55 (no payload in the log), T-34 part (restore stays in hold until the block protocol is applied) |
| Depends on | WP2 |

### WP7 — Environments, promotion, rollback

| Covers | AR-36, AR-37, AR-38 |
|---|---|
| Acceptance | A run in `test` can use neither connection, state nor service identity of `prod`; promotion moves the definition digest and creates a new lock file; rollback to a digest with a now blocked capability is rejected, a valid rollback is in the audit |
| Depends on | WP5 |
| Status | done (ADR 0049): one installation per environment with a guard in the database; promotion by bundle with approval or confirmation in the target; rollback with policy check and chain entry. Not built: signed bundles of a registered publisher (SE-12 c alternative; every bundle stays a submission, the stricter path, ADR 0068). Moved to M3: change windows per environment (AR-32, SOLL), with the operations UI |

### WP8 — Registry, connections, secrets

| Covers | Provider registration released by `flow-reviewer` (matrix row), SE-23 (connection bound to hosts, own version and approval), SE-24 (right of use), SE-58 (connection use as capability), SE-21 (built-in store with envelope encryption, online rotation), SE-22 (secrets write-only), SE-25 (OpenBao/Vault KV v2 driver) |
|---|---|
| Acceptance | T-06, T-08, T-12, T-23, T-42, T-48 |
| Depends on | WP2, WP6 |

### WP9 — Broker in `flow-control`

Status: part 1 done (ADR 0055): custody of subject tokens, section rule of
`caller`, re-authentication by the same person, T-24, T-29, T-74. Part 2
done (ADR 0056): per-step tokens from the Keycloak exchange and client
credentials, context assertion with provider verification, validator
warning above 300 s (T-04, T-14, T-27, T-74), `flow-doctor --realm` (T-17).

| Covers | SE-01, SE-02, SE-03, SE-04, SE-06, SE-08, SE-39 (token custody), the four modes `caller`, `approver`, `service`, `owner` (fallback of ADR 0011 stays until SE-39 d is decided) |
|---|---|
| Acceptance | T-04, T-14, T-17, T-24, T-50 against the dev realm |
| Depends on | WP3, WP8 |

### WP10 — Break-glass, delegation, support view, joiner/mover/leaver

| Covers | SE-27, SE-28, SE-55, SE-26 (SCIM endpoint internal), SE-29 (recertification campaign), SE-17 (redacted view) |
|---|---|
| Acceptance | T-10, T-15, T-20, T-21, T-35, T-63 |
| Depends on | WP5, WP6, WP9 |

Status: part 1 done, delegation (SE-28, T-20) and hand-over of `caller` runs
(SE-08, G4-14), ADR 0058; escalation of stalled approval slots, ADR 0059;
part 2 done, break-glass activation and support view (SE-27, SE-55, SE-63,
T-35), ADR 0060; part 3 done, joiner/mover/leaver with internal SCIM
endpoint and IdP reconciliation (SE-26, T-15, T-63 SCIM part), ADR 0061.
Part 4 done: recertification campaign with lock after the grace period
(SE-29, T-21), ADR 0062. WP10 complete.

### WP11 — Carry-overs from M1

| Item | Origin |
|---|---|
| Replay checkpoint (replay cost is quadratic in the number of plan steps) | M1 report, ADR 0030 |
| `env.*` variables in the lock file | AR-42 part open in M1 |
| Deactivate / retire a deployment (API and CLI) | M1 runbook, needed before R3 can be removed from a host |
| `subflow` runtime | AR-11, M1 traceability |

Status: replay checkpoint, runs by deployment digest and `env.*` pinned in
the lock file done (ADR 0063, spec change 32); retire exists since WP6
(`flow workflow retire`); `subflow` runtime done (ADR 0064). WP11 complete.

### WP12 — Exit

| Item | Done by |
|---|---|
| Rights matrix automated | WP4 report |
| Review of the threat model | prepared here (`docs/m2/threat-model.md` with the data flows of M2), held by the client with a security reviewer |
| First partial penetration test including the delivery endpoint | scope document and test stand prepared here; the test itself is external |

Status: prepared. Threat model review pack
[`threat-model.md`](threat-model.md), partial penetration test scope
[`pentest-scope.md`](pentest-scope.md), report [`report.md`](report.md).
Review and test need people outside this repository; their results are
recorded in those files.

## Rules for this milestone

* Every API operation checks role and binding on the server (SE-10). No
  operation is added without its row in the matrix.
* Reason codes and every new error code are in the catalogue in German and
  English (FA-30, SE-16).
* Texts of a denial never name objects the caller may not see (SE-16).
