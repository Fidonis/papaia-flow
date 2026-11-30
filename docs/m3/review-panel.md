# Review panel: enterprise readiness and suite integration

Status: accepted. The client accepted every recommendation of the last
section on 2026-11-18 ("ok" to C1–C7). C5 still needs the legal review
before it applies.

Eight reviews looked at papaia Flow and the papaia suite, all read-only:
knowledge map, suite architecture, IT operations, compliance and public
sector, product and UX, language-model steps, integration, and security. A second round
checked the load-bearing claims at the source, resolved the conflicts
between the reviews, and ranked the result.

## Verified findings

| # | Finding | Evidence |
|---|---|---|
| 1 | The provider toolkit checks the context assertion only on request; `context_mode` defaults to `off` | `packages/flow-providers/src/papaia_flow_providers/toolkit.py:289`, `standins.py:125` |
| 2 | The MediaWiki add-on uses per-user browser OAuth. Flow service or other non-interactive steps cannot use it. `mediawiki-mcp-rbac` writes through a bot account, so the wiki history loses the acting person | `papaia-addons/mediawiki/docker-compose.yml:155-170` |
| 3 | The knowledge map accepts any client when `oidc_allowed_azp` is empty, and accepts several audiences | `papaia-knowledge-map/src/config.py` |
| 4 | Studio still offers `legacy_passthrough` for connectors. It is flagged and forbidden from class `personal` up | `papaia-studio/deploy/config-examples/connectors.yaml:17` |
| 5 | The Assist gate keeps its bindings in memory, not tied to a Flow run, release digest or assertion. It is not live yet (feature flag) | `papaia-assist/src/app/services/gate_provider.py` |
| 6 | Flow has no `/metrics`, `/healthz` or `/readyz` | `packages/flow-services` |
| 7 | The SIEM export is a JSON-lines file only | `governance.py:165ff` |
| 8 | `find_workflows` exists and matches names only | `packages/flow-services/src/papaia_flow_services/mcp.py:133` |
| 9 | The map strips governance keys such as `ropa_ref` and `data_subjects` from every response | `papaia-knowledge-map/src/mapstore/models.py:65-86` |
| 10 | Studio integrates with the map through one delegating entry and never calls `report_outcome` | `papaia-studio/docs/adr/0044-knowledge-map-integration.md` |
| 11 | Deputies: Flow allows 90 days, Studio 180 days | ADR 0058, `papaia-studio/.../api/deputies.py:35` |
| 12 | The map README rules out service accounts | `papaia-knowledge-map/README.md:191` |

Further:
- ADR 0017 (per-workflow map export) is still Proposed.
- `docs/upstream/` has no proposals filed yet.
- Under ADR 0011, almost every waiting flow runs as `service`.

## Conflicts and the recommended resolution

1. **Governance chain: federate.** Assist's proposal to write into
   `flow_gov` would couple the products at the database, backup and restore
   layers. Recommended instead:
   - one chain specification for the suite: canonical JSON,
     `sha256(prev||body)`, pseudonym from `person_id`, one anchor format;
   - each product's anchor head recorded in a non-prunable Manager chain;
   - one SIEM transport;
   - a verifier in Manager.
2. **Map and service identities: amend the rule, do not break it.** The new
   rule is "never a shared or broad-role service account; per-workflow
   service principals with owner-approved narrow roles are allowed, declared
   as caller type `service`" (KM-02, KM-04, KM-05; a map ADR). Until these
   ship, "Wissen nachschlagen" is offered only in caller sections.
3. **Map entries: one delegating entry plus a live `find_workflows`.** This
   follows Studio ADR 0044 and supersedes ADR 0017, dropping AR-23,
   KM-07..09, SE-84 and GW-61..63.
   - No names leak, and no map identity reaches into Flow.
   - `find_workflows` gains a description search and the KM-11 fields.
4. **`report_outcome` from runs: not in M3 or M4.** Feedback comes through
   offline paths instead:
   - regression fixtures go into the map's gold set;
   - design-time lookups with the author's token are opt-in.
5. **Log retention:** keep 90 days. Releases classified as Regulation (EU) 2024/1689 Annex
   III high-risk get at least 6 months. *Legal review needed.*
6. **Retention period:** retention classes chosen at release (Buchungsbeleg
   8 years, Handelsbrief 6, Aktenplan code, or custom) instead of one
   10-year default. *Legal review needed.*
7. **Runtime choice of a server from the map: rejected.** The candidate
   sources are pinned in the lock file at release. The map ranks only
   within that set. A new source is drift and leads to `unapproved`.
8. **Deputies:** the suite uses 90 days, renewable, with one record.

## Gaps no single review covered

- CRA Art. 14 reporting duties have applied since 2026-09-11. A disclosure
  runbook is due now.
