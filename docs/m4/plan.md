# M4 — providers and integration: plan

The scope comes from the spec (part 1, milestone table: "M4 Anbieter und
Integration") and from review-panel roadmap items 11 to 18
(`docs/m3/review-panel.md`). The client decided on 2026-11-18 that Flow is an
add-on of the papaia platform, deeply integrated with it: platform services
are used, not adapted (ADR 0074).

Acceptance of M4 (spec):

- R1 to R8, A1 to A12 and X1 run in the demo installation;
- the independent-build test of AR-35 passes.

Status values:

- **done**: tested, committed;
- **open**: not started;
- **external**: needs someone outside this repository (named).

## Work packages

| WP | Content | Source | Status |
|---|---|---|---|
| WP1 | papaia add-on bundle: manifest, hardened compose, actions `idp-setup`/`doctor`, nginx and LibreChat integration, map entry, smoke test | ADR 0074; roadmap 12 (production profile, hardening) | done (`make addon-smoke`) |
| WP2 | MCP runtime `mcp@1` in the worker. The `allow` check runs before every call (ADR 0072 condition). The knowledge lookup runs at runtime. | roadmap 14, 6; AR-58 | done (ADR 0075); mail and Microsoft 365 through MCP servers once they exist as servers; connection templates open |
| WP3 | Shipped providers to product quality, each passing the conformance suite. The R4 list is `schedule`, `webhook`, `mail`, `sql`, `files`, `soap`, `docs`, `http`, `mqtt`, `modbus`; `files` and `schedule` already exist. | R4, AR-51, FA-36, OS-91 | done: all ten R4 providers shipped, each passing the conformance levels that apply (`core`; `pull` for `mail` and `modbus`; `stream` for `mqtt`), each with dev profile `flow-<id>`. `modbus` (polled registers, writes only inside approved ranges), `mqtt` (stream bridge, `publish`), `mail` IMAP inbox and `move`, `webhook` profiles `oidc` (papaia Studio's gateway egress) and `mtls`, claim-check above the envelope up to GW-04, connections and secrets of triggers by poll reference or lease (ADR 0089), `sql` `verify-full` through a forward (ADR 0090). Decided not to ship now: `sql` dialects other than PostgreSQL (ADR 0090). Open: demonstrations in the running dev stack (FA-36) not run |
| WP4 | `papaia-flow-sdk` (decorator API, schema from type annotations, subscriptions with lease, buffer, compaction), provider template `flow provider init`, handbook | AR-35, OP-107 | done (ADR 0079, ADR 0080): SDK extracted from the shipped providers with `flow-provider-test`; template passes `core` and `pull` unchanged; `sql` and `docs` export rows as artifact pages for `batch@1`. Then (ADR 0100 to 0102): maintenance change with the image signature checked against the registered publisher (SE-96 a, T-70); add-on providers on a network Flow owns, checked by `flow-doctor` (OP-108); lean package `papaia-flow-contract-core`, SDK wheels build and install offline without the Flow side (B-02 for the provider build); German handbook; the artifact checks of ADR 0080 are covered (execution binding, 24 h expiry, ADR 0096). Open: comparison of the declared with the running image digest (OP-102, core), drain and two builds side by side (OP-101, B-11), core running `flow-provider-networks` and `retired` on removal of an add-on (OP-108, B-22), offline package assembly (OP-64), independent-build test (WP13) |
| WP5 | Step types `batch`, state store, operating calendar | AR-11, A3, A4, A9 | partly done: state store and lookup tables (ADR 0076, A3); operating calendar, approval tasks and escalation (ADR 0077, A4); the approval runtime of FA-07 was missing and is built with it; `batch` (FA-33, A9) in chunk runs (ADR 0078); throughput at the full GW-16 amount to be measured in WP10 |
| WP6 | Observability: `/metrics`, OpenTelemetry, SLO rules; SIEM over syslog/TLS and HTTPS with a versioned schema | roadmap 11 | done (ADR 0081, 0082, 0098): shipped providers scraped on their one network; SIEM route in the bundle through the channel `siem` of flow-egress (`flow-siem-out`, targets only from the operator's setting, TLS end to end); OTLP wired in every process and provider, off by default, no collector in the bundle (CORE-P02 item 3). Open: back-channel trace, OP-115, B-21 one-hour run, spans leaving the bundle (needs the core's collector), alert routing (CORE-P02 item 2), flow-egress not scraped |
| WP7 | `find_workflows` v2 with a contract shared with Studio's `find_apps`; static map entry (done in WP1) | roadmap 13 | done (ADR 0091; Studio side proposed as STUDIO-P03) |
| WP8 | Release gate for language-model steps: lock-file pins for prompt, route and test set; suite model-route policy; budgets | roadmap 15 | done (ADR 0083, ADR 0084); add-on wiring of the gateway open (SUITE-P04) |
| WP9 | Federated governance: signed event outbox, Manager verifier (proposal), one deputy record | roadmap 17 | partly done: event format `papaia.governance.event/v1` (`docs/federation/governance-events-v1.md`), signed outbox with the directory transport and offline verification (ADR 0085); one deputy record, 90 days, renewable, in Flow (ADR 0086); Manager verifier as MANAGER-P01 with patch, Studio 90 days as STUDIO-P04 step 1 with patch. Delivery path and key in the bundle (ADR 0099): outbox on in both stacks, required `PAPAIA_FLOW_INSTALLATION_ID`, volume `${PAPAIA_PROJECT}-papaia-flow-federation`, action `federation-key` without network or secret. Open: HTTPS and syslog transport of the events (the SIEM channel of ADR 0098 can carry it once the Manager has an endpoint); the Manager mounting the volume (MANAGER-P01); Studio federating its trail and naming a deputy once for the suite (STUDIO-P04 step 2) |
| WP10 | Data-subject rights across the suite (DS-09): access, erasure, restriction for runs, evidence and the governance chain | roadmap 18 | partly done: requests of the data protection officer (access export, erasure of runs re-applied after a restore, restriction), evidence pseudonymised on request, chain kept under Art. 17 (3) (ADR 0087); retention purge of run data (ADR 0088); referenced artifacts erased with the run data of their events and runs, 24-hour hold for events without a run (ADR 0097). Open: retention and erasure of event envelopes (`flow_providers.events`, ADR 0097); erasure by destroyed run keys (DS-02, OP-110); suite intake and federated chain rule (SUITE-P03); throughput of `batch` at the full GW-16 amount not measured |
| WP11 | Suite integration: LibreChat (WP1 fragment plus `caller` runs from chat, A11/R5), Studio (R4 approval from Studio, inbox proposal STUDIO-P01) | spec M4 | done within Flow: caller section then declared service (A11) and typed chat tools per exposed deployment (FA-11), ADR 0092. R4 starts from Studio through the start API as the person (`manual@1` with the form as input schema), not through Studio's app egress: only then the person is the starter, and T-26 (the starter cannot approve) holds; the `oidc` webhook profile (ADR 0090) stays for app-to-workflow events. Open outside Flow: shared inbox STUDIO-P01 |
| WP12 | Demo installation: R1–R8, A1–A12, X1 (OPC UA example outside the delivery package, R13) | spec M4 acceptance | partly done: templates of all 21 cases with regression files and replay (`flow workflow test --regression`, `GET /templates`; ADR 0093); trigger filter evaluated; review of a checked pass (ADR 0094); signals from provider events, forms and the API (ADR 0095); input artifacts for provider steps and `mail/attachment@1` (ADR 0096). Open: demos against the dev stack (FA-36); spec changes 35–37 to decide. Referenced artifacts are erased with their run data (WP10, ADR 0097) |
| WP13 | Independent-build test | AR-35 | external: a developer outside the core team |

Done earlier and not repeated here:

- roadmap 16 (ADR 0073);
- `person_id` (ADR 0069);
- the M3 review-panel items 1 to 10.

## Order

1. WP1. Deep integration is the client's priority.
2. WP2. It unlocks the knowledge lookup, mail and Microsoft 365 through MCP,
   and A1.
3. WP5 and WP3 (`webhook`, `http`, `sql`, `mail`, `docs`, `soap`, then `mqtt`
   and `modbus` with simulators). Each new library is checked under the
   dependency policy first.
4. WP4. The SDK is extracted from the shipped providers, not written ahead
   of them.
5. WP6, WP7, WP8, WP9, WP10.
6. WP11 and WP12.

## Hand-overs to other modules

The rule for these, from the client on 2026-11-18: an issue is filed in a
module only when its fit is certain. Everything else stays a proposal under
`docs/upstream/`. Issues are written for that module's maintainers and
contain no internal notes.
