# Change proposals for other papAIa modules

Changes needed in other repositories (Core profile `flow`, knowledge map
KM-01 to KM-15) are not made there (ENTSCHEIDUNGEN B9). Each proposal lives here
as a written proposal plus a patch file that applies to the named commit of the
target repository. All proposals in one file: [proposals.md](proposals.md).

## papaia core and the suite

| Proposal | Title | Target | Status | Patch |
|---|---|---|---|---|
| [CORE-P01](core-p01-person-id-claim.md) | Stable `person_id` claim in the papaia realm | `papaia` @ `717dc5b` | draft, not filed | no |
| [CORE-P02](core-p02-observability-seam.md) | Observability seam for add-ons: scrape and rule fragments, alert routing, OTLP collector, log relay | `papaia` @ `717dc5b` | draft, not filed | no |
| [CORE-P03](core-p03-flow-as-service-of-the-connection-registry.md) | Flow as a service of the connection registry: client `flow-control`, service entry, network | `papaia` @ `717dc5b` (profile `connections`) | draft, not filed | no |
| [CORE-P04](core-p04-platform-security-profile.md) | One platform-wide security profile `PAPAIA_SECURITY_PROFILE` (`standard`, `kritis`) passed to every add-on | `papaia` @ `717dc5b` | draft, not filed | no |
| [CORE-P05](core-p05-model-gateway-over-tls.md) | The model gateway over TLS (local CA, mutual TLS) under `kritis`, with the `https` address and CA handed to the add-ons | `papaia` @ `fbdb54e` | draft, not filed | no |
| [CORE-P06](core-p06-flow-section-in-the-add-on-manifest.md) | A `flow:` section in the add-on manifest: events and actions an add-on offers to Flow | `papaia` @ `fbdb54e` | applied on a local branch, not pushed | yes |
| [CORE-P07](core-p07-manifests-of-installed-add-ons.md) | A directory of the manifests of installed add-ons, and a way in for their events | `papaia` @ `ac0a76c` | applied on a local branch, not pushed | yes |
| [CORE-P08](core-p08-approved-callers-in-the-catalog.md) | Approved callers of an entry (`azp`) in the platform catalog, and the pairing `flow-engine` → `mcp-qdrant` | `papaia` @ `830e6e5` | draft, not filed | no |
| [ADDONS-P01](addons-p01-document-archive-events.md) | The document archive declares `document.added` and a read action | `papaia-addons` @ `d506a84` | applied on a local branch, not pushed | yes |
| [SUITE-P01](suite-p01-security-policy.md) | One security policy and one reporting path | all suite repositories | draft, not filed | no |
| [ASSIST-P01](assist-p01-gate-bindings.md) | Gate bindings persisted and tied to the Flow run | `papaia-assist` @ `33f2cd7` | draft, not filed | no |
| [STUDIO-P01](studio-p01-shared-inbox-and-connector-auth.md) | Shared task inbox; no passthrough on Flow paths | `papaia-studio` @ `6156ed9` | draft, not filed | no |
| [STUDIO-P02](studio-p02-works-council-feed-from-modules.md) | Works-council feed takes items from other modules | `papaia-studio` @ `6156ed9` | draft, not filed | no |
| [STUDIO-P03](studio-p03-shared-find-contract.md) | `find_apps` names the shared find contract `papaia.find/1` | `papaia-studio` @ `6156ed9` | draft, not filed | inline |
| [SUITE-P02](suite-p02-purpose-vocabulary.md) | One purpose vocabulary for the suite | `papaia-manager` and modules | draft, not filed | no |
| [MANAGER-P01](manager-p01-governance-verifier.md) | Verifier of the federated governance events | `papaia-manager` @ `a7f7c56` | draft, not filed | yes |
| [MANAGER-P02](manager-p02-flow-link-at-install.md) | Confirm the Flow link of an add-on in the install dialog | `papaia-manager` @ `8853567` | draft, not filed | no |
| [STUDIO-P04](studio-p04-one-deputy-record.md) | One deputy record for the suite, 90 days | `papaia-studio` @ `47ccf85` | draft, not filed | step 1 yes |
| [SUITE-P03](suite-p03-data-subject-requests.md) | Data-subject requests across the suite: one intake, one module contract, one export envelope | `papaia-studio`, `papaia-manager` and modules | draft, not filed | no |
| [SUITE-P04](suite-p04-model-catalogue-and-service-keys.md) | Model catalogue for modules and a gateway key per module | `papaia` @ `717dc5b`, `papaia-studio` @ `6156ed9` | draft, not filed | no |
| [CORE-P09](core-p09-source-of-core-events.md) | The CloudEvents source of events a core profile sends to Flow | `papaia` @ `1ccc59a` | draft, not filed | no |

