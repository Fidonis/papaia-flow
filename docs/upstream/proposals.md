# Proposals to other papaia modules

All change proposals of papaia Flow for other modules in one file, in the
order of [README.md](README.md). None is filed; the single files and their
patches stay the source. Regenerate this file when a proposal changes.

## Contents

- [CORE-P01: Stable person_id claim in the papaia realm](#core-p01-stable-personid-claim-in-the-papaia-realm)
- [CORE-P02: Observability seam for add-ons](#core-p02-observability-seam-for-add-ons)
- [CORE-P03: Flow as a service of the connection registry](#core-p03-flow-as-a-service-of-the-connection-registry)
- [CORE-P04: One platform-wide security profile](#core-p04-one-platform-wide-security-profile)
- [CORE-P05: The model gateway over TLS under the profile kritis](#core-p05-the-model-gateway-over-tls-under-the-profile-kritis)
- [CORE-P06: A `flow:` section in the add-on manifest](#core-p06-a-flow-section-in-the-add-on-manifest)
- [CORE-P07: A directory of the manifests of installed add-ons, and a way in for their events](#core-p07-a-directory-of-the-manifests-of-installed-add-ons-and-a-way-in-for-their-events)
- [CORE-P08: Approved callers of an entry in the platform catalog](#core-p08-approved-callers-of-an-entry-in-the-platform-catalog)
- [ADDONS-P01: The document archive declares `document.added` and a read action](#addons-p01-the-document-archive-declares-documentadded-and-a-read-action)
- [SUITE-P01: One security policy and one reporting path for the suite](#suite-p01-one-security-policy-and-one-reporting-path-for-the-suite)
- [ASSIST-P01: Gate bindings persisted and tied to the Flow run](#assist-p01-gate-bindings-persisted-and-tied-to-the-flow-run)
- [STUDIO-P01: Shared task inbox and no passthrough on Flow paths](#studio-p01-shared-task-inbox-and-no-passthrough-on-flow-paths)
- [STUDIO-P02: Works-council feed takes items from other modules](#studio-p02-works-council-feed-takes-items-from-other-modules)
- [STUDIO-P03: `find_apps` names the shared find contract](#studio-p03-findapps-names-the-shared-find-contract)
- [SUITE-P02: One purpose vocabulary for the suite](#suite-p02-one-purpose-vocabulary-for-the-suite)
- [MANAGER-P01: Verifier of the federated governance events](#manager-p01-verifier-of-the-federated-governance-events)
- [MANAGER-P02: Confirm the Flow link of an add-on in the install dialog](#manager-p02-confirm-the-flow-link-of-an-add-on-in-the-install-dialog)
- [STUDIO-P04: One deputy record for the suite, 90 days](#studio-p04-one-deputy-record-for-the-suite-90-days)
- [SUITE-P03: Data-subject requests across the suite](#suite-p03-data-subject-requests-across-the-suite)
- [SUITE-P04: Model catalogue for modules and a gateway key per module](#suite-p04-model-catalogue-for-modules-and-a-gateway-key-per-module)
- [CORE-P09: The CloudEvents source of events a core profile sends to Flow](#core-p09-the-cloudevents-source-of-events-a-core-profile-sends-to-flow)
- [KM-P01: Token profile: one audience, mandatory client allowlist](#km-p01-token-profile-one-audience-mandatory-client-allowlist)
- [KM-P02: README and ADR: persons and per-workflow service principals](#km-p02-readme-and-adr-persons-and-per-workflow-service-principals)
- [KM-P03: Client allowlist rendered from add-on manifests](#km-p03-client-allowlist-rendered-from-add-on-manifests)
- [KM-P04: Caller type `service`: accept per-workflow principals, refuse shared accounts](#km-p04-caller-type-service-accept-per-workflow-principals-refuse-shared-accounts)
- [KM-P05: Identical trimming for service callers; `acknowledge` acts as `hidden`](#km-p05-identical-trimming-for-service-callers-acknowledge-acts-as-hidden)
- [KM-P06: Refuse service callers with broad roles; blocking manager finding](#km-p06-refuse-service-callers-with-broad-roles-blocking-manager-finding)
- [KM-P07: Provenance in answers to service callers; roles only with owner approval](#km-p07-provenance-in-answers-to-service-callers-roles-only-with-owner-approval)
- [KM-P08: Caller type in telemetry and refinement](#km-p08-caller-type-in-telemetry-and-refinement)
- [KM-P09: Rate limit per caller](#km-p09-rate-limit-per-caller)
- [KM-P10: Delegating workflow entry and the `find_workflows` contract](#km-p10-delegating-workflow-entry-and-the-findworkflows-contract)
- [KM-P11: Contract and evaluation tests for service callers and the delegating entry](#km-p11-contract-and-evaluation-tests-for-service-callers-and-the-delegating-entry)
- [KM-P12: Entry text is author text: bounded and marked as data](#km-p12-entry-text-is-author-text-bounded-and-marked-as-data)

---

## CORE-P01: Stable person_id claim in the papaia realm

| | |
|---|---|
| Target | `papaia` (core) at `717dc5b` |
| Status | draft, not filed |
| IDs | Review panel roadmap item 9, decisions C1 and C6; ADR 0069; SE-12 b |
| Dependencies | None. Studio, Manager and Assist build on it. |
| Patch | follows when the core maintainers agree on the design |

### Problem

- `src/infra/keycloak/realm-import/papaia-realm.json.template` declares no
  user attribute `person_id`, no user profile entry and no mapper. The suite
  clients (`librechat`, `oauth2-proxy`, `papaia-manager` and the others)
  issue tokens without a stable person identifier.
- The modules identify persons by different claims: the user id, the user
  name or the e-mail address. User name and e-mail address change. A
  suite-wide audit trail (C1), the shared inbox and the deputy record (C6)
  need one claim that every module reads the same way.
- `src/infra/keycloak/bootstrap.sh` only creates missing clients in an
  existing realm. A change to the template does not reach installed realms.

### Proposal

Decision of the client (2026-11-18, Flow ADR 0069): `person_id` is the
Keycloak user id.

1. **Client scope.** Add a default client scope `person-id` with one
   `oidc-usermodel-property-mapper` (property `id`, claim `person_id`, in
   access, ID and userinfo tokens).
2. **Assignment.** Assign the scope as default to every suite client that
   signs persons in. Never assign it to a client with a service account:
   Flow refuses a token that carries `person_id` and `client_id`.
3. **No attribute.** No user attribute `person_id` and no other mapper of
   that claim. An attribute could be edited.
4. **Existing realms.** `bootstrap.sh` applies items 1 and 2 to an existing
   realm, idempotently.
5. **Migrations.** A realm migration keeps the user ids (export and import
   with users). Otherwise every person gets a new `person_id`.

### Acceptance criteria (tests)

- A fresh import: a person token of `librechat` and of `papaia-manager`
  carries `person_id` equal to `sub`. A service account token has no
  `person_id`.
- A re-run of `bootstrap.sh` against an installed realm adds the scope
  once, and a second run changes nothing.
- `flow-doctor --realm` of papaia Flow reports no `person_id` error against
  the realm.

### Security impact

Flow and the other modules separate duties by `person_id`. The user id
cannot be changed by anyone. A second account of the same person is not
detected; the client accepted this (Flow ADR 0069, "Accepted risk").

Source: [core-p01-person-id-claim.md](core-p01-person-id-claim.md)

---

## CORE-P02: Observability seam for add-ons

| | |
|---|---|
| Target | `papaia` (core) at `717dc5b` |
| Status | draft, not filed |
| IDs | Review panel roadmap item 11; Flow ADR 0081, ADR 0082, ADR 0098, ADR 0099; OP-27, OP-29, OP-73, OP-76 |
| Dependencies | None |
| Patch | follows when the core maintainers agree on the design |

### Problem

- The core runs one Prometheus, `litellm-prometheus`, in the compose file of
  the model gateway. Its configuration `prometheus.yml` next to that file is
  fixed to the model gateway. An add-on cannot contribute a scrape job or a
  rule file.
- Nothing in the core routes an alert to a person: there is no Alertmanager
  and no mail or chat route.
- There is no OpenTelemetry collector. Studio sends OTLP/HTTP logs to an
  endpoint the operator brings; Flow sends spans the same way. Neither has a
  target inside the platform.
- There is no shared log transport. Studio and Flow each write RFC 5424 over
  TLS on their own. An add-on whose control process has no route out (Flow,
  ADR 0055) needs its own exit for an outside SIEM.
- So Flow runs a Prometheus of its own (`flow-prometheus`, same pin and
  settings as the core's), and its SIEM export leaves through a channel of
  its own egress proxy (ADR 0098). Its spans have no target in the bundle.

### Proposal

1. **Scrape and rule fragments from add-on manifests.** An add-on declares
   `observability.metrics` in `papaia-app.yaml`:
   - the scrape jobs (service, port, token file);
   - the path of a rule file.

   The core renders the jobs and rules into its Prometheus. The core's
   Prometheus joins only the metrics networks the add-on names: one per
   process, with nothing else on them. It reads the token files from a
   volume the add-on fills.
2. **Alert routing.** An Alertmanager in the core with one route per
   add-on, configured in the core's `.env`: mail through the core's SMTP
   settings, or a webhook. Rules keep their `runbook_url` annotation.
3. **OTLP collector.** An OpenTelemetry collector in the core:
   - It accepts OTLP/HTTP over TLS on an internal network per add-on.
   - It exports to the operator's backend.
   - It is off unless the operator configures that export, matching OP-29.
4. **Log transport.** A small relay on an internal network per add-on that
   accepts RFC 5424 over TLS (RFC 5425) and forwards to the operator's SIEM.
   Add-ons then need no outbound route of their own. The relay keeps no
   copy.

### What Flow has ready (ADR 0098, ADR 0099)

The Flow side of each item is wired, so the core only has to attach:

| Item | Flow side, in the add-on bundle | What the core has to bring |
|---|---|---|
| 1 Scrape | one internal network per process (`flow-m-control`, `flow-m-api`, `flow-m-ingress`, `flow-m-worker`, `flow-m-poller`) and the provider networks (`flow-p-files`, `flow-p-schedule`); `/metrics` on port 9464; one token per target in the `prometheus` directory of the volume `flow-pki` (`metrics-<process>.token`, `metrics-provider-<id>.token`); jobs and bounds in `integration/papaia-flow/prometheus/prometheus.yml`, rules in `flow-slo.rules.yml` | a manifest key for scrape jobs and a rule file; joining add-on networks by name (today compose names them `papaia-flow_flow-m-*`; fixed names would follow with the key); a read-only mount of the token directory; scrape jobs of a provider without redirects and with sample and size limits |
| 2 Alerts | every alert has `severity`, `summary` and `runbook_url` | Alertmanager and one route per add-on |
| 3 OTLP | every process and shipped provider reads `FLOW_OTEL_EXPORTER_OTLP_ENDPOINT` (`PAPAIA_FLOW_OTLP_ENDPOINT`, empty = off) and `FLOW_OTEL_EXPORTER_OTLP_CERTIFICATE` (`PAPAIA_FLOW_OTLP_CA`, a file under `/certs` = `$PAPAIA_CONFIG_DIR/certs`); OTLP/HTTP JSON to `<endpoint>/v1/traces`, TLS 1.2 or later, no proxy, no redirect | a collector that accepts OTLP/HTTP over TLS on the networks of item 1 (one name for all, e.g. `otel-collector:4318`), a certificate from a CA in `$PAPAIA_CONFIG_DIR/certs`, export to the operator's backend, off by default |
| 4 Logs | `FLOW_SIEM_TARGET` takes `tcp+tls://` and `https://`; today it goes out through the channel `siem` of flow-egress over `flow-siem-out` | a relay on an internal network that flow-control may join; then `PAPAIA_FLOW_SIEM_TARGET` points to the relay and the channel stays unused |

The federated governance events (`papaia.governance.event/v1`) are not part
of this proposal: they go to the Manager through the volume
`${PAPAIA_PROJECT}-papaia-flow-federation` (MANAGER-P01, ADR 0099).

### Effect on Flow

With 1 and 2, Flow drops `flow-prometheus` and ships only its scrape jobs
and `flow-slo.rules.yml`. With 3, `PAPAIA_FLOW_OTLP_ENDPOINT` points to the
collector and spans leave the bundle; without it they stay off. With 4,
`FLOW_SIEM_TARGET` points to the relay, and flow-control's channel through
flow-egress (ADR 0098) can go.

Source: [core-p02-observability-seam.md](core-p02-observability-seam.md)

---

## CORE-P03: Flow as a service of the connection registry

| | |
|---|---|
| Target | `papaia` (core) at `717dc5b` with the profile `connections` of papaia ADR 0012 (proposed) |
| Status | draft, not filed |
| Names | written against `717dc5b`; since core 1.10.0 the registry is `papaia-connect` (profile and service `connect`, `CONNECT_SERVICE_CLIENTS`, attachable as `connect` from generation 9, papaia ADR 0021) and Flow's variables are `PAPAIA_FLOW_CONNECT_*`; the text below keeps the names of `717dc5b` |
| IDs | SE-25, T-23; Flow ADR 0108 |
| Dependencies | papaia ADR 0012 accepted; CORE-P01 (`person_id` is the Keycloak user id) |
| Patch | no |

## Problem

- Flow can read the values of a connection from the connection registry of
  the core (Flow ADR 0108). It asks with a client-credentials token of the
  client `flow-control` and the service name `flow`.
- The realm template of the core declares no client `flow-control` with a
  service account. The registry's `CONNECTIONS_SERVICE_CLIENTS` is empty in
  the core, so the registry refuses every call of Flow.
- The registry is on `papaia-net` (`http://connections:8080`); the add-on
  contract has no entry that lets Flow's `flow-control` attach to it.

## Proposal

1. **Client.** When the add-on `papaia-flow` and the profile `connections` are
   both installed, the core creates a confidential client `flow-control` with
   a service account, client-credentials grant only, no other flow, no realm
   or client roles, and no `person-id` scope (ADR 0069: a service token never
   carries `person_id`). Its secret goes into the add-on's `.env` as
   `PAPAIA_FLOW_CONNECTIONS_CLIENT_SECRET`, generated once.
2. **Service entry.** The same installation adds `flow-control=flow` to
   `CONNECTIONS_SERVICE_CLIENTS`.
3. **Network.** flow-control never joins a shared network (Flow ADR 0055);
   it reaches Keycloak through a link container of the add-on. A second link
   container to `connections:8080` needs the registry attachable from the
   add-on (`networks.attach: [connections]`), and attaching to a profile that
   is not installed must be a no-op in the core. The core sets
   `PAPAIA_FLOW_CONNECTIONS_URL` to the address of that link when the
   profile is installed.
4. **Nothing without the profile.** Without `connections` none of the above
   happens and Flow keeps its built-in store only.

## Acceptance criteria (tests)

- With both installed, a client-credentials token of `flow-control` is
  accepted by `POST /api/v1/use` as service `flow`; a person token is not.
- A token of `flow-control` carries no `person_id`.
- Without the profile `connections`, the realm has no client `flow-control`
  and the Flow add-on `.env` has an empty `PAPAIA_FLOW_CONNECTIONS_URL`.

## Security impact

The registry trusts the service to name the person. Flow names only a person
who created the connection version in force or approved it as data owner
(Flow ADR 0108). The client secret of `flow-control` opens every account whose
owner allowed the service `flow`; it is kept like the other secrets of the
add-on and rotated with them.

Source: [core-p03-flow-as-service-of-the-connection-registry.md](core-p03-flow-as-service-of-the-connection-registry.md)

---

## CORE-P04: One platform-wide security profile

| | |
|---|---|
| Target | `papaia` (core) at `717dc5b` |
| Status | draft, not filed |
| IDs | Flow ADR 0110 |
| Dependencies | none |
| Patch | no |

## Problem

- Flow knows the security profiles `standard` and `kritis` (Flow ADR 0110).
  Under `kritis` every Flow process refuses to start while a setting weakens
  transport security, verification or isolation.
- The add-on takes the profile from `PAPAIA_SECURITY_PROFILE`
  (`${PAPAIA_SECURITY_PROFILE:-standard}`), so one switch can harden every
  module of an installation. The core neither declares nor passes this
  variable; today an operator has to set it in the add-on's own `.env`.

## Proposal

1. **Variable.** The core declares `PAPAIA_SECURITY_PROFILE` in its
   `.env.example` with the values `standard` (default) and `kritis` and
   refuses any other value in `papaia-ctl`.
2. **Hand-over.** `papaia-ctl addon install` and every later run of an
   add-on pass the core's value into the add-on's environment, so the add-on
   cannot fall back to `standard` while the core runs `kritis`.
3. **Own services.** The core applies the same meaning to its own services
   (for example no plain-HTTP registry, mutual TLS between services); which
   settings that refuses is the core's own decision.
4. **Nothing changes under `standard`.**

Source: [core-p04-platform-security-profile.md](core-p04-platform-security-profile.md)

---

# CORE-P05: The model gateway over TLS under the profile kritis

| | |
|---|---|
| Target | `papaia` (core) at `fbdb54e` |
| Status | draft, not filed |
| IDs | Flow ADR 0111, Flow ADR 0110 |
| Dependencies | CORE-P04 |
| Patch | no |

## Problem

- The core's services reach the model gateway as plain HTTP on the internal
  network (`http://<gateway>:4000/v1`). Prompts, retrieved documents and run
  data cross that network unencrypted.
- Under `kritis` Flow refuses a model gateway that is not `https` (Flow
  ADR 0110). Without a TLS address of the gateway a `kritis` installation has
  no model calls in Flow.
- The core already keeps a local CA (`${PAPAIA_CONFIG_DIR}/certs/local-ca.crt`)
  and mounts it into several services.

## Proposal

1. **TLS listener.** Under `PAPAIA_SECURITY_PROFILE=kritis` the core serves
   the gateway on the internal network over TLS, for example on port 4443,
   with a server certificate of its local CA for the gateway's service name.
   TLS 1.3 only.
2. **Mutual TLS.** The listener asks module services for a client
   certificate of the local CA and refuses callers without one. The core
   issues one certificate per module (for Flow: `flow-worker`).
3. **No plain path.** Under `kritis` the plain port is not reachable from
   the networks of the add-ons.
4. **Hand-over.** `papaia-ctl addon install` passes to the add-on:
   - `FLOW_LLM_GATEWAY_URL=https://<gateway>:4443/v1`;
   - `FLOW_LLM_GATEWAY_CA_FILE` pointing to the local CA mounted read-only;
   - `FLOW_LLM_GATEWAY_CLIENT_CERT` and `FLOW_LLM_GATEWAY_CLIENT_KEY` for the
     module's client certificate.
5. **Nothing changes under `standard`.**

## Effect on Flow

Flow reads these settings since ADR 0111 and refuses a wrong one at start.
Without this proposal an operator of a `kritis` installation has to put a
TLS proxy in front of the gateway on their own.

Source: [core-p05-model-gateway-over-tls.md](core-p05-model-gateway-over-tls.md)

---

## CORE-P06: A `flow:` section in the add-on manifest

| | |
|---|---|
| Target | `papaia` (core) at `fbdb54e` |
| Status | applied on a local branch, not pushed (`docs/flow-section-in-addon-manifest`, commit `ac0a76c`); not filed |
| IDs | Flow ADR 0115, OP-108, OP-52 |
| Dependencies | none |
| Patch | [core-p06-flow-section-in-the-add-on-manifest.patch](core-p06-flow-section-in-the-add-on-manifest.patch) (`docs/architecture.md`, section 6.2) |

## Problem

- An add-on brings an application into the platform. To use it in a
  workflow today someone writes a provider for it or wires a generic HTTP
  step by hand, and the knowledge of what the application can do lives
  outside the add-on.
- The add-on manifest `papaia-app.yaml` already says how an add-on joins
  the network, the identity provider, the chat and the ingress. It has no
  place for "these things happen here" and "these things can be asked of
  me".
- Without a declared place every module that wants to react to an
  application invents its own file, and removal of an add-on leaves
  workflows that call into nothing.

## Proposal

1. **One optional key `flow:`** in `papaia-app.yaml` (schema in the patch):
   `api: 1`, `source: urn:papaia:addon:<name>`, `events` and `actions`.
   The core does not interpret it; readers ignore unknown keys already, so
   no `addon_api` step is needed.
2. **Flow reads it** from the add-on directory, mounted read-only into
   flow-control (`FLOW_ADDON_DIR`, as for the files of ADR 0068). The
   layout it expects is `<add-on>/papaia-app.yaml` with schema files inside
   the same directory.
3. **Validation stays with Flow.** The schema of the section ships with
   papaia Flow (`link.v1.schema.json`); Flow validates the section when it
   reads the add-on directory. The applied text says that the core does not
   validate it. A check in `papaia-ctl addon check` is not part of the
   applied change and stays a proposal.
4. **`papaia-ctl addon uninstall`** should ask Flow for the workflows
   affected (`GET /api/v1/links/<name>`, field `affected_workflows`) and
   name them before it goes on. The applied text says so as an intention;
   the command was not changed. Flow suspends the link when the directory
   is gone and retires it after the grace time, whether or not the core
   asked.
5. **Network.** An add-on that sends events needs a route to Flow's
   receiver (`POST /links/<name>/events/<event>` on flow-ingress); an add-on
   with actions needs its tool server or interface reachable from the link
   bridge. Both are attachments of the existing seam 1 and are named in the
   add-on's `networks` section; nothing new in the core.

## What stays with Flow

The decision. A section is a proposal until a second person approved it in
Flow; a changed section is a new proposal while the approved one stays in
force. Secrets never appear in the manifest: the signing secret of the
receiver and the key of a `service` action are set in Flow.

## Effect on Flow

Flow implements its side since ADR 0115 and works without this proposal as
long as the add-on directory is mounted. With it the section is documented
where add-on authors look, checked at install and named at uninstall.

## The applied change

The patch is the difference of the local branch
`docs/flow-section-in-addon-manifest` against its `main`
(`git diff main...HEAD`, one commit, `docs/architecture.md` only): the key
`flow:` in the manifest reference of section 6.2 and a paragraph on what
the section means, who reads it and that nothing in it takes effect before
a second person approved it in Flow. Nothing was pushed and no pull request
exists.

## Not checked

The patch applies to `fbdb54e` (`git apply --check`). No run against a live
core; `papaia-ctl` was not changed or run.

---

## CORE-P07: A directory of the manifests of installed add-ons, and a way in for their events

| | |
|---|---|
| Target | `papaia` (core) at `ac0a76c` (branch `docs/flow-section-in-addon-manifest`, CORE-P06) |
| Status | applied on a local branch, not pushed (`feat/flow-approval-at-install`, commit `866e074`); not filed |
| IDs | Flow ADR 0115, ADR 0118, ADR 0122, OP-108 |
| Dependencies | CORE-P06 |
| Patch | [core-p07-manifests-of-installed-add-ons.patch](core-p07-manifests-of-installed-add-ons.patch) (`tools/lib/flow_link.py`, `tools/lib/cli_addon.py`, `tools/lib/cli.py`, `tools/lib/sh/addon.sh`, `tools/papaia-ctl`, `tools/tests/test_flow_link.py`, `README.md`, `docs/architecture.md`), applies with `git apply` to `ac0a76c` |

## Problem

- Flow reads the section `flow:` of an add-on from `<add-on>/papaia-app.yaml`
  (CORE-P06). The only place where the core keeps that file today is the
  directory of the add-on, next to its environment file with secrets.
  Mounting that directory into flow-control would show Flow the secrets of
  every add-on.
- The add-on of Flow therefore mounts a directory of its own
  (`PAPAIA_FLOW_ADDON_DIR`), and an operator copies each `papaia-app.yaml`
  and the schema files it names there by hand, again after every update of
  an add-on. A forgotten copy leaves an old declaration in force; a removed
  add-on stays linked until someone deletes the copy.
- The owner wants the link of an add-on approved as part of its
  installation (Flow ADR 0122), so the installer has to show what the link
  may do and pass the operator's confirmation to Flow.
- An application posts its signed events to the relay `flow-link-in` of the
  Flow add-on on the shared network. The manifest has no way to say that an
  add-on wants to reach that relay, so the operator joins networks by hand.

## Proposal

1. **`papaia-ctl addon install|start|remove|uninstall` keeps
   `$PAPAIA_CONFIG_DIR/addon-manifests/<name>/`**: the `papaia-app.yaml` of
   the installed version and the regular files below `integration/flow/` of
   the add-on, nothing else. No environment file, no key, no compose file,
   no linked file. `install` and `start` replace the copy; `remove` and
   `uninstall` delete it.
2. **Approval at install.** When the add-on has a `flow:` section and the
   add-on `papaia-flow` is installed and active, `addon install` waits (60
   seconds) until Flow shows the proposal of the installed version (`flow
   link show`), prints events and actions (identity, effect, data class,
   address) and asks for a confirmation; without a terminal only
   `--approve-flow-link` confirms. It then runs `flow link approve <name>
   --at-install --digest <declaration_digest> --addon-version <version>`
   inside the `flow-api` container (`docker exec`, found by the labels
   `de.fidonis.module=papaia-flow`, `de.fidonis.flow.role=api`) with the
   person token of the installing Flow administrator in `FLOW_TOKEN` of the
   call's environment, read from `--flow-token-file=PATH` or
   `PAPAIA_FLOW_TOKEN`. Flow answers whether it approved or why the
   declaration stays a proposal for a second person; both are printed.
   Without Flow, without a token, without a confirmation, or when Flow does
   not answer, the install completes and prints how to approve later.
3. **Modules may mount `addon-manifests` read-only.** The Flow add-on then
   sets `PAPAIA_FLOW_ADDON_DIR` to it; the manual copy goes away.
4. **`networks.join_addons: [papaia-flow]`** in a manifest lets the add-on
   reach `flow-link-in:8446` on the network of the Flow add-on; the key
   exists, only the documented use for events is new (not in the patch).

## What stays with Flow

Reading and validation of every declaration, the policy of who may approve
it (ADR 0122) and the approval by a second person of everything above it;
the receiver with signature, age and repetition checks; quarantine. The core
copies files and prints the declaration as Flow read it; it interprets
nothing of it.

## Effect on Flow

None in the code. Operators set `PAPAIA_FLOW_ADDON_DIR` to
`$PAPAIA_CONFIG_DIR/addon-manifests`. Until the proposal is accepted the
directory `integration/papaia-flow/addons` and the manual copy stay
(docs/operations/links.md).

## Checked

`cd tools && PYTHONPATH=. uv run --extra dev pytest tests/` (1228 passed, 11
skipped), `ruff check lib tests`, `shellcheck --severity=warning` and
`yamllint .` on the branch. Flow and `docker` are stand-ins in the tests; no
core installed an add-on against a running Flow, `docker exec` into
`flow-api` was not run. The manager does not pass the new flags
(MANAGER-P02).

Source: [core-p07-manifests-of-installed-add-ons.md](core-p07-manifests-of-installed-add-ons.md)

---

## CORE-P08: Approved callers of an entry in the platform catalog

| | |
|---|---|
| Target | `papaia` (core) at `830e6e5` (`releases/1.15.0`) |
| Status | draft, not filed |
| IDs | Flow ADR 0196, ADR 0136, ADR 0056; SE-93; Fidonis/papaia-flow#67 |
| Dependencies | none |
| Patch | no |

## Problem

- A step of a workflow that acts as the person on a tool server of the
  catalog needs a token for the server's audience. Flow asks for one only
  where the installation decided that `flow-engine` may obtain that audience
  (ADR 0196). That decision is the confirmed pairing `flow-engine` →
  audience, which the realm sync applies.
- Flow does not see the pairings. The catalog contract has the field for
  it, `azp` of an entry ("caller clients approved for this audience;
  rendered from approvals, never from manifests"), but the core does not
  render it yet. Without it no catalog entry is a run-token target, and the
  operator has to repeat the pairing in `FLOW_OIDC_RESOURCES`.
- No pairing `flow-engine` → `mcp-qdrant` is proposed, so a workflow cannot
  search a collection as the delegating person.

## Proposal

1. **`catalog render` writes `azp`** for every entry with an `audience`:
   the clients of the pairings with that audience that the realm sync
   counts (confirmed; a self-approved write pairing only while
   `approvals.four_eyes` is off) and assigns, sorted, at most 100 (the
   schema's limit). No entry gets `azp` from a manifest. An audience
   without such a pairing gets no `azp` (absent, not empty).
2. **The catalog follows the pairings.** `pairing approve`, `pairing
   revoke` and the realm sync render the catalog again when the set of
   counted pairings changes, so a module sees a new or revoked pairing
   without an add-on operation. The content hash of an entry changes with
   it; Flow does not bind decisions to that hash (ADR 0136 rule 4), so no
   approval in Flow is lost.
3. **With an external identity provider** no realm is synced; `azp`
   follows the confirmed pairings whose sides are both installed, as the
   allow lists of the add-on audiences do.
4. **Pairing for the knowledge base.** The bill of materials of the suite
   proposes `flow-engine` → `mcp-qdrant`, effect `r`, so that a workflow can
   search a collection as the delegating person. Writing stays out of it.

## Effect on Flow

flow-control reads `azp` of every entry that declares operations and serves
persons; where it names `flow-engine` the link of the entry becomes a target
of run tokens with the entry's audience (ADR 0196). Nothing changes in
Flow's bundle. Until the core renders `azp`, the setting
`FLOW_OIDC_RESOURCES` stays the way, and steps without a target fail with
`FLOW-LINK-NO-RUN-TOKEN` before anything is sent.

## Not checked

No core renders `azp` yet; Flow's side is tested against catalog files that
carry it.

Source: [core-p08-approved-callers-in-the-catalog.md](core-p08-approved-callers-in-the-catalog.md)

---

## ADDONS-P01: The document archive declares `document.added` and a read action

| | |
|---|---|
| Target | `papaia-addons` at `d506a84`, add-on `paperless` |
| Status | applied on a local branch, not pushed (`feat/paperless-flow-link`, `d506a84..2baddeb`, nine commits); not filed |
| IDs | Flow ADR 0115, OP-108 |
| Dependencies | CORE-P06 (documentation only; the section works without it) |
| Patch | [addons-p01-document-archive-events.patch](addons-p01-document-archive-events.patch): the change of that branch below `paperless/` and in `.github/workflows/ci.yml`, without `paperless/flow-relay/relay.py` (see "The patch") |

## Problem

A workflow that should start when a document arrives in the archive has no
trigger for it. The archive can call an address when a document was added,
and its tool server can read a document with the rights of the person, but
neither is declared anywhere a workflow could use.

## What the branch holds

1. **The declaration.** A `flow:` section in `paperless/papaia-app.yaml`:
   - the event **`document.added`** (`delivery: webhook`, `auth: hmac`,
     `format: plain`), mapped from the body to an event with the id
     `<document id>:added`, the subject `<document id>` and the data
     `document_id`, `title`, `added`; the data schema is a file of the
     add-on (`integration/flow/schemas/document-added.v1.json`); the hint
     for the data class is `personal`, because titles of documents name
     people;
   - the action **`get_document`** over the add-on's tool server
     (`via: tools`, server `paperless-mcp`, `identity: person`, audience
     `mcp-paperless`, `effect: read`, `retry: safe`,
     `data_class_max: personal`). Its input is **`id`** (an integer,
     required, nothing else): the tool server names the parameter so. In a
     workflow it is filled from the event, for example
     `id: ${trigger.data.document_id}`. It acts as the person the run acts
     for, so the archive's own rights decide what is readable.
2. **The signing relay as an optional component.** The archive's own
   webhook action sends fixed headers and cannot compute a signature over
   the body. The add-on now ships a relay for that
   (`paperless/flow-relay/relay.py`, service `paperless-flow-relay`, compose
   profile `paperless-flow-relay`, off by default): the stock Python image
   with the standard library only, no published port, unprivileged on a
   read-only file system. It takes the archive's call on the add-on network
   (the archive presents a token), keeps the three fields of the event,
   signs them with the secret of the link and posts them over TLS to the one
   configured receiver address. It does not start without address, secret
   and token. The manifest lists it as the component `flow-relay` and asks
   for `PAPERLESS_FLOW_RELAY_TARGET_URL`, `PAPERLESS_FLOW_LINK_SECRET` and
   `PAPERLESS_FLOW_RELAY_TOKEN`.
3. **The bound signature.** The relay signs what Flow's receiver checks
   since the amendments of ADR 0115: the message id, the timestamp,
   `paperless/document.added`, one line feed and the body
   (`docs/providers/links.md`, "Receive events"). A signature over id,
   timestamp and body alone is refused; add-on and event are taken from the
   path of the receiver address the relay is configured with.
4. **Tests and CI.** `paperless/flow-relay/test_relay.py` (standard library
   `unittest`), run by a new job of `.github/workflows/ci.yml`.
5. **README.** A section "papaia Flow": the approval by digest, the secret,
   the workflow of the archive that calls the relay, and that an unknown
   add-on or event is answered like a wrong signature.

In Flow these become the types `paperless/document_added@1` and
`paperless/get_document@1` once a second person approved the link.

## What the operator does

1. In Flow: approve the link (`flow link approve paperless --digest ...
   --reason ...`, the digest as `flow link show paperless` prints it) and
   set a signing secret of at least 32 random bytes, base64
   (`flow link secret paperless --from-file <file>`).
2. In the add-on: turn the profile `paperless-flow-relay` on and set the
   receiver address
   (`https://<flow receiver>/links/paperless/events/document.added`), the
   same secret and the token.
3. In the archive, under its workflows: one workflow with the trigger
   "document added" and the action "webhook" that calls the relay with the
   token and the placeholders for the document's id, title and date of
   addition in the fields `document_id` (a number), `title` and `added`.

## The patch

Regenerated from the branch with

```sh
git diff -U1 main...HEAD -- paperless .github ':!paperless/flow-relay/relay.py'
```

and the text after the second `@@` of each hunk header removed. One line of
context instead of three, the removed header texts and the left-out file
keep three lines of the full difference out of this repository, two of them
unchanged lines of the add-on and one a line of the relay that names an HTTP
header. The relay script is therefore **not in the patch**: `paperless/flow-relay/relay.py`,
510 lines, blob `d08a36f` at `2baddeb`. The branch is the source; the full
difference is `git diff main...HEAD -- paperless .github` there.

## Open

- The branch is local. Nothing was pushed and no pull request exists.
- The receiver needs a route from the add-on's network to flow-ingress
  (the relay `flow-link-in` of Flow's add-on, ADR 0118).
- The name of the tool and its input `id` were taken from the tool server
  of the add-on as the branch describes it; Flow did not call it.

## Not checked

The patch applies to `d506a84` (`git apply --check`), and applied there it
gives the files of `2baddeb` below `paperless/` and `.github/` except the
relay script. No archive and no relay were running here: neither the
webhook action, the relay nor the tool server was called, and the tests of
the relay were not run from this repository.

---

## SUITE-P01: One security policy and one reporting path for the suite

| | |
|---|---|
| Target | `papaia` @ `717dc5b`, `papaia-studio` @ `6156ed9`, `papaia-manager` @ `8853567`, `papaia-assist` @ `33f2cd7`, `papaia-knowledge-map` @ `f62ec8c` |
| Status | draft, not filed |
| IDs | Review panel roadmap item 5; OS-61, OS-62, OS-67, OS-69; P-36 to P-39 |
| Dependencies | Management names the reporting roles (`docs/operations/cra-reporting.md`) |
| Patch | follows when management has chosen the deadlines |

### Problem

Every repository has its own `SECURITY.md`. All of them use the private
advisories of the repository, and most also name `security@fidonis.de`. The
promised deadlines differ:

| Repository | Acknowledgement | First assessment | Fix critical | Exploited |
|---|---|---|---|---|
| papaia | 3 working days | 10 working days | not stated | not stated |
| papaia-manager | 3 working days | 10 working days | not stated | not stated |
| papaia-studio | 3 working days | 10 working days | 30 days (critical/high) | earlier, not quantified |
| papaia-assist | 3 working days | 7 days | 7 days | mitigation 72 h, fix 7 days |
| papaia-knowledge-map | 7 days | 14 days after acknowledgement | not stated | not stated |
| papaia-flow | 3 working days | 7 days | 7 days | mitigation 72 h, fix 7 days |

A customer runs the suite as one product. A reporter does not know which
repository a finding belongs to. Since 2026-09-11, Art. 14 of the Cyber
Resilience Act requires the manufacturer to report actively exploited
vulnerabilities within 24 hours. That needs one intake and one clock, not
six. No repository serves `security.txt` (RFC 9116), except papaia Flow
since 2026-11-18.

### Proposal

1. **One policy text.** It lives in `papaia` (core). Every other repository
   keeps a short `SECURITY.md` that links to it and adds only its own scope
   and out-of-scope list.
2. **One intake.** Reports go to `security@fidonis.de` or to the private
   advisories of any repository. The security lead moves an advisory to the
   repository it belongs to. Reports are never discussed in public issues.
3. **One set of deadlines.** Recommended: the stricter set that Flow and
   Assist already promise (P-36 to P-39):
   - acknowledgement within 3 working days;
   - first assessment within 7 days;
   - fix for critical within 7 days, high within 30 days, medium within
     90 days, low in the next release;
   - an exploited issue gets a mitigation within 72 h and a fix within
     7 days.

   Management decides the set; Studio and the map would tighten theirs.
4. **One reporting procedure** under Art. 14 CRA for all modules. The Flow
   runbook `docs/operations/cra-reporting.md` is the draft.
5. **`security.txt`** on every web-facing module (Manager, Studio, LibreChat
   front door through nginx, Flow). It names the policy and both contacts,
   and gets an `Expires` date less than a year ahead and a test that fails
   before it lapses.
6. **Safe harbour** as in papaia-studio, for all modules.

### Acceptance criteria

- Every repository's `SECURITY.md` links to the one policy and states no
  deadline of its own.
- `curl https://<host>/.well-known/security.txt` answers on every web-facing
  module of a fresh installation.
- The yearly exercise of the reporting runbook covers one finding in a
  module other than Flow.

### Security impact

One intake and one clock make the 24-hour deadline of Art. 14 reachable.
Different promises per module would make the weakest one the effective
promise of the suite.

Source: [suite-p01-security-policy.md](suite-p01-security-policy.md)

---

## ASSIST-P01: Gate bindings persisted and tied to the Flow run

| | |
|---|---|
| Target | `papaia-assist` @ `33f2cd7` |
| Status | draft, not filed |
| IDs | Review panel roadmap item 3, finding 5; AR-17; SE-93 (context assertion); T-40 |
| Dependencies | None. Must be done before `ASSIST_FLOW_PROVIDER` is turned on. |
| Patch | follows when the Assist maintainers agree on the design |

### Problem

`src/app/services/gate_provider.py` keeps the bindings of `assist/bind@1` in
memory (`GateProvider._bound`, `_used`):

- A restart loses every binding. A run that was approved in Flow can then no
  longer execute. Worse, `_used` is lost as well, so the once-only rule
  depends on the process staying up.
- With more than one replica, a binding made on one replica is unknown on
  the other.
- A binding names the action, the parameter hash, the person, the grant and
  the target. It does not name the Flow run, the step, the release (deployment
  digest) or the context assertion it was made under. `execute` therefore
  cannot check that it is called by the same run and release that made the
  binding. A binding made by one run can be executed by another run that
  knows its id.

The gate is behind a feature flag and not live, so nothing is exposed yet.

### Proposal

1. **Persist** bindings and their use in the Assist database:
   - one row per binding: `id`, `action`, `hash`, `person`, `grant`,
     `target`, `run_id`, `step_id`, `deployment_digest`, `created_at`,
     `expires_at`, `used_at`;
   - `used_at` is set in the same transaction as the call. A unique
     constraint makes a second execution impossible, also across replicas.
2. **Tie a binding to the run.** `bind` takes `run_id`, `step_id` and
   `deployment_digest` from the verified context assertion of the call (Flow
   ADR 0056), never from the parameters. `execute` refuses with
   `ASSIST-PROVIDER-BINDING` when the assertion of the execute call names
   another run or another deployment digest.
3. **Expire** a binding when the approval step in Flow can no longer
   succeed: at the latest at the step's `due` plus the escalation period,
   and at most 30 days.
4. **Turn the flag on only after** the conformance level `context` of Flow's
   provider suite passes against the gate (`enforce` mode, ADR 0056
   amendment).

### Acceptance criteria

- A binding survives a restart of Assist and executes once.
- Two replicas executing the same binding at the same time: one succeeds,
  the other gets `ASSIST-PROVIDER-USED`.
- An execute call with the assertion of another run or another deployment
  digest is refused and sends nothing.
- `flow-providers conformance --level context` passes against the gate.

### Security impact

The approval in Flow covers one run of one release. Without the tie to run
and digest, the gate would execute approved parameters for a run that was
never approved.

Source: [assist-p01-gate-bindings.md](assist-p01-gate-bindings.md)

---

## STUDIO-P01: Shared task inbox and no passthrough on Flow paths

| | |
|---|---|
| Target | `papaia-studio` @ `6156ed9` |
| Status | draft, not filed |
| IDs | Review panel roadmap items 2 and 8, finding 4, decision C6; Flow ADR 0071; T-19 |
| Dependencies | Part 1 needs CORE-P01 (`person_id`). Part 2 has none. |
| Patch | follows when the Studio maintainers agree on the design |

### Part 1: Studio lists Flow's task items

#### Problem

Decision C6 makes Studio the home of the shared task inbox. Studio's review
queue (`apps/console/src/features/reviews/ReviewQueuePage.tsx`) lists only
Studio's own reviews. Flow now offers its items as `papaia.task-item/1` at
`GET /api/v1/me/tasks` (Flow ADR 0071).

#### Proposal

1. The inbox fetches `GET /api/v1/me/tasks` from Flow:
   - with the person's token, exchanged for Flow's audience (RFC 8693);
   - when the inbox opens, then at most once a minute.

   It merges the items with Studio's own, ordered by `due_at`, then
   `created_at`.
2. An item shows `title` in the user's language, `subject`, `folder`,
   `due_at` and the product (`source`). The link opens `href` relative to
   Flow's console URL.
3. **No decision in Studio.**
   - Studio shows no approve or reject button for an item with
     `decide.one_click: false`.
   - It does not cache item contents beyond the session.
   - It sends no run data back to Flow.
4. If Flow is unreachable, the inbox shows Studio's items and the note "Flow
   ist gerade nicht erreichbar". It does not show an empty Flow list.
5. Studio offers its own items in the same format, so Flow or Manager can
   list them in turn.

#### Acceptance criteria

- A person with an open Flow release slot sees it in Studio's inbox. After
  the decision in Flow it is gone at the next refresh.
- The author of a Flow release never sees a slot of it in Studio. The list
  comes from Flow, so this is a contract test against Flow's answer.
- No Flow item has an action button in Studio.

### Part 2: No `legacy_passthrough` on Flow paths

#### Problem

`deploy/config-examples/connectors.yaml:17` still offers
`auth_mode: legacy_passthrough`. It is flagged and forbidden from class
`personal` up. With passthrough, the person's token goes to the MCP server
unchanged, including its audience. A connector that reaches Flow's MCP
surface this way would hand Flow a token minted for Studio, and Flow would
have to accept a foreign audience.

#### Proposal

- A connector whose `url` points at Flow's MCP surface (`/mcp/use`,
  `/mcp/admin`) must use `token_exchange` to Flow's audience.
- The config-as-code check refuses `legacy_passthrough` for it, whatever the
  data class (`deploy/tests/test_config_as_code.py`).
- Flow keeps refusing tokens whose audience is not `flow` (unchanged).

#### Acceptance criteria

- A connector document with a Flow URL and `legacy_passthrough` fails the
  config-as-code check.

### Security impact

- Part 1: the separation of duties and the redaction stay with Flow. Studio
  shows only references.
- Part 2: no token for another audience reaches Flow.

Source: [studio-p01-shared-inbox-and-connector-auth.md](studio-p01-shared-inbox-and-connector-auth.md)

---

## STUDIO-P02: Works-council feed takes items from other modules

| | |
|---|---|
| Target | `papaia-studio` @ `6156ed9` |
| Status | draft, not filed |
| IDs | Review panel roadmap item 16; Flow ADR 0073 point 4; Studio ADR 0040 |
| Dependencies | CORE-P01 (`person_id`), SUITE-P02 (one purpose vocabulary) is helpful, not required |
| Patch | follows when the Studio maintainers agree on the design |

### Problem

Studio owns the works-council feed with objection period, deemed consent and
blocking (ADR 0040 there). Flow decides the same purpose categories the same
way (`_works_council_route`), but the works council would have to watch two
places: Studio's feed and Flow's release slot `works_council`.

### Proposal

1. Studio's feed lists Flow's items from `GET /api/v1/works-council/feed`
   (format `papaia.works-council-item/1`, Flow ADR 0073), fetched with the
   member's token exchanged for Flow's audience.
2. An item with `category: allowed` (route `info`) runs Studio's objection
   period. An objection is sent back to Flow as a decision on the release
   (`POST /api/v1/releases/{id}/objection`, to be added in Flow when this is
   agreed); Flow then blocks the release with its kill switch, as for an
   overdue express review.
3. An item with `category: case_by_case` shows the state of Flow's slot
   (`awaiting_decision`, `agreed`, `objected`) and links to Flow with `href`.
   The decision stays in Flow (no one-click decision, as in STUDIO-P01).
4. The feed shows the product (`source`) next to each item. No personal data
   about employees: Flow's summary carries data class, data subjects as
   categories, targets and the run identity only.

### Why not in Flow alone

A second feed with its own deadlines would split the works council's view
and the framework agreement's procedure. One feed, owned by Studio, keeps one
procedure for the whole suite.

Source: [studio-p02-works-council-feed-from-modules.md](studio-p02-works-council-feed-from-modules.md)

---

## STUDIO-P03: `find_apps` names the shared find contract

| | |
|---|---|
| Target | `papaia-studio` @ `6156ed9` |
| Status | draft, not filed |
| IDs | Review panel roadmap item 13; Flow ADR 0091; Studio ADR 0044 |
| Dependencies | none |
| Patch | one line in `BuilderService.find_apps`, below |

### Problem

The knowledge map delegates "does this exist already" to two tools:
Studio's `find_apps` and Flow's `find_workflows`. Flow v2 answers in
Studio's shape, with the same bounds (purpose 3 to 500 characters, limit 1
to 25) and the same item core (`name`, `purpose`, `team`, `link`, `score`).
Nothing in the answer says so, however, so a client cannot tell which shape
it reads.

### Proposal

1. `find_apps` adds `"format": "papaia.find/1"` at the top level of its
   answer. Everything else stays as it is: `legacy_tools` and `tier` are
   Studio's own fields next to the core.
2. Changes to the core (bounds, fields, score range) are agreed between the
   modules and raise the format version.

```diff
-        return {"items": items[:limit], "legacy_tools": legacy, "note": _FIND_APPS_NOTE}
+        return {
+            "format": "papaia.find/1",
+            "items": items[:limit],
+            "legacy_tools": legacy,
+            "note": _FIND_APPS_NOTE,
+        }
```

`test_find_apps_shape_and_no_internal_fields` keeps passing: it checks the
item fields, not the top level.

### Why a proposal and not an issue

Studio may want to version its own tool differently, for example in the
tool annotations. The fit of the line is certain; the choice is Studio's.

Source: [studio-p03-shared-find-contract.md](studio-p03-shared-find-contract.md)

---

## SUITE-P02: One purpose vocabulary for the suite

| | |
|---|---|
| Target | `papaia-manager` and every module with a works-council route |
| Status | draft, not filed |
| IDs | Flow ADR 0073 "Open"; Studio `presets.py` (`WorksCouncilPolicy`) |
| Dependencies | none |
| Patch | no |

### Problem

The purpose categories of a works-council policy (`allowed`,
`case_by_case`, `forbidden`) live in Studio's preset. Flow reads the same
block from its own file (`FLOW_CODETERMINATION_FILE`). Two files can drift:
a purpose forbidden in Studio could be allowed in Flow.

### Proposal

1. Manager keeps the policy once, in the form of Studio's `works_council`
   block, edited by the administration and shown read-only to the works
   council.
2. Manager renders it into each module's configuration on start (Studio's
   preset, Flow's file), as the core renders other integration files.
3. The floor stays in each module's code (Studio's
   `MANDATORY_FORBIDDEN_PURPOSES`, the same list in Flow); a rendered policy
   without it is refused at start by each module.

Source: [suite-p02-purpose-vocabulary.md](suite-p02-purpose-vocabulary.md)

---

## MANAGER-P01: Verifier of the federated governance events

| | |
|---|---|
| Target | `papaia-manager` @ `a7f7c56` (main) |
| Status | draft, not filed |
| IDs | Review panel conflict 1, roadmap item 17, decision C1; Flow ADR 0085, ADR 0086 |
| Dependencies | none in the code; operating it needs the products' public keys and a delivery path (below) |
| Patch | [`manager-p01-governance-verifier.patch`](manager-p01-governance-verifier.patch), applies with `git apply` to `a7f7c56` |

### Problem

Each product of the suite keeps its own governance chain (C1). Nobody sees
all of them, and nothing outside a product notices when its chain is
rewritten after it was handed out. The review panel put the verifier into
the Manager, together with a record of every chain's head that is never
pruned.

### Proposal

The products deliver their chain entries and anchors as signed events in
the format `papaia.governance.event/v1`
(`papaia-flow/docs/federation/governance-events-v1.md`). The patch adds one
module and its tests to the Manager:

- `src/app/core/governance_events.py`
  - `verify_events`: offline verification with the products' Ed25519 public
    keys only, by the rules of section 8 of the specification (malformed,
    schema, id, key, signature, conflict per line; gap, link and anchors per
    source). Repeated identical lines are not findings, because delivery is
    at least once. The result is the verified head of every source.
  - `heads.log` under `$PAPAIA_CONFIG_DIR/manager/governance/`: one record per
    moved head, hash-chained like the products' chains, append-only and never
    pruned. A verification starts from the recorded heads, so delivered
    files may be removed after their heads are recorded. A head moves only
    for a source without a finding in that run.
  - `deputies`: the newest state of every suite deputy record
    (`papaia.deputy/v1`) across products, renewals included.
  - `python -m app.core.governance_events verify --config-dir ...`: exit 1
    on a finding or on a damaged record of heads.
- `tests/test_governance_events.py`: 13 tests, self-contained (keys and
  events are made in the test; no product, no network).
- The layout description of the repository: not part of the patch; the
  maintainers list the new module there.

No new dependency: `cryptography` is already one.

Verified on a clone of `main` at `a7f7c56`: `git apply --check` clean;
`uv run --project src ruff check .` (repository root), `uv run mypy .` (in
`src/`) and `uv run mypy ../tests/test_governance_events.py` without
findings; `uv run python -m pytest ../tests/test_governance_events.py`
13 passed.

### Not in the patch

- **Delivery path**: Flow writes its events to `FLOW_FEDERATION_DIR`. The
  add-on bundle delivers them into the volume
  `${PAPAIA_PROJECT}-papaia-flow-federation` (Flow ADR 0099; files `0640`,
  owner and group 10001). The Manager mounts it read-only, for example at
  `.../governance/inbox/flow-<installation>/`, and reads as group 10001.
  The public key comes from the action `federation-key` of the add-on and
  is placed in `.../governance/keys/` by the operator. Mounting the volume
  is a step of the Manager's compose file and is not in this patch.
- **A page and a schedule**: a findings view under the audit pages and a
  periodic run next to the backup scheduler follow once the design of the
  Manager pages for this is agreed. Findings belong in the existing
  notifications (an event "governance finding").
- **Other products**: Studio, Assist and the knowledge map deliver events
  once they map their trails to the format (Studio: STUDIO-P04 step 2).

Source: [manager-p01-governance-verifier.md](manager-p01-governance-verifier.md)

---

## MANAGER-P02: Confirm the Flow link of an add-on in the install dialog

| | |
|---|---|
| Target | `papaia-manager` @ `8853567` (main) |
| Status | draft, not filed |
| IDs | Flow ADR 0122, ADR 0115; CORE-P07 |
| Dependencies | CORE-P07 (`--approve-flow-link`, `--flow-token-file`) |
| Patch | none |

## Problem

The manager installs an add-on as a queued job:
`src/app/routers/api_addons.py` stages the revision and calls
`papaia-ctl addon install <name> --path=<dest>` through `run_addon_verb`,
without a terminal and without further flags. With CORE-P07 the install of
an add-on with a `flow:` section then reports "not approved; stays a
proposal" (no confirmation possible), and the link waits for a second
person in Flow. The owner's decision (ADR 0122) is that the administrator
who installs approves it as part of the installation.

## Proposal

1. **Show the link before the install.** The install dialog reads the
   `flow:` section of the staged manifest and shows events and actions
   (identity, effect, data class, address) with a checkbox "approve the
   Flow link as shown". The text that decides is the one Flow prints after
   it read the copy; the dialog is a preview, the job log shows Flow's
   summary.
2. **Pass the confirmation.** With the box ticked the job adds
   `--approve-flow-link` to `extra_flags`; without it nothing else changes.
3. **A token of the person.** The job needs a token of the installing
   administrator that flow-api accepts (audience of Flow, role
   `flow-admin`). The manager's own session token has the manager's
   audience. Options, to be decided with the core: a token exchange in
   Keycloak from the manager's session to Flow's audience for the length of
   the job, written to a file only the job reads (`--flow-token-file`) and
   deleted after it; or the dialog asks for a token. The manager never
   stores the token beyond the job.
4. **Record.** The manager's audit entry of the install names whether the
   Flow link was approved, stayed a proposal (with Flow's reasons) or was
   not asked.

## Not checked

Read only: the manager was not changed or run. The token path (item 3) is
open.

Source: [manager-p02-flow-link-at-install.md](manager-p02-flow-link-at-install.md)

---

## STUDIO-P04: One deputy record for the suite, 90 days

| | |
|---|---|
| Target | `papaia-studio` @ `47ccf85` (main) |
| Status | draft, not filed |
| IDs | Review panel finding 11, conflict 8, roadmap item 17, decisions C1 and C6; spec SE-28, P-14; Flow ADR 0086 |
| Dependencies | step 1 none; step 2 needs MANAGER-P01 and CORE-P01 (`person_id`) |
| Patch | step 1: [`studio-p04-one-deputy-record.patch`](studio-p04-one-deputy-record.patch), applies with `git apply` to `47ccf85`; step 2: none yet |

### Problem

Studio lets a person name a deputy for up to 180 days
(`api/deputies.py`, `_MAX_PERIOD`; check constraint of `reviewer_deputies`);
Flow allows 90 days (Flow ADR 0058). The spec limits a deputy to 90 days
(P-14), and the client accepted "the suite uses 90 days, renewable, with one
record" on 2026-11-18.

### Step 1: 90 days (patch)

- `_MAX_PERIOD = 90 days`, message "1 second to 90 days";
- model check constraint and migration `0014_deputy_period_90_days`: entries
  longer than 90 days end 90 days after their start, then the constraint is
  90 days. Downgrade restores the 180-day constraint, not the old ends;
- the doc strings and `docs/architecture/backlog-0.2-contract.md`;
- tests: 90 days accepted, 90 days and one second refused
  (`test_reviewer_deputies.py`); the migration shortens a 180-day entry and
  leaves a short one alone (`test_migrations_roundtrip.py`).

Decision for the Studio maintainers: shortening running entries ends some
deputies earlier than their owners chose. The alternative, a `NOT VALID`
constraint that leaves old entries alone, makes
`test_models_match_migrations` fail (the comparison cannot reflect the
option); it would need that test to be taught about it.

Verified on a clone of `main` at `47ccf85`: `git apply --check` clean;
`ruff check`, `ruff format --check` and `mypy` of `services/control-plane`
without findings; `pytest services/control-plane/tests` 322 passed
(PostgreSQL 17 container of the test fixture).

A CHANGELOG entry is left to the maintainers.

### Step 2: the record (no patch yet)

1. Renewal as in Flow: a deputy entry is renewed by naming the deputy again
   for at most 90 days from now; the deputy cannot renew. Studio already
   allows several entries, so this needs no new endpoint; the console can
   offer "renew" on an entry that ends within 14 days.
2. Studio hands its trail events `deputy.added` and `deputy.removed` to the
   Manager as federated events (`papaia.governance.event/v1`) with the
   record `papaia.deputy/v1` (scope `studio:roles:<role>`), so the Manager
   shows one deputy view per person (MANAGER-P01).
3. Studio as the one place to name a deputy for the suite (C6): a read for
   Flow of a person's active deputies, and a scope that names Flow folders
   next to approver roles. Not proposed in detail before step 2 runs.

The pseudonyms of the trail (`HMAC(k_trail, tenant|sub)`) differ from the
`p-` pseudonyms of the format; step 2 maps them, or the suite agrees on one
pseudonym key (open in the specification, section 4).

Source: [studio-p04-one-deputy-record.md](studio-p04-one-deputy-record.md)

---

## SUITE-P03: Data-subject requests across the suite

| | |
|---|---|
| Target | `papaia-studio` (intake), `papaia-manager` (federated chains), every module that holds personal data |
| Status | draft, not filed |
| IDs | Review panel roadmap item 18 (DS-09); Flow ADR 0087, ADR 0088; Studio `docs/compliance/gdpr.md` (PRIV-06, PRIV-07, PRIV-14) |
| Dependencies | CORE-P01 (`person_id` claim); federated chains (client decision C1) |
| Patch | no |

### Problem

A person asks the organisation once: "what do you hold on me" or "erase
it". The suite answers in pieces:

- Studio has a privacy coordinator who opens a request with a reference,
  searches app stores by identifiers, needs a second person for export and
  erasure, keeps a deletion journal that is re-applied after a restore, and
  offers "My data" to employees. Its answer says that data sent to other
  systems (workflows among them) is not covered.
- Flow now answers for its own data (ADR 0087): requests of its data
  protection officer over `POST /api/v1/data-subjects/requests`, an export
  built on fetch, erasure of named runs re-applied after a restore through
  its block protocol, restriction of runs.
- Other modules have no such path that Flow knows of.

So the coordinator has to ask each module separately, with different roles,
formats and rules, and the person gets several answers.

### Proposal

1. **One intake.** Studio's privacy-coordinator request is the intake of the
   suite: reference, identifiers, the person's `person_id` (CORE-P01), four
   eyes for export and erasure. Studio fans the request out to the modules
   that hold personal data.
2. **One module contract.** Each module offers the same three operations,
   reached by a service identity of the intake with a role for this purpose
   only:
   - `POST /api/v1/data-subjects/requests` with `kind` (`access`,
     `erasure`, `restriction`, `lift_restriction`), `reference`,
     `person_id`, `identifiers`, and module objects to act on (for Flow
     `run_ids` and `state_entries`); the answer lists what was found by id,
     never content;
   - `GET /api/v1/data-subjects/requests/{id}/export`, built on fetch, never
     stored, `Cache-Control: no-store`;
   - `GET /api/v1/data-subjects/requests` for the record of handled requests.
   Flow offers exactly this today for its data protection officer.
3. **One export envelope.** Every module answers with `format`, `module`,
   `request`, `reference`, `person_id`, `identifiers`, then its own sections,
   and a `retention` section that says per category how long data stays and
   why it is not erased. Studio merges the envelopes into one answer.
4. **Erasure survives a restore in every module.** Each module keeps its
   erasures outside its restore point and re-applies them before it accepts
   traffic (Studio: deletion journal; Flow: block protocol). The journal
   names objects and request ids, never the person or the content.
5. **One rule for persons in federated chains** (C1). Studio keeps
   pseudonymous actors in its trail and destroys the mapping key at the end
   of the retention; Flow's chain holds persons in plain text and keeps them
   for P-22 under Art. 17 (3) (b), (e). The federated chain format should
   carry persons as pseudonyms whose mapping lives outside the chain, so that
   destroying the mapping makes old entries anonymous without breaking the
   hash chain. Flow adopts the rule with its federated chain work.
6. **Four eyes everywhere or nowhere.** Studio requires a second person for
   export and erasure; Flow lets its data protection officer act alone. The
   suite should decide one rule; Flow follows.
7. **"My data" covers the modules.** Studio's "My data" shows counts per
   module (Flow: runs the person started, open approval tasks), with the
   same identifier limits as the coordinator's search.

### Why a proposal and not an issue

This is not certain to fit: whether Studio or Manager should own the intake,
whether the module contract needs a service role in the realm, and how
federated chains carry persons are decisions of the suite owners. Flow's
side (point 2 for its data protection officer, points 3 to 5 for its own
data) is in place or follows with its federated chain work.

Source: [suite-p03-data-subject-requests.md](suite-p03-data-subject-requests.md)

---

## SUITE-P04: Model catalogue for modules and a gateway key per module

| | |
|---|---|
| Target | `papaia` @ `717dc5b` (gateway, add-on wiring), `papaia-studio` @ `6156ed9` (catalogue, presets) |
| Status | draft, not filed |
| IDs | Review panel roadmap item 15; FA-06, SE-50, SE-70, DS-06, T-63 |
| Dependencies | none |
| Patch | no |

### Problem

papaia Flow releases language-model steps only on routes the suite allows
(ADR 0083) and calls models only through the platform gateway (ADR 0084).
Two pieces it needs live elsewhere:

1. **The catalogue.** Studio knows each model alias with its location and
   the highest data class it may receive (`LlmModelEntry` in
   `packages/core/src/papaia_studio_core/catalog.py`) and the routing
   presets (`llm_routing`, `presets.py`). No module can read them. Flow's
   operator copies the aliases into Flow's environment file; the copies can
   drift from Studio.
2. **The key.** The platform services reach the gateway with keys from the
   platform's environment. An add-on has no documented way to get a key of
   its own, with its own limits, and to join the gateway's network.

### Proposal

1. **Publish the catalogue.** The platform publishes the model catalogue
   and the chosen preset as one read-only document for modules, for
   example as `model_info` of each alias at the gateway (`location`,
   `max_class`) plus the preset name in the platform configuration. Studio
   stays the place where it is edited. Flow reads it instead of its own
   copy and keeps checking the floors of the presets.
2. **A key per module.** The platform issues each add-on that declares
   language-model use in its manifest a gateway key of its own, as a file
   secret, with the module's limits set at the gateway. The add-on bundle
   joins the module's worker to the gateway network.
3. **One record of relaxations.** A change of preset or catalogue is a
   policy change in the suite (SE-70, T-63). Flow already chains every
   change of its routes; the platform records changes at the source.

### What Flow does until then

- `model_routes` and `llm_budget` in Flow's environment file, checked
  against Studio's floors at load.
- `FLOW_LLM_GATEWAY_URL` and `FLOW_LLM_GATEWAY_KEY_FILE` are set by the
  operator; the add-on bundle does not set them.

Source: [suite-p04-model-catalogue-and-service-keys.md](suite-p04-model-catalogue-and-service-keys.md)

---

## CORE-P09: The CloudEvents source of events a core profile sends to Flow

| | |
|---|---|
| Target | `papaia` (core) at `1ccc59a` (`feat/rag-isolation-and-classes`, Fidonis/papaia#878) |
| Status | draft, not filed |
| IDs | Flow ADR 0197, ADR 0136, ADR 0115; Fidonis/papaia-flow#68 |
| Dependencies | none |
| Patch | no |

### Problem

- The core renders the delivery of the ingester's change events (profile
  `rag`, `CORE_SENDS` in `tools/lib/events.py`) and writes the entry id into
  `QI_EVENTS_SOURCE`: `qdrant.ingest`.
- The ingester puts that value into the CloudEvents `source` of every event.
  Left empty, it derives `urn:papaia:addon:<link>` from a target that ends in
  `/links/<link>/events`.
- Flow derives the link `qdrant-ingest` from the entry and declares its
  events with the source `urn:papaia:addon:qdrant-ingest` (ADR 0136). Its
  receiver refuses a structured CloudEvent with any other source
  (`wrong_source`, ADR 0115). Every change event of the knowledge base would
  be refused, and template S5 would never start.

### Proposal

1. For a core send whose receiver is Flow's `/links/{entry_slug}/events`,
   render `QI_EVENTS_SOURCE` empty, so the ingester derives
   `urn:papaia:addon:<entry slug>` itself; or render that value directly
   (`urn:papaia:addon:qdrant-ingest`).
2. Name the rule in `docs/events.md`: the source of a delivery to a receiver
   of the catalog is `urn:papaia:addon:<entry slug>`, the same for add-ons
   and core profiles.
3. A test of the render: the `rag` profile with a receiving Flow gives the
   source Flow's receiver accepts.

### What Flow does until then

Nothing: the receiver keeps refusing an event whose source differs from the
declaration, because the source is part of what a person approved.

Source: [core-p09-source-of-core-events.md](core-p09-source-of-core-events.md)

---

## KM-P01: Token profile: one audience, mandatory client allowlist

| | |
|---|---|
| Target | `papaia-knowledge-map` at `f62ec8c` (`f62ec8ca07999cb1bc192b1f4bd80958d56b3979`) |
| Status | draft, not filed |
| IDs | Review panel roadmap item 2, finding 3; KM-03 (map side); SE-80 (`azp` allowlist part) |
| Dependencies | None. KM-P02 and KM-P03 build on it. |
| Patch | `km-p01-token-profile.patch` |

### Problem

- `src/config.py:56-58`: `oidc_allowed_azp` defaults to `()`, and the
  comment says "Empty = any client". `src/auth/oidc.py:119` skips the `azp`
  check when the list is empty. Any client of the realm whose token carries
  the map's audience gets in.
- `src/config.py:52-55` and `src/auth/oidc.py:60,117`: several audiences are
  accepted. Listing a second resource server's audience lets all of its
  clients' tokens in, not only the token exchange path.
- `README.md:197-199`, `README.md:224-225` and `docker/.env.example:26-28`
  recommend both as optional.

### Proposal

- `OIDC_AUDIENCE` takes exactly one value. A list is a `ConfigError` at
  start. Other clients exchange their tokens for this audience (RFC 8693).
- `OIDC_ALLOWED_AZP` is required. Empty or `*` is a `ConfigError` at start.
- `OIDCValidator` takes `audience: str` and a required `allowed_azp`. It
  raises `ValueError` for an empty audience or an empty allowlist, so a
  direct construction fails closed too.
- A token without `azp` or with an unlisted `azp` gets 401.
- Admin map settings show `audience` and `allowed_azp`.
- README configuration table, `.env.example`, `server.json` and
  `CHANGELOG.md` say so. This is a breaking change.

### Acceptance criteria (tests)

In `src/tests/test_config.py` (new) and `src/tests/test_oidc.py`:

- `get_settings()` raises `ConfigError` when `OIDC_ALLOWED_AZP` is unset,
  empty, only commas, or contains `*`.
- `get_settings()` raises `ConfigError` for two comma-separated audiences.
- `OIDCValidator` raises `ValueError` for `audience=""`, for a list of
  audiences and for an allowlist of `[]`, `[""]` or `["*"]`.
- A token whose `aud` list contains the audience passes; a token for
  another resource server's audience gets `InvalidTokenError`.
- A token without `azp` and a token with an unlisted `azp` get
  `InvalidTokenError`.
- All other existing tests stay green.

Result in a clone at `f62ec8c` with the patch applied:
`cd src && uv run --frozen --offline pytest -q` gives `188 passed`
(177 before); `uv run --frozen --offline ruff check .` gives
`All checks passed!`. `git apply --check` passes on a fresh clone at
`f62ec8c`, alone and after `km-p02-callers-docs-and-adr.patch`.

### Security impact

Closes panel finding 3. The map accepts only named clients and one audience.
Fail-closed at start: a misconfigured server does not run instead of
accepting everyone. Operators with an existing second audience must switch
that client to token exchange before upgrading.

Source: [km-p01-token-profile.md](km-p01-token-profile.md)

---

## KM-P02: README and ADR: persons and per-workflow service principals

| | |
|---|---|
| Target | `papaia-knowledge-map` at `f62ec8c` (`f62ec8ca07999cb1bc192b1f4bd80958d56b3979`) |
| Status | draft, not filed |
| IDs | KM-01 (documentation part), SE-85 (documentation part); decision C3; panel findings 9 and 12 |
| Dependencies | KM-P01 (the README text describes the one-audience profile). |
| Patch | `km-p02-callers-docs-and-adr.patch` |

### Problem

- `README.md:190-192`: "use the map **with the identity of its user**,
  never with a service account". Workflows that wait for an event run as
  `service` (papaia Flow ADR 0011) and have no user at run time.
- `README.md:197-198`: recommends listing another resource server's
  audience in `OIDC_AUDIENCE`, which KM-P01 removes.
- The repository has no `docs/adr/` directory at `f62ec8c`, so the rule has
  no recorded decision.
- Panel finding 9: `src/mapstore/models.py:63-86` and `src/rbac.py:65-87`
  strip governance keys (`ropa_ref`, `data_subjects`, ...) from every
  response. This is correct, but the README does not tell consumers where to
  get these values instead.

### Proposal

- New `docs/adr/0001-persons-and-per-workflow-service-principals.md`
  (status `proposed`) with the amended rule: "never a shared or broad-role
  service account; per-workflow service principals with owner-approved
  narrow roles are allowed, declared as caller type `service`". It lists the
  acceptance conditions (SE-80), the refusals (SE-82) and the duties for
  `service` callers (KM-04, KM-05, KM-14, KM-02).
- README "Integrating other assistants": the rule, a caller-type table, and
  the note "until the server enforces the `service` conditions, grant map
  access to persons only". The identity step names token exchange plus the
  client allowlist as the only path.
- README "Handling labels": consumers, including workflow steps, get the
  `handling` label only; record-of-processing references and data subjects
  come from the operator's governance file. No code change: the stripping
  stays.

### Acceptance criteria (tests)

- Document check: README no longer says "never with a service account";
  it links the ADR; the ADR states the rule word for word.
- The ADR number `0001` is unique in `docs/adr/`.
- `uv run --frozen --offline pytest -q` stays green (documentation only).
  Checked on a fresh clone at `f62ec8c`: `git apply --check` passes alone
  and after `km-p01-token-profile.patch`; with both applied the suite gives
  `188 passed`.
- The enforcing tests are those of KM-P04 to KM-P08; the ADR's
  "Confirmation" section names them.

### Security impact

Documentation only. It defines the trust boundary for KM-P04 to KM-P08.
The README keeps service principals out until the server enforces the
conditions, so merging this alone opens nothing.

Source: [km-p02-callers-docs-and-adr.md](km-p02-callers-docs-and-adr.md)

---

## KM-P03: Client allowlist rendered from add-on manifests

| | |
|---|---|
| Target | `papaia-knowledge-map` at `f62ec8c` (`f62ec8ca07999cb1bc192b1f4bd80958d56b3979`) |
| Status | draft, not filed |
| IDs | KM-03; SE-80 (`azp` part) |
| Dependencies | KM-P01 (the allowlist must be mandatory first). |
| Patch | None. The patch follows when the map maintainers agree on the design. |

### Problem

`OIDC_ALLOWED_AZP` is a hand-kept environment variable
(`src/config.py:158`). After KM-P01 an empty list stops the server, so every
add-on that calls the map needs its client added by hand, and a removed
add-on leaves its client behind.

### Proposal

- Each add-on manifest declares the clients that may call the map
  (for Flow: the clients of its per-workflow service principals or their
  common prefix rule, decided with the core maintainers).
- The core renderer merges the declarations into `OIDC_ALLOWED_AZP` for the
  map container. The map itself stays a reader of the variable.
- The map logs the effective list at start and shows it in the admin map
  settings (`allowed_azp`, added by KM-P01).

### Acceptance criteria (tests)

- Render test: after installing the Flow add-on the effective list holds
  its client; after removing it, it does not.
- Map test: a token with an `azp` not in the rendered list gets 401
  (covered by KM-P01).

### Security impact

Removes stale clients with their add-on. The allowlist stays explicit;
there is no wildcard.

### Open point

The merge happens in the papaia core renderer, not in this repository. The
renderer was not read for this proposal; the target file there is still to
be named.

Source: [km-p03-allowlist-from-addon-manifests.md](km-p03-allowlist-from-addon-manifests.md)

---

## KM-P04: Caller type `service`: accept per-workflow principals, refuse shared accounts

| | |
|---|---|
| Target | `papaia-knowledge-map` at `f62ec8c` (`f62ec8ca07999cb1bc192b1f4bd80958d56b3979`) |
| Status | draft, not filed |
| IDs | KM-01 (test part); SE-80, SE-82; T-18; decision C3 |
| Dependencies | KM-P01, KM-P02. KM-P05 to KM-P09 build on it. |
| Patch | None. The patch follows when the map maintainers agree on the design. |

### Problem

- `src/auth/models.py:8-14`: `Caller` has `sub`, `preferred_username` and
  `roles`. There is no caller type and no `azp`.
- `src/auth/oidc.py:126-130` builds the caller from roles only.
- `src/mcp_app/middleware.py:44-63` knows 401 only; nothing answers 403.
- `src/service.py:132-144`: `Viewer` keeps only the roles, so a caller type
  would be lost before trimming and telemetry.

### Proposal

- `Caller` gains `caller_type` (`person` or `service`) and `azp`.
- A token is `service` when it carries the marker role
  (`KM_SERVICE_MARKER_ROLE`, default `flow-service-identity`). It is then
  accepted only when:
  - its issuer and `azp` are on the allowlist (KM-P01, KM-P03);
  - it carries a valid context assertion that binds it to one workflow.
- Refused with 403 (`shared_account`):
  - the platform client itself (`KM_SHARED_CLIENTS`, e.g. `flow`);
  - a `service` token without a workflow binding;
  - a `service` token with an admin role.
- `Viewer` carries `caller_type` and a principal id to the service layer.

### Acceptance criteria (tests)

- A `service` token with marker role, listed `azp` and valid assertion gets
  a trimmed answer.
- One refusal test per missing condition (no marker, unlisted `azp`, no or
  invalid assertion).
- 403 for the `flow` client itself, for a token without workflow binding,
  for a token with an admin role.
- A person token without the marker role behaves as today.

### Security impact

Adds a principal type, fail-closed: anything that is not clearly a
per-workflow principal is either a person (and trimmed as one) or refused.

### Open point

The map has no verifier for the context assertion. Its format, signing key
and claim name are defined by papaia Flow; the map maintainers need to agree
how the map checks it (shared JWKS or token-exchange claim). This is the
main reason there is no patch yet.

Source: [km-p04-service-caller-type.md](km-p04-service-caller-type.md)

---

## KM-P05: Identical trimming for service callers; `acknowledge` acts as `hidden`

| | |
|---|---|
| Target | `papaia-knowledge-map` at `f62ec8c` (`f62ec8ca07999cb1bc192b1f4bd80958d56b3979`) |
| Status | draft, not filed |
| IDs | KM-04; SE-81; T-18 |
| Dependencies | KM-P04. |
| Patch | None. The patch follows when the map maintainers agree on the design. |

### Problem

- `src/rbac.py:20-37` trims by roles only, which is right, but for
  `on_denied: acknowledge` it returns denied entries as stubs.
- `src/service.py:285-287` adds `denied_sources` to route answers and
  `src/service.py:453-454` returns a stub from `describe`. For a workflow
  caller a stub names a source and its role that no person in the loop asked
  about; the result may be passed on to people without that role.
- `src/mapstore/models.py:216-219`: an entry without `required_roles` is
  visible to every caller. This holds for `service` too and is intended.

### Proposal

- No role lifts trimming for any caller type (unchanged rule, now tested
  for both).
- For `caller_type == service`, `split_by_visibility` returns no
  acknowledged entries; `describe` answers `unknown_source` instead of a
  stub.

### Acceptance criteria (tests)

- Parametrised over role sets: a person token and a service token with the
  same roles get the same set of entry ids from `find_knowledge_source`,
  `plan_lookup`, `find_agent`, `list_topics` and `describe_source`.
- A service token with no matching role gets `no_visible_sources`.
- An `acknowledge` source with the role missing: a person gets the stub, a
  service caller gets no mention and `unknown_source` from
  `describe_source`.

### Security impact

Prevents existence leaks of denied sources through workflow results. No
change for persons.

Source: [km-p05-identical-trimming-for-service.md](km-p05-identical-trimming-for-service.md)

---

## KM-P06: Refuse service callers with broad roles; blocking manager finding

| | |
|---|---|
| Target | `papaia-knowledge-map` at `f62ec8c` (`f62ec8ca07999cb1bc192b1f4bd80958d56b3979`) |
| Status | draft, not filed |
| IDs | KM-05; SE-85 (finding blocks instead of warning); finding code `service_identity_confidential_reach` |
| Dependencies | KM-P04. Management-service part: papaia-manager (separate proposal there). |
| Patch | None. The patch follows when the map maintainers agree on the design. |

### Problem

- The map has no notion of broad roles: no setting, no check
  (`src/config.py:48-117`). A service principal holding a role such as
  `user` sees every entry that role opens.
- Nothing reports a service principal that reaches a confidential source.
  The handling label exists (`src/mapstore/models.py:88-106`) but is only
  informational.

### Proposal

- New setting `KM_BROAD_ROLES` (comma-separated, default `user`). A
  `service` token holding any of them gets 403 (`broad_role`).
- The admin map view lists, per service principal seen in telemetry or
  configured, the sources it reaches with their `handling.classification`.
  The management service turns "service principal reaches `confidential` or
  `strictly_confidential`" into the blocking finding
  `service_identity_confidential_reach`.

### Acceptance criteria (tests)

- A service token with role `user` gets 403; with a narrow role it is
  accepted.
- A person token with role `user` behaves as today.
- Management-service test: the finding is reported and blocks for a
  service principal with sight of a confidential source.

### Security impact

Stops privilege aggregation through one wide role. The finding makes
confidential reach visible before a workflow is released.

Source: [km-p06-refuse-broad-roles.md](km-p06-refuse-broad-roles.md)

---

## KM-P07: Provenance in answers to service callers; roles only with owner approval

| | |
|---|---|
| Target | `papaia-knowledge-map` at `f62ec8c` (`f62ec8ca07999cb1bc192b1f4bd80958d56b3979`) |
| Status | draft, not filed |
| IDs | KM-14; SE-86 (process reference), SE-87 (input for Flow's recipient check) |
| Dependencies | KM-P04. Owner-approval check: papaia-manager. |
| Patch | None. The patch follows when the map maintainers agree on the design. |

### Problem

- Answers carry no statement of who asked (`src/service.py:262-288`,
  `src/service.py:300-321`, `src/service.py:441-458`). Flow cannot show the
  run identity behind a lookup or check recipients against it.
- Entries have an `owner` field (`src/mapstore/models.py:175`, read in
  `src/mapstore/loader.py:175`), but nothing ties a role grant for a service
  principal to that owner's approval.

### Proposal

- Answers to `service` callers carry
  `provenance: {caller_type: "service", principal: <azp>}` on every surface
  (MCP, REST). Person answers stay unchanged.
- README: only the owner of a source grants a service principal a role
  that opens that source.
- The management service compares role grants of service principals with
  recorded owner approvals and reports a grant without one.

### Acceptance criteria (tests)

- The answer to a service token contains the provenance field with its
  `azp`; the answer to a person token does not.
- Management-service test: a role grant without the documented approval of
  the source's `owner` is reported.

### Security impact

Gives Flow what it needs for its recipient check (SE-87). Keeps the decision
about a source's reach with the source's owner.

Source: [km-p07-provenance-and-owner-approval.md](km-p07-provenance-and-owner-approval.md)

---

## KM-P08: Caller type in telemetry and refinement

| | |
|---|---|
| Target | `papaia-knowledge-map` at `f62ec8c` (`f62ec8ca07999cb1bc192b1f4bd80958d56b3979`) |
| Status | draft, not filed |
| IDs | KM-02; SE-83; T-18 |
| Dependencies | KM-P04. |
| Patch | None. The patch follows when the map maintainers agree on the design. |

### Problem

- `src/telemetry.py:113-139` (`record`) and `src/telemetry.py:141-159`
  (`record_outcome`) store a role hash, not the caller type.
- `src/refine.py:83-101` groups support by role-profile hash and
  `src/refine.py:134-138` counts distinct profiles. Workflow traffic is
  repetitive and would look like broad support for a suggestion.

### Proposal

- Each record gains `caller_type` (`person` or `service`).
- Refinement evidence reports both groups separately
  (`occurrences`/`profiles` per caller type). Only `person` support counts
  towards `KM_REFINE_MIN_PROFILES`; `service` support is shown, not counted.
- Admin stats split counts by caller type.

### Acceptance criteria (tests)

- One call with a person token and one with a service token produce
  records with different `caller_type`.
- A candidate supported only by service traffic does not become a
  suggestion; its evidence shows the service count.
- Existing records without the field read as `person`.

### Security impact

Prevents a looping workflow from steering the map's refinement. No new
personal data: the field is a type, not an identity.

Source: [km-p08-caller-type-in-telemetry.md](km-p08-caller-type-in-telemetry.md)

---

## KM-P09: Rate limit per caller

| | |
|---|---|
| Target | `papaia-knowledge-map` at `f62ec8c` (`f62ec8ca07999cb1bc192b1f4bd80958d56b3979`) |
| Status | draft, not filed |
| IDs | KM-06; GW-64 (60 per minute, 120 for service principals) |
| Dependencies | KM-P04 for the per-type limit; the person limit can ship alone. |
| Patch | None. The patch follows when the map maintainers agree on the design. |

### Problem

Nothing limits request rates. `src/mcp_app/middleware.py:29-63` checks the
token and passes every request on; the only caps are input sizes
(`src/service.py:52-59`). A looping workflow can flood the map and the
embedding backend.

### Proposal

- In the middleware, after token validation: a sliding one-minute window
  per caller (`sub`), 60 requests for persons, 120 for `service`
  (`KM_RATE_LIMIT_PERSON`, `KM_RATE_LIMIT_SERVICE`).
- Over the limit: 429 with `Retry-After`, never an empty result list (an
  empty list would read as "not available").
- In-process counters; one replica is the reference setup. Several
  replicas need a shared store, out of scope.

### Acceptance criteria (tests)

- Request 61 (person) or 121 (service) within one minute gets 429 with
  `Retry-After`; other callers are unaffected.
- Over the limit the body is an error, never `{"results": []}`.
- After the window the caller is served again (virtual clock).

### Security impact

Availability protection. No change to access decisions.

Source: [km-p09-rate-limit-per-caller.md](km-p09-rate-limit-per-caller.md)

---

## KM-P10: Delegating workflow entry and the `find_workflows` contract

| | |
|---|---|
| Target | `papaia-knowledge-map` at `f62ec8c` (`f62ec8ca07999cb1bc192b1f4bd80958d56b3979`) |
| Status | draft, not filed |
| IDs | KM-11 (reframed per C2); review panel roadmap item 13; FA-26 (Flow side) |
| Dependencies | None in the map. Flow side: `find_workflows` v2 (description search plus the fields below). |
| Patch | None. The patch follows when the map maintainers agree on the design. |

### Problem

Under C2 the map holds no entry per workflow. It holds one static entry
that delegates to Flow's live `find_workflows`, as Studio does for its apps.
At `f62ec8c` an assistant entry is returned by `find_agent`
(`src/service.py:290-321`) with `delegate_when`, `uses` and `access`
including `key_tools`. Nothing tells the caller that the entry is a
pointer to a live lookup rather than a single assistant, and the fields a caller
needs to start a workflow are not defined anywhere.

### Proposal

- Map: an assistant entry may declare `delegates: live_lookup`. `find_agent`
  and `list_topics` then return `"delegating": true` and an instruction to
  call the named `key_tools` (here `find_workflows`) with the person's own
  token. Trimming by `required_roles` is unchanged.
- Flow (documented here as the contract the entry points to):
  `find_workflows` returns per workflow `name`, `title`, `description`,
  `invocation` (`run_workflow`), `asynchronous`, `approval_step`,
  `input_schema`. Results are trimmed by Flow's own folder bindings. The
  contract is shared with Studio's `find_apps`.
- The map never stores workflow names (no leak, no map identity in Flow).

### Acceptance criteria (tests)

- A `delegates: live_lookup` entry comes back from `find_agent` with
  `delegating: true`, its `key_tools` and the instruction; a caller without
  its role does not see it.
- An entry without the field is unchanged.
- Flow contract test: `find_workflows` returns the seven fields; two users
  with different folder bindings get different lists.

### Security impact

Workflow names and descriptions stay in Flow and are trimmed there per
person. The map adds one static, role-trimmed pointer.

Source: [km-p10-delegating-workflow-entry.md](km-p10-delegating-workflow-entry.md)

---

## KM-P11: Contract and evaluation tests for service callers and the delegating entry

| | |
|---|---|
| Target | `papaia-knowledge-map` at `f62ec8c` (`f62ec8ca07999cb1bc192b1f4bd80958d56b3979`) |
| Status | draft, not filed |
| IDs | KM-13 |
| Dependencies | KM-P04 to KM-P10, KM-P12. |
| Patch | None. The patch follows when the map maintainers agree on the design. |

### Problem

- Tests at `f62ec8c` cover persons only (`src/tests/test_rbac.py`,
  `src/tests/test_service.py`). There is no service caller and no
  delegating entry.
- The gold set (`eval/goldenset.example.yaml`) knows `single`, `multi` and
  `abstention` for sources. It cannot express "this task belongs to the
  delegating entry", because `eval/run_eval.py` routes sources only.

### Proposal

- Test suite: cases for service callers (KM-P04 to KM-P09) and for the
  delegating entry (KM-P10, KM-P12), as listed in those proposals.
- Gold set: a new kind for assistant entries (`expect: [<entry id>]`) scored through
  `find_agent`. The example gold set gets workflow tasks that expect the
  delegating entry.

### Acceptance criteria (tests)

- The suite contains the cases above and passes.
- The evaluation set contains workflow tasks; Hit@1 and Hit@3 for source
  questions do not drop against the run before the change.

### Security impact

Regression guard for KM-P04 to KM-P10 and KM-P12.

Source: [km-p11-contract-and-evaluation-tests.md](km-p11-contract-and-evaluation-tests.md)

---

## KM-P12: Entry text is author text: bounded and marked as data

| | |
|---|---|
| Target | `papaia-knowledge-map` at `f62ec8c` (`f62ec8ca07999cb1bc192b1f4bd80958d56b3979`) |
| Status | draft, not filed |
| IDs | KM-15 (reframed for static and delegating entries); GW-64 text limits (120 / 1,000 characters); T-30 |
| Dependencies | None. |
| Patch | None. The patch follows when the map maintainers agree on the design. |

### Problem

- Entry texts come from add-on manifests and operator overrides. The
  loader reads them without length or character checks
  (`src/mapstore/loader.py:54-58`, `src/mapstore/loader.py:150-184`).
- `coverage`, `system` and `delegate_when` reach the model verbatim
  (`src/service.py:190-195`, `src/service.py:303-308`, `src/service.py:487-512`).
- One malformed manifest fails the whole reload; the server keeps the last
  good map (`src/mapstore/loader.py:224-236`). A new bad entry therefore
  blocks all other changes silently.

### Proposal

- Limits on load: `system` at most 120 characters; `coverage`,
  `description_human` and `delegate_when` at most 1,000; no control
  characters except newline.
- A violating entry is dropped with a log line and finding code
  `entry_text_invalid`; the other entries load.
- Responses mark author text as data: an `entry_text` note in the tool
  descriptions and in the navigator prompt (`src/service.py:105-129`), and
  author fields grouped so a client can render them as quoted data.

### Acceptance criteria (tests)

- Over-long texts and control characters are refused with
  `entry_text_invalid`; the other entries still route.
- An entry whose coverage contains an embedded instruction appears in the
  answer only inside the field marked as data (part of T-30).

### Security impact

Limits prompt injection and spoofing through manifest text. Applies to
every entry, not only Flow's.

Source: [km-p12-entry-text-limits.md](km-p12-entry-text-limits.md)