- Data-subject rights across the suite (DS-09: Art. 15 search and export,
  Art. 17 erasure including backups).
- Write attribution in target systems: the run ID and the approving person
  must appear in the wiki or DMS history.
- Qualified electronic signatures for administrative decisions (later).

## Roadmap

### M3 now (affects the design and UI in progress)

| # | Item | Effort | Owner |
|---|---|---|---|
| 1 | `context_mode` defaults to `enforce`; the conformance suite requires it; the doctor warns | S | Flow |
| 2 | Map token profile: mandatory client allowlist, one audience; no `legacy_passthrough` on Flow paths | S | map, Studio |
| 3 | Assist gate bindings persisted and tied to run, release digest and assertion before the flag is turned on | S–M | Assist |
| 4 | File KM-01..15 upstream; map ADR on service principals; supersede ADR 0017 | S | Flow, map |
| 5 | `security.txt`, one suite `SECURITY.md`, CRA Art. 14 runbook | S | all |
| 6 | "Wissen nachschlagen" v2: topics from the map, abstention codes as branches, run identity shown, pinned sources | M | Flow, map |
| 7 | Release fields: purpose, legal basis, retention class, purpose category under Regulation (EU) 2024/1689, data class (Studio scale); deterministic plain-language explanation | M | Flow, reuse Studio compliance pack |
| 8 | Shared task-item format and `GET /me/tasks`; mobile task card with re-authentication, no one-click approval | M | Flow, Studio |
| 9 | Stable `person_id` claim for the suite (= SCIM `externalId`) | M | core, Flow |
| 10 | `/healthz`, `/readyz` | S | Flow |

### M4

| # | Item | Effort |
|---|---|---|
| 11 | `/metrics`, OpenTelemetry, SLO rules; SIEM over syslog/TLS and HTTPS with a versioned schema | M |
| 12 | Production compose profile, Helm, hardening, backup/DR with restore drill, upgrade runbook | L |
| 13 | `find_workflows` v2 plus one static map entry, shared contract with Studio `find_apps` | M |
| 14 | MCP bridge (AR-58) with one connector SDK and scope grammar before contract v1; mail and Microsoft 365 connectors; connection templates | L |
| 15 | Release gate for language-model steps, lock-file pins for prompt, route and test set, suite model-route policy, budgets | L |
| 16 | Compliance guardrails: Annex III and Art. 5 blocked purposes, no administrative act without a person step unless a legal basis is recorded, co-determination feed shared with Studio, retention classes | M |
| 17 | Federated governance specification, Manager verifier, signed event outbox, one deputy record | M |
| 18 | Data-subject rights across the suite (DS-09) | M |

### Later

| # | Item |
|---|---|
| 19 | Supply chain (SBOM, signing, SLSA); keys off the database host (HSM or OpenBao Transit, RFC 3161 timestamps) |
| 20 | Department template packs, e-invoice flagship template; public-sector pack only with a committed pilot; bounded delegation step |

## Questions for the client

| # | Question | Recommendation (accepted 2026-11-18) |
|---|---|---|
| C1 | Federated chains instead of modules writing into `flow_gov`? | Yes |
| C2 | One delegating map entry plus live `find_workflows`, superseding ADR 0017? | Yes |
| C3 | Per-workflow, role-capped service principals for the map; lookups caller-only until then? | Yes |
| C4 | `report_outcome` from runs? | No for M3 and M4 |
| C5 | Retention classes and a 6-month log override for Annex III releases? | Yes, after legal review |
| C6 | Flow as a first-party add-on; Studio required for the shared inbox, deputies and catalogue? | Yes |
| C7 | First pilots: customer types, Länder, two backend systems, who runs production? | One Kommune and one Sparkasse or SME; mail/M365 plus DATEV or a DMS; customer IT at reference class S |

## Decisions (2026-11-18)

- **C1** Federated chains: each product keeps its own chain; no module
  writes into `flow_gov`.
- **C2** One delegating map entry plus a live `find_workflows`. ADR 0017 is
  superseded; AR-23, KM-07..09, SE-84 and GW-61..63 are dropped.
- **C3** The map rule is amended as proposed (KM-02, KM-04, KM-05). Until
  then "Wissen nachschlagen" is offered only in caller sections.
- **C4** No `report_outcome` from runs in M3 or M4.
- **C5** Retention classes and the 6-month log override for Annex III
  releases, after legal review. Until then the current defaults stay.
- **C6** Flow is a first-party add-on. The shared inbox, deputies and
  catalogue need Studio.
- **C7** First pilots: one Kommune and one Sparkasse or SME; mail/M365
  plus DATEV or a DMS; customer IT runs production at reference class S.

The Flow items of "M3 now" follow in this repository. Items owned by other
modules are filed as proposals in `docs/upstream/`.