## Knowledge map

Recut on 2026-11-18 after the review panel decisions C2 to C4
(`docs/m3/review-panel.md`). File in order KM-P01, KM-P02, then the rest;
each file names its dependencies.

| Proposal | Title | Target | Status | Patch |
|---|---|---|---|---|
| [KM-P01](km-p01-token-profile.md) | Token profile: one audience, mandatory client allowlist | `papaia-knowledge-map` @ `f62ec8c` | draft, not filed | yes |
| [KM-P02](km-p02-callers-docs-and-adr.md) | README and ADR: persons and per-workflow service principals | `papaia-knowledge-map` @ `f62ec8c` | draft, not filed | yes |
| [KM-P03](km-p03-allowlist-from-addon-manifests.md) | Client allowlist rendered from add-on manifests | `papaia-knowledge-map` @ `f62ec8c` (render part in the papaia core) | draft, not filed | no |
| [KM-P04](km-p04-service-caller-type.md) | Caller type `service`: accept per-workflow principals, refuse shared accounts | `papaia-knowledge-map` @ `f62ec8c` | draft, not filed | no |
| [KM-P05](km-p05-identical-trimming-for-service.md) | Identical trimming for service callers; `acknowledge` acts as `hidden` | `papaia-knowledge-map` @ `f62ec8c` | draft, not filed | no |
| [KM-P06](km-p06-refuse-broad-roles.md) | Refuse service callers with broad roles; blocking manager finding | `papaia-knowledge-map` @ `f62ec8c` (finding in papaia-manager) | draft, not filed | no |
| [KM-P07](km-p07-provenance-and-owner-approval.md) | Provenance in answers to service callers; roles only with owner approval | `papaia-knowledge-map` @ `f62ec8c` (approval check in papaia-manager) | draft, not filed | no |
| [KM-P08](km-p08-caller-type-in-telemetry.md) | Caller type in telemetry and refinement | `papaia-knowledge-map` @ `f62ec8c` | draft, not filed | no |
| [KM-P09](km-p09-rate-limit-per-caller.md) | Rate limit per caller | `papaia-knowledge-map` @ `f62ec8c` | draft, not filed | no |
| [KM-P10](km-p10-delegating-workflow-entry.md) | Delegating workflow entry and the `find_workflows` contract | `papaia-knowledge-map` @ `f62ec8c` | draft, not filed | no |
| [KM-P11](km-p11-contract-and-evaluation-tests.md) | Contract and evaluation tests for service callers and the delegating entry | `papaia-knowledge-map` @ `f62ec8c` | draft, not filed | no |
| [KM-P12](km-p12-entry-text-limits.md) | Entry text is author text: bounded and marked as data | `papaia-knowledge-map` @ `f62ec8c` | draft, not filed | no |

Proposals without a patch get one when the map maintainers agree on the
design. Patches apply with `git apply` to `f62ec8c`, each alone and both
together.

| Requirement | Proposal |
|---|---|
| KM-01 | KM-P02 (documentation), KM-P04 (tests) |
| KM-02 | KM-P08 |
| KM-03 | KM-P03, map side in KM-P01 |
| KM-04 | KM-P05 |
| KM-05 | KM-P06 |
| KM-06 | KM-P09 |
| KM-11 | KM-P10 (reframed) |
| KM-13 | KM-P11 |
| KM-14 | KM-P07 |
| KM-15 | KM-P12 (reframed) |
| Panel finding 3, roadmap item 2 | KM-P01 |
| Panel findings 9 and 12 | KM-P02 |

### Withdrawn and deferred

C2 replaces per-workflow map entries with one static entry that delegates to
Flow's live `find_workflows`. The map therefore fetches nothing from Flow:
there is no provider interface, no fetched entry and no expiry of fetched
entries. ADR 0017 is superseded, and AR-23, SE-84 and GW-61 to GW-63 are
dropped with it. OP-112 and B-28 test the same fetch path and lose their
subject too; the panel does not list them. C4 keeps runs from calling
`report_outcome` in M3 and M4.

| Requirement | Status | Reason |
|---|---|---|
| KM-07 | withdrawn (C2) | No provider interface: the map does not fetch entries from add-ons. |
| KM-08 | withdrawn (C2) | No fetched entries, so no constraints on them. |
| KM-09 | withdrawn (C2) | No fetched entries, so no origin, hash or expiry of them; withdrawn workflows vanish from `find_workflows` in Flow. |
| KM-10 | withdrawn (C2) | Only the rendered path remains; `mapstore/loader.py` `parse_source` already serves map load and admin probe (`service.py:350`). |
| KM-12 | deferred (C4) | No `report_outcome` from runs in M3 or M4. |
