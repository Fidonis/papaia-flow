# Threat model review pack (M2 exit)

For an external security reviewer. Exit criterion of M2 (part 1, 1.11):
"Review des Bedrohungsmodells". This pack states what M2 built against the
threat model of part 3.1, where each control lives and how it is tested,
and the residual risks that are accepted or open. The review itself is done
by the client with a reviewer from outside this repository; its result is
recorded at the end of this file, not claimed here.

Status: 2026-11-17. The version under review is the commit that adds the
filled-in result table in section 7. Requirement by requirement:
[`docs/traceability.md`](../traceability.md). Decisions: `docs/adr/0042` to
`docs/adr/0068`.

## 1. System as built in M2

Processes, all in containers of the dev stack
(`deploy/compose/dev/docker-compose.yml`). The reference VM of M1 runs the
same images.

| Process | Role | Database role | Listens on | Networks |
|---|---|---|---|---|
| `flow-api` | REST API and CLI back end; checks role and binding on every request (SE-10); sends changes as commands to the leader | `flow_api`, read only (ADR 0044) | 8444 (TLS; dev: 127.0.0.1:58443) | default, flow-data, flow-commands |
| `flow-control` | Leader: execution layer, planner, registry, broker (subject tokens, per-step tokens), secrets, governance chain, release decisions | `flow_owner` | 8443 worker protocol (mTLS), 8445 commands (mTLS), 8446 SCIM (TLS, when enabled) | flow-data, flow-workers, flow-commands, flow-idp |
| `flow-ingress` | Provider contract endpoint: sessions, event delivery, callbacks, secret redemption relay | `flow_ingress` | 8443 (mTLS) | flow-data, flow-redeem, one network per provider |
| `flow-worker` | Executes steps; no database connection | none | none | flow-workers, provider networks |
| `flow-poller` | Pull polling (pool `poller`) | none | none | flow-workers, provider networks |
| `flow-egress` | Forward proxy; only to hosts of approved connections (T-06) | none | 3128 | provider networks, flow-outside |
| providers | `files`, `schedule`, `sql` (stand-in) | none | 8443 (mTLS) | own network each |
| `flow-db` | PostgreSQL 18.3 | — | 5432 (dev: 127.0.0.1:55432) | flow-data |
| `keycloak` | IdP of the dev realm `flow-dev` | — | 8080 (dev: 127.0.0.1:58080) | default, flow-idp |

Host tools with the database connection of flow-control: `flow-restore`
(ADR 0047), `flow-outage` (ADR 0065).

## 2. Data flows and trust boundaries touched in M2

| Flow | Boundary | Authentication | Controls built in M2 |
|---|---|---|---|
| Browser/CLI → `flow-api` | TB2 | OIDC bearer token of the realm, `person_id` attribute, group claim | Rights matrix of 3.3 (ADR 0042, 0045), folder RBAC, payload views full/redacted/withheld, SE-16 reason codes without object names |
| `flow-api` → `flow-control` commands | TB3 | mTLS, service CA | Leader checks again (`FLOW-RELEASE-APPROVAL-REQUIRED`, separation of duties), idempotency keys |
| `flow-control` → workers | TB3 | mTLS worker certificate `worker/<pool>/<id>`, lease proofs bound to the worker | Pools isolated (OP-13), claim checks: kill switch, connection in force (SE-58), capability approval (T-40, ADR 0066), `caller` section (ADR 0055) |
| Worker → provider | TB6 | mTLS provider CA; per-step token and ES256 context assertion (ADR 0056) | Provider network per provider, egress only to connection hosts (ADR 0053) |
| Provider → `flow-ingress` | TB6 | mTLS provider certificate, session bound to the registered manifest digest | Approved registrations only (ADR 0050), kill switch per provider (OP-100) |
| Secret hand-over | TB3, TB6 | One-time `secret_ref`, redeemed via `flow-ingress` relay; response sealed to the provider (X25519/HKDF/AES-GCM) | Secrets never reach the worker (ADR 0053), write-only secret store (ADR 0051) |
| `flow-control` → Keycloak | TB8 | Client credentials, `private_key_jwt`, one key per identity (ADR 0057) | Token exchange per step; directory reconciliation and lock within P-11 (ADR 0061) |
| Overlay, add-on, bundle files | TB9 | none (host file system) | Drafts and proposals only (ADR 0049, ADR 0068) |
| Host administration, backups | TB10 | host access | Governance chain with signed anchors and export (ADR 0046), block protocol outside the database and hold after restore (ADR 0047), host command for IdP outage limited to pause and lock (ADR 0065) |

## 3. Threat actors and the controls of M2

| Actor (3.1) | Goal | Controls in M2 | Tests |
|---|---|---|---|
| A2 normal user | data beyond own rights | Realm role × folder binding (SE-10); payload views; simulation only for auditors and admins | `make test-matrix` (352 cells, API and CLI), `packages/flow-services/tests/test_access_api.py` |
| A3 author, also with a second account or via CI | borrow rights, bypass approval | Separation of duties on `person_id` (SE-12 a/b/d); closed deployment digest with capability diff (SE-11); risk levels and change classes (ADR 0048); author ceiling; file paths only drafts (ADR 0068); bundles only submissions (ADR 0049) | `test_releases.py::test_separation_of_duties`, `test_environments.py`, `test_file_paths.py` |
| A4 compromised connector or MCP server | reuse tokens, change schema afterwards | Token per step and audience (ADR 0056); capability hash pinned in the lock file, changed capability halts with `unapproved` (ADR 0066) | `test_exchange.py`, `test_capability_approval.py` |
| A5 administrator, host root, overlay writer | read content, bypass approval, cover tracks | Admin never approves; break-glass only with own role, reason, 240 min and second-person confirmation for payloads (ADR 0060); governance chain with external anchor and SIEM export; overlay only proposals | `test_emergency.py`, `test_governance.py`, `test_file_paths.py` |
| A6 leaver | continuing powers | Reconciliation with the IdP, lock within 15 min measured 48 s and 129 s at a 60 s interval on the dev stack; recertification with lock after grace (ADR 0061, 0062) | `test_directory.py`, `test_recertification.py` |
| A7 compromised worker | steps and tokens of other pools | No database access; pool from the certificate; lease proof per worker; subject tokens stay in flow-control (ADR 0055) | `test_worker_protocol.py::test_pool_and_proof_are_bound_to_the_certificate` |
| A8 malicious provider | forge events, take more than declared | Manifest digest bound to the session; registration approved by a second person; capability changes halt; egress only to connection hosts; secrets sealed per provider | `packages/flow-contract/tests/test_ingress.py`, `test_egress.py`, `test_secret_refs.py` |
| A1 external sender | trigger actions | Unchanged from M1 (webhook stand-in not in the dev stack); part of the pentest scope | — |

## 4. Accepted residual risks

Each needs the reviewer's explicit agreement or a finding.

| # | Risk | Why accepted | Where |
|---|---|---|---|
| R-1 | Whoever holds the database credentials of flow-control on the host can run `flow-outage pause` and `flow-outage lock <person>` without the IdP. | This is threat actor A5, who can already do more with the same credentials. The command can neither resume, unlock, read nor export; every use is in the governance chain; lifting needs break-glass or `flow-admin` over the API. Accepted for M2 on 2026-11-17, subject to this review. | ADR 0065, `docs/operations/idp-outage.md` |
| R-2 | A database owner can drop the triggers that keep the governance chain, the block protocol and the approval evidence append-only. | A5; detected by the signed anchors and the SIEM export outside the database (T-13). | ADR 0046, 0047, 0067 |
| R-3 | A maintenance change of a provider (same capabilities, new image) is not checked against an image signature in Flow. | Flow keeps the stricter rule of ADR 0050 instead: every registration change needs a second person. | ADR 0066 |
| R-4 | A provider with a pending registration delivers no events until the decision, also for unchanged triggers. | Availability, not confidentiality or integrity; stricter than T-40. | ADR 0066 |

## 5. Known gaps (open, not accepted)

| Gap | Requirement | Planned |
|---|---|---|
| New runs of a drifted release are created and halt at the affected step instead of not starting | AR-45 | M3 |
| Operational parameters of the overlay (switch a trigger off, limits, retention) are not read; such files have no effect | OP-26, B-22 | M3 |
| Signed bundles of a registered publisher | SE-12 c (alternative) | not planned; the stricter path holds |
| Person in plain text outside the approval evidence: slot decisions, submitter and authors of releases, actor in the chain body | SE-57, P-21 | M4 data protection documentation |
| `owner` run mode | SE-39 d | after the M0 spike decision |
| Webhook receiver and `flow-edge` | TB1, TB6 | M3/M4 |

## 6. Questions for the reviewer

1. Is the split of `flow-api` (read-only role) and the leader (all writes,
   all secrets, all tokens) a sufficient boundary for TB3, given that both
   run on the same host and database?
2. Is the section rule for `caller` (ADR 0055: subject token held at most
   600 s, no wait step inside a section) adequate against token replay by a
   compromised worker?
3. Are R-1 to R-4 acceptable as stated?
4. Does the evidence pseudonymisation (keyed HMAC pseudonyms, key only in
   flow-control) meet SE-57 in the reviewer's reading, or is a reversible
   pseudonym with a separate key custodian expected?

## 7. Review result

To be filled in by the client after the review.

| Item | Result | Reviewer | Date |
|---|---|---|---|
| Threat model and data flows of M2 | open | | |
| Residual risks R-1 to R-4 | R-1 accepted for M2, subject to review; others open | | |
| Findings | | | |
