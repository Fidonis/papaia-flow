# papaia Flow add-on

papaia Flow as an add-on of the papaia platform (ADR 0074): workflows with
approvals, run identities brokered by the platform's Keycloak, folders with
separation of duties and an audit chain. The core provides Keycloak, the
reverse proxy and LibreChat; this bundle brings Flow's services and its own
PostgreSQL.

## Components

<!-- components:start -->
| Component | Version | Role | Image variable |
|---|---|---|---|
| [papaia Flow (control, API, ingress, worker, poller, egress, providers)](https://github.com/Fidonis/papaia-flow) | `0.3.0` | primary | `PAPAIA_FLOW_IMAGE` |
| [PostgreSQL 18.7 without gosu](https://github.com/Fidonis/papaia-flow) | `0.3.0` | sidecar | `PAPAIA_FLOW_POSTGRES_IMAGE` |
| [socat (identity provider link)](https://github.com/alpine-docker/socat) | `1.8.1.3` | sidecar | `PAPAIA_FLOW_LINK_IMAGE` |
| [Prometheus (metrics and SLO rules of Flow)](https://github.com/prometheus/prometheus) | `v3.17.0` | sidecar | `PAPAIA_FLOW_PROMETHEUS_IMAGE` |
<!-- components:end -->

## Networks

| Network | Members | Why |
|---|---|---|
| `${PAPAIA_PROJECT}-papaia-flow-net` (app) | flow-api (way in on 8080), flow-hook-relay (webhooks on 8080), flow-module-relay (alias `papaia-flow-api`), flow-link-in (events of add-ons, relayed to flow-ingress only), flow-idp-link, flow-model-link, flow-prefs-link, flow-audit-link; attached: nginx-proxy-manager, keycloak, librechat, me-web, model-gateway, prefs, papaia-audit | the only network shared with the core; the core's own services reach `flow.use`, `flow.me` and `flow.runs` here (ADR 0203) |
| `flow-link-ingress` (internal, `<base>.62.0/24`) | flow-ingress (`<base>.62.10`), flow-link-in | the relay of add-on events connects to that address of flow-ingress (ADR 0204) |
| `flow-model` (internal) | flow-worker, flow-model-link (alias `model-gateway`) | the worker reaches the model gateway only through the link (FL-32) |
| `flow-idp` (internal) | flow-control, flow-idp-link (alias `keycloak`), actions | flow-control reaches Keycloak only through the link (ADR 0055) |
| `flow-prefs` (internal) | flow-control, flow-prefs-link (alias `prefs`) | flow-control reads the notification preference from the core's `prefs` only through the link (ADR 0153) |
| `flow-audit` (internal) | flow-control, flow-audit-link (alias `papaia-audit`) | flow-control delivers the audit rows to the core's `papaia-audit` only through the link; TLS runs end to end (ADR 0132) |
| `flow-data`, `flow-commands`, `flow-workers`, `flow-redeem` (internal) | Flow roles | database, commands, worker protocol, secret redemption |
| `flow-p-files`, `flow-p-schedule`, `flow-p-http`, `flow-p-soap`, `flow-p-docs`, `flow-p-sql`, `flow-p-mail` (internal, isolated gateway, `<base>.21.0/24`, `<base>.22.0/24`, `<base>.24.0/24`, `<base>.25.0/24`, `<base>.26.0/24`, `<base>.27.0/24`, `<base>.30.0/24`) | one provider each, flow-egress (`<base>.21.10`, `<base>.24.10`, `<base>.25.10`, `<base>.27.10`, `<base>.30.10`), flow-prometheus | providers reach the outside only through flow-egress (T-06), which asks the exit of the platform for every tunnel: a target in the LAN (a database, an ERP) must be allowed there as well (ADR 0199); flow-prometheus scrapes them there (ADR 0098) |
| `flow-p-webhook` (internal, isolated gateway, `<base>.32.0/24`) | provider-webhook, flow-ingress, flow-egress (`<base>.32.10`) | the receiver delivers events to flow-ingress and fetches the key sets of `oidc` hooks through flow-egress only (ADR 0207) |
| `flow-webhook-in` (internal, isolated gateway) | flow-hook-relay, provider-webhook | the only way to the receiver; flow-doctor allows the receiver this one second network (ADR 0200, ADR 0207) |
| `flow-notice-out` (internal) | provider-http, flow-notice-out (profile `flow-notice`) | signed events to one approved receiver inside the installation, directly and never through the proxy (ADR 0120) |
| `${PAPAIA_PROJECT}-papaia-flow-p-link` (`flow-p-link`, internal, isolated gateway, `<base>.61.0/24`; profile `flow-link`) | provider-link (`<base>.61.21`), flow-egress (`<base>.61.10`), flow-worker, flow-ingress; attached by the core: `qdrant-mcp-tls` and `qdrant-ingest-tls`, each while its pairing counts | the link bridge leaves through flow-egress only, except for that core service, which it calls directly with the platform CA (`NO_PROXY`, ADR 0198), and for flow-ingress, where it redeems secrets and fetches files of the run (ADR 0228) |
| `flow-m-control`, `flow-m-api`, `flow-m-ingress`, `flow-m-worker`, `flow-m-poller` (internal) | one Flow process each, flow-prometheus | `/metrics` with a token per process (ADR 0081) |
| `flow-siem-out` (internal, isolated gateway, `<base>.50.0/24`) | flow-control, flow-egress (`<base>.50.10`) | the SIEM export, through the channel `siem` of flow-egress only (ADR 0098) |
| `${PAPAIA_PROJECT}-papaia-flow-egress` (`flow-outside`, internal) | flow-egress; joined by the platform: papaia-egress (alias `egress-papaia-flow`) | the only way out: flow-egress asks the exit of the platform for every tunnel (ADR 0131) |
| `${PAPAIA_PROJECT}-papaia-flow-modules` (internal, always) | flow-module-relay (alias `papaia-flow-api`) and the receiver of add-on events flow-link-in, Flow's only members; joined by other modules through `networks.join_addons`, e.g. the gateway of papaia Studio or a sender of events | other add-ons start runs as the person (ADR 0127, ADR 0173); add-ons post signed events (ADR 0204) |
| `flow-relay` (internal) | flow-api, flow-module-relay | the relay reaches flow-api only |
| `${PAPAIA_PROJECT}-papaia-studio-modules` (internal, offered by papaia Studio 0.3 and later) | joined by flow-api through `networks.join_addons` (optional); Studio's gateway is the other member | flow-api reads the person's Studio tasks and the apps of an approval step at `studio.api` (#129) |

`<base>` is `PAPAIA_FLOW_SUBNET_BASE`, the first two octets of a private /16
(default `10.231`, i.e. `10.231.0.0/16`). Every fixed subnet, fixed address
and proxy address of the bundle derives from it: the provider networks of
the profile `flow-link`
(`<base>.61.0/24`, flow-egress at `<base>.61.10`) as well. The installer asks
for it and accepts only `10.0`-`10.255`, `172.16`-`172.31` and `192.168`;
flow-egress gets the same base (`FLOW_EGRESS_SUBNET_BASE`) and does not start
without a valid one. Pick a range no other network of the host uses: Docker
refuses an overlapping range when the add-on starts. Docker keeps the range
of an existing network, so set the base before the first start, or stop the
add-on and remove its networks before changing it. `make check-bundle`
refuses a literal private address in the compose file or under
`integration/`.

No service publishes a port or uses the network of the host (`network_mode`
is `none` or absent; `make check-bundle` refuses anything else). Every container runs read only, without
capabilities (PostgreSQL and the key setup keep the few they need to hand
directories to their users), with `no-new-privileges`, memory limits and
rotated logs. Every image is pinned by version and digest; to use a mirror,
set the image variables to the mirror's names and keep `:version@sha256:digest`
([images](../../docs/operations/images.md)).

## Other modules: starting runs as the person

papaia Studio apps start workflows and send signals as the signed-in person
(Studio ADR-0071, FLOW-P01, ADR 0127). Flow side:

1. The relay runs whenever Flow runs; there is no profile to switch on
   (ADR 0173). `flow-module-relay` listens on `http://papaia-flow-api:8080`
   (and under its service name `flow-module-relay:8080`, the address of the
   catalog entry) in the network `${PAPAIA_PROJECT}-papaia-flow-modules`,
   is Flow's only member of it that forwards to flow-api, holds no key and no
   token, and forwards only
   the routes of [`contract/relay-routes.yaml`](../../contract/relay-routes.yaml) to
   flow-api (ADR 0162); every other path answers `404`. Each route of the API
   names the clients (`azp`) that may call it, from
   [`security/azp-allowlist.json`](../../security/azp-allowlist.json):
   a request without a person token answers `401`, a client not named for
   the route or a service account `403`. The same rule holds for every module.
   `POST /mcp/use`, the address of the catalog entry `flow.use`, names no
   clients: the pairing decides. A token without the audience
   `papaia-flow-use` answers `403` (`FLOW-RELAY-AUDIENCE`), and any other
   method there `405` (ADR 0221).
   `GET /healthz` is answered by the relay itself in the kit form
   (`{"status": "ok"}`). The relay also joins Flow's app network under the
   same alias, where the core's own services reach it: the task list of the
   personal area (`me-web`) and the probe of `papaia-ctl doctor` (ADR 0203).
   It speaks what the catalog names: plain HTTP in `standard`, also with the
   suite PKI set, and TLS under `kritis`, where it needs
   `FLOW_RELAY_CERT`/`FLOW_RELAY_KEY`.
2. Realm: the gateway client exchanges the person's token for the audience
   `flow` with the scope `aud-flow`, assigned by the platform's realm sync
   from a confirmed pairing (Flow's setup changes no foreign client, ADR
   0129). A token exchanged for `flow` is accepted by flow-api and the run
   records the person as `started_by`; Flow never exchanges it again. A
   token for another audience is refused.
3. The consuming module joins the network through the core, not with a
   hand-made external network: its manifest names Flow and the network
   under `networks.join_addons` (add-on contract generation 17 of the core):

   ```yaml
   requires:
     addon_api: [17]
     addons: [{name: papaia-flow, optional: true}]
   networks:
     join_addons:
       - addon: papaia-flow
         services: [<the module's service that calls Flow>]
         network: ${PAPAIA_PROJECT:-papaia}-papaia-flow-modules
   ```

   The core accepts the entry because the network is named, internal and
   carries the address of the catalog entry `flow.runs`
   (`address.service: flow-module-relay`); it joins only the listed
   services, and never Flow's app network. The module names
   `http://papaia-flow-api:8080` as the Flow API base of its targets
   (Studio: connector with `audience: flow`, egress targets on channel `flow`).

### Entry in the platform catalog

The manifest declares this interface once, under `exposes:`, as the entry
`flow.runs` of kind `rest` (ADR 0130). The core renders it into the platform
catalog; consuming modules read address, audience and operations from there.

| Operation | Route of flow-api | Effect | Highest data class |
|---|---|---|---|
| `start_run` | `POST /api/v1/runs` | write | confidential |
| `send_signal` | `POST /api/v1/workflows/{name}/signals` | write | confidential |
| `list_tasks` | `GET /api/v1/me/tasks` | read | personal |

The entry accepts persons only (`identity: [person]`), names the audience
`flow` and the address `flow-module-relay:8080`. The relay forwards the routes
of all three operations, and further routes for Studio apps and the assistant
(table below). The entry is an offer, not a permission: flow-api checks the
person's rights on every call.

| Route | Callers | Purpose |
|---|---|---|
| `GET /api/v1/me/tasks`, `GET /api/v1/me/tasks/summary` | Studio, assistant, Me | "Meine Aufgaben" and its count (`private, max-age=20`; polled every 30 s, a decision shows everywhere within 60 s) |
| `GET /api/v1/tasks/{task}` | Studio | the task with what the app shows: parameters, form schema, `app_ref` |
| `POST /api/v1/tasks/{task}/decision`, `POST /api/v1/tasks/{task}/form` | Studio | decision or form from a Studio app; assignment and self-approval are checked by Flow (403) |
| `GET /api/v1/workflows?startable=true&channel=conversation` | Studio, assistant | workflows startable from a conversation (ADR 0150) |
| `GET /api/v1/workflows?startable=true&channel=studio` | Studio, assistant | workflows the person may start from Studio: active, visible and startable for her, the rule of `POST /api/v1/runs` |
| `GET /api/v1/workflows/{name}/input-schema` | Studio, assistant | input schema of a workflow the person may start |
| `POST /api/v1/runs`, `GET /api/v1/runs/{run_id}` | Studio, assistant | start (input checked against the schema, else 422 `FLOW-RUN-INPUT-INVALID`) and state of a run, with the step a waiting run waits at (`waiting_step`, ADR 0236) |
| `POST /api/v1/workflows/{name}/signals` | Studio | signal to waiting runs |
| `GET /api/v1/studio-apps/{app}/workflows` | Studio | workflows the person may see with a step served by the app (ADR 0234) |
| `GET /api/v1/catalog-operations/{entry}/{operation}/workflows` | Studio | workflows the person may see with a step of the operation, each step with the app it fixes (ADR 0234) |
| `POST /api/v1/workflow-requests`, `GET /api/v1/me/workflow-requests`, `GET /api/v1/workflow-requests/{request}` | Studio | ask for a workflow as the person and read the state and reason of her own requests (ADR 0235) |

A module may send `X-Papaia-Origin-Label` ("Studio / <App>", one line, at
most 120 characters): a run keeps it as `origin` of its input, a decision
names it as the way in Flow's chain. An approval step served by a Studio app
declares `studio_app: {app_ref: <id>}`; its task lists with kind `studio_app`
and opens the app (`open_in` Studio target `task`, id `flow:task:<id>`).
In the editor the field "Studio app" of an approval offers only the apps
Studio answers for the signed-in person: the console exchanges her session
token for `papaia-studio` and reads `GET /api/v1/apps/catalog` with it,
never with a service account. Without Studio in the platform catalog the
field is locked (`FLOW-STUDIO-APP-LOCKED`); Studio stopped or not answering
offers nothing (`FLOW-STUDIO-APPS-UNAVAILABLE`) and keeps an app already
chosen.
`make check-manifest` validates the section with the manifest suite of
papaia-kit.

### Studio

flow-api reaches papaia Studio for both readings above (the person's tasks
and the apps of an approval step) at the catalog entry `studio.api`, which
Studio 0.3 and later declare at its gateway. The gateway is the only member of
the network Studio offers, `${PAPAIA_PROJECT}-papaia-studio-modules`; Flow's
manifest joins flow-api to it under `networks.join_addons` with
`optional: true` (generation 22), so a platform without Studio joins nothing
and warns of nothing. Studio's gateway joins `papaia-flow-modules` in turn, so
the two add-ons dock onto each other: the one started first may not find the
other's network yet. Start Flow again after Studio was installed
(`papaia-ctl addon stop papaia-flow` and `start`); without that, the task list
says "Studio ist gerade nicht erreichbar".

Flow's own authentication and permissions apply per person: the person needs
`start_workflow` on the folder of the workflow, for a signal as well.

## Audit in the stack

The bundle runs in the papaia stack only, so its compose file fixes
`PAPAIA_MODE=suite` for every Flow process (ADR 0132); the core sets no mode.
The audit store of the platform, `papaia-audit`, is the only place where
audit rows are read:

- every entry of Flow's governance chain and every operator action (kill
  switch, cancel, review, erasure) is written as one `papaia.audit/1` row
  into Flow's audit outbox, in the same transaction. The writer is
  `papaia-flow/<component>`, the source papaia-audit takes from the client
  certificate;
- flow-control delivers the rows in order to
  `https://papaia-audit:8443/v1/ingest` through `flow-audit-link` and deletes
  a row only after it was acknowledged. It presents the audit client
  certificate of the source `papaia-flow` and checks papaia-audit's
  certificate against the ingest CA of the core; TLS runs end to end, the
  link forwards TCP only;
- Flow has no route that reads audit rows: `GET /api/v1/audit` answers `404`
  (`forbidden_or_not_found`), run logs carry the journal only. Auditors read
  in the audit view of the platform.

The certificate comes from the core: `papaia-ctl audit cert papaia-flow`
writes `client.crt`, `client.key` (mode 0600) and `ca.crt`, the ingest CA,
into `$PAPAIA_CONFIG_DIR/infra/audit/clients/papaia-flow/`. flow-pki-init
mounts that folder read-only, reads the key with the `DAC_OVERRIDE` it holds
for the core's other key files, and copies the three files for uid 10001 to
`/run/flow/audit` of flow-control (`FLOW_AUDIT_CLIENT_DIR`), on every start:

1. Until the core issues the certificate at install and start, run
   `papaia-ctl audit cert papaia-flow` once.
2. Run `papaia-ctl addon start papaia-flow`. flow-pki-init copies the files;
   flow-control takes them at its next delivery, also while it keeps running.
   A replaced certificate (`audit cert` again) takes effect the same way.

When a start of the add-on found no folder, Docker created it empty for
root: run `audit cert` as root then, or remove the empty folder first.
Without the certificate Flow starts and works all the same; the rows wait in
the outbox. flow-control logs the missing files at its start, every failed
delivery logs `audit delivery failed: tls (... audit_client_missing)`, and the
alert `FlowAuditOutboxBehind` names the missing certificate as a cause once
the oldest row has waited longer than 15 minutes.

## Internal TLS from the suite PKI

With `PAPAIA_PKI_DIR` set (ADR 0128, contract `papaia.platform-pki/1`), the
core's `pki` component, an enterprise CA or your own tooling writes
`<PAPAIA_PKI_DIR>/papaia-flow/<service>/` for the services requested under
`pki:` in `papaia-app.yaml`. Then flow-db speaks TLS 1.3 and refuses network
connections without TLS, flow-control, flow-api and flow-ingress connect with
`verify-full`. Under `kritis` the relay for other modules and for Flow's tools listens on
`https://papaia-flow-api:8080` and flow-api's way in on `https://flow-api:8080`
(consumers verify both with `ca-bundle.crt`); in `standard` both speak plain
HTTP, as the platform catalog names them (ADR 0203).
flow-db, flow-api, the relay and `flow-link-in` request a server certificate;
flow-control and flow-ingress, which need only `ca.crt`, request a client
certificate they never present, because the core writes a directory only for a
server or a client certificate. The certificate of `flow-link-in` is mounted
into flow-ingress, which serves the events of add-ons behind that relay with
it under `kritis` (ADR 0204). The audit of the platform takes a certificate of its own
ingest CA only (see "Audit in the stack").
Each service mounts only its own directory, read-only. When `generation`
changes, flow-db reloads and the other services drain and restart. A missing
file stops the service. Unset, nothing changes. Certificates at the reverse
proxy (public CA or an edge provider's origin certificate) are not affected,
and Flow's own CA for providers and workers stays as it is.


`flow-prometheus` reads `/metrics` of flow-control, flow-api, flow-ingress,
the worker, the poller and the providers `files` and `schedule`, keeps 15 days and evaluates the SLO rules of
`integration/papaia-flow/prometheus/flow-slo.rules.yml`; each alert links to
`docs/operations/runbooks.md` of the Flow repository. Its web port answers
inside the container only:

```sh
docker compose -p papaia-flow exec flow-prometheus \
  promtool query instant http://127.0.0.1:9090 'ALERTS{alertstate="firing"}'
```

The series carry no person and no payload. A provider keeps its one
network: flow-prometheus joins it, follows no redirect of the provider and
bounds what it takes (ADR 0098). flow-egress is not scraped.

## Traces

flow-control and flow-worker export spans over OTLP/HTTP when
`PAPAIA_FLOW_OTLP_ENDPOINT` names an `https` collector; empty keeps it off
(OP-29). `PAPAIA_FLOW_OTLP_CA` names its CA file under `/certs`
(`$PAPAIA_CONFIG_DIR/certs`). A collector that asks for a sign-in gets HTTP
Basic with the user `flow` and the secret `PAPAIA_FLOW_OTLP_SECRET` (32 to 128
characters `A-Z a-z 0-9 _ -`). flow-pki-init writes it as a file for
flow-control and flow-worker, and for no other container. An address with a user, a secret, a query or a fragment is not used,
because addresses are logged. A new secret takes effect with the next start.
If the address, the CA file or the secret file is not usable, Flow starts and sends
nothing; the log says so once (`span export is off`).

With an endpoint a run is one trace of its own (ADR 0237): `flow.run`, its steps, the calls of models and
tools and the actions of providers, with durations, tokens, outcomes and
codes. No content, no person and no run number is sent. Workflow, steps and tools
in a folder at most one person reaches are sent as `other`. A collector that is
away, refuses or is full loses spans; no step waits for it.

Administrators switch the traces off in the console, for the installation
(*Einstellungen*) or for one workflow (its page), ADR 0240. Off holds at once,
also for runs that are going on or wait. What was sent before stays at the
collector.

With `PAPAIA_FLOW_RATINGS_SECRET`, which the telemetry add-on issues, people who see
the result of a run that used a model rate it with a thumb (ADR 0245). Only flow-control
holds this secret. What leaves is the trace id and the thumb, never a person.
Without it there are no thumbs.

The bundle brings no collector: the processes live on internal networks, and a
collector has to join the metrics networks of the two (`flow-m-control`,
`flow-m-worker`) as flow-prometheus does. The core is asked to provide it (CORE-P02, ADR 0098).

## Outbound

Nothing in this bundle has a route to the outside of its own. Providers
reach flow-egress only; flow-egress checks the target (hosts of approved
connections, blocked ranges, protected hosts) and then asks the exit of the
platform, `papaia-egress`, for a tunnel (`FLOW_EGRESS_UPSTREAM`,
`egress-papaia-flow:3128`). That exit has its own allow list for Flow, taken
from `networks.egress.allow` in `papaia-app.yaml`. It is empty as shipped:
a fresh installation reaches nothing outside.

To open a target, an administrator approves the connection in Flow **and**
the operator adds its host and port to `networks.egress.allow` of the
installed manifest and runs `papaia-ctl start`. This covers the hosts of
approved connections and the targets of `PAPAIA_FLOW_SIEM_TARGET`. A target
that only one of the two lists names stays closed. Refusals are in the log
of flow-egress with `"verdict": "denied"`, the class (`not_allowed`,
`protected_host`, `blocked_address`, ...) and the correlation id that the
exit of the platform logs as well:

```sh
docker compose -p papaia-flow logs flow-egress | grep '"denied"'
```

### Protected hosts

flow-control and flow-egress mount `$PAPAIA_CONFIG_DIR/security` read-only
and read `protected-hosts.yaml`, the list of source systems the platform
protects (for example the database of the ERP). It wins over every list of
Flow:

- a connection that names such a host, by name, by address or by an
  address the name resolves to, is refused when it is saved
  (`FLOW-PROTECTED-HOST`); the refusal is in the audit
  (`connection.protected_host_denied`);
- flow-egress refuses the host before every connection, also for a
  connection approved before the host was listed. A change of the list
  applies within ten seconds, without a restart.

The file must be readable by uid 10001. While it is missing, unreadable or
malformed, Flow refuses every outbound connection and every new connection
version (fail closed); `flow-egress` logs `"error_class": "protected_host"`
with the entry `unreadable-list`.

## SIEM

The governance chain is always copied to the volume `flow-siem`. For a SIEM,
set `PAPAIA_FLOW_SIEM_TARGET` to `tcp+tls://host:port` (syslog, RFC 5425)
and/or `https://host/path`. flow-control has no route out of its own; the
export goes through the channel `siem` of flow-egress on `flow-siem-out`.
flow-egress opens exactly the targets of this setting, never one that
flow-control names (ADR 0098). In the platform the target must also be on
the allow list of the exit (see [Outbound](#outbound)). TLS runs end to end,
checked against the target's name. Put the files into
`$PAPAIA_CONFIG_DIR/addons/papaia-flow/siem/`, readable by uid 10001, and
name them with their path in the container:

| Variable | Example | For |
|---|---|---|
| `PAPAIA_FLOW_SIEM_CA` | `/etc/flow/config/siem/ca.pem` | trust anchor of the receiver, also an intermediate CA |
| `PAPAIA_FLOW_SIEM_CLIENT_CERT`, `PAPAIA_FLOW_SIEM_CLIENT_KEY` | `/etc/flow/config/siem/client.pem`, `.../client.key` | mTLS towards the receiver |
| `PAPAIA_FLOW_SIEM_TOKEN_FILE` | `/etc/flow/config/siem/token` | bearer token of an `https` target (at least 32 bytes) |

The events follow `flow.governance.event/1` (ADR 0082). A receiver that is
down keeps its position; the alert `FlowAuditExportBehind` fires after five
minutes.

## Federated governance events

flow-control signs one `papaia.governance.event/v1` per chain entry and
anchor and delivers them into the volume
`${PAPAIA_PROJECT}-papaia-flow-federation` (ADR 0085, ADR 0099).
`PAPAIA_FLOW_INSTALLATION_ID` is the source id in every event: set it once
per environment and never reuse it. The receiver of the suite mounts the
volume read-only (files `0640`, group 10001) and takes the public key out of
band:

```sh
papaia-ctl addon run papaia-flow federation-key
# or
docker compose -p papaia-flow --profile actions run --rm flow-federation-key
```

`flow-federation verify DIR --key PEM` checks delivered files offline.

## Install

The installer of the core installs and starts the bundle; no file is edited
and nothing is created by hand in an administration interface (FLO-44-A1).

1. `papaia-ctl addon install papaia-flow` seeds the configuration and asks
   the questions of `env_prompts` (among them `OIDC_ISSUER`,
   `PAPAIA_FLOW_PUBLIC_URL`, `FLOW_HOST`, `PAPAIA_FLOW_TENANT`,
   `PAPAIA_FLOW_INSTALLATION_ID` and `PAPAIA_FLOW_BOOTSTRAP_ADMIN`, the
   Keycloak user id of the first administrator; ADR 0069). The database
   passwords are generated. `PAPAIA_FLOW_PUBLIC_URL` and `FLOW_HOST` take
   the address the core gives the host key `flow` unless another is entered,
   also in an install without questions.
2. `papaia-ctl addon start papaia-flow`.
   - Realm: the realm sync of the core creates Flow's clients, the roles
     `flow-member`, `flow-author`, `flow-reviewer`, `flow-admin` and the
     scopes `aud-flow`, `aud-papaia-flow-use` and `aud-papaia-flow-me` from
     the manifest. Flow writes nothing into the realm in the stack, and no
     realm token lies as a file on the host (FL-21, T58).
   - Audiences (ADR 0183): the relay of `flow.runs`, the console and the
     standalone edition use `flow`; the chat's MCP surface `use` (entry
     `flow.use`) uses `papaia-flow-use` and the personal area (entry
     `flow.me`) uses `papaia-flow-me`. The core allows one server per
     audience. flow-api accepts `flow` on every route and each of the other
     two only on its own surface (`/mcp/use`, the routes of the personal
     area); any other route answers `401` for them.
   - Pairings: `papaia-ctl pairing list` names those other modules need for
     Flow: `papaia-me` → `papaia-flow-me` (r, w, d), `assist-gate` → `flow`
     (r, w; workflow starts through the relay), `assist-gate` →
     `papaia-flow-use` (r, w; Flow's tools in the assistant), `papaia-work` →
     `papaia-flow-use` (r, and w to start workflows; Flow's tools in the
     workplace, which an administrator of the workplace also switches on
     there) and `papaia-me` → `papaia-flow-use` (r; the rights overview in
     "Meine Anbindungen").
   - The task list "Meine Aufgaben" of the personal area needs one more,
     `papaia-me` → `flow` (r). Without it the list shows no tasks from Flow.
     Confirm it on the host; the realm sync of the next start assigns it:

     ```sh
     papaia-ctl pairing approve --client=papaia-me --audience=flow --effects=r
     papaia-ctl start
     ```
   - Another module client of the relay (ADR 0232), only where its add-on is
     installed:

     ```sh
     papaia-ctl pairing approve --client=papaia-messenger-gate --audience=flow --effects=w
     papaia-ctl start
     ```
   - Reverse proxy: the core creates the proxy host of the host key `flow`
     from `integration.nginx` (generation 12); `papaia-ctl proxy list` names
     the host and its target `flow-api:8080` (see "Way in from the proxy").
3. `papaia-ctl addon run papaia-flow doctor` checks the installation without
   any credential (see "Doctor").
4. LibreChat: merge `integration/librechat/librechat.yaml` with the real
   Flow URL.

Keycloak's certificate must be valid for the name `keycloak` (the core's
internal certificate is). Egress of providers is checked on the host with
`flow-doctor --project papaia-flow`.

Outside the stack (development, the standalone delivery) `flow-idp setup`
and `flow-doctor --realm` bring and check the realm with an administration
token; see `docs/operations/idp-setup.md`. The bundle ships no action for
them.

### Way in from the proxy

flow-api opens a second listener for the core's proxy on port 8080
(`FLOW_API_EDGE_PORT`, network app). It passes the console (its pages under
`/`, the kit's files under `/_kit/` among them, the sign-in under `/auth/`
and the bundle under `/assets/`), `/api/`, `/mcp/` and
`/.well-known/security.txt` and `/healthz`. Readiness and the metrics
(`/readyz`, `/metrics`), every other `/.well-known/` address and every path
with a dot or an empty segment answer `404` (`FLOW-EDGE-NOT-SERVED`), and
websockets are closed. `/auth/` is limited to 10 requests per second per
client address with a burst of 20 (`429` `FLOW-API-RATE-LIMITED` with
`Retry-After`); the address is the last entry of `X-Forwarded-For`, which
the core's proxy appends. Without the console's client key flow-api serves
no console and the way in passes the API, the MCP surfaces and security.txt
only. The proxy forwards at most 2 MiB per request (`max_body`); the MCP
surfaces refuse a body above 1 MiB plus the JSON-RPC envelope themselves
(`413`). The ingress entry has no read timeout, so the proxy's default
applies; no operation under `/api/` waits on purpose, and a database
statement ends after `PAPAIA_FLOW_DB_STATEMENT_TIMEOUT_S` (60 s).

The listener follows what the core's proxy speaks, not whether a certificate
is there. The core forwards add-on ingress with plain HTTP and hands the
suite PKI (`PAPAIA_PKI_DIR`) to every add-on, so in `standard` the listener
speaks plain HTTP on the app network, also with the PKI set. Under `kritis`
it presents the server certificate of flow-api from the PKI, and flow-api
refuses to start without it. The host answers there only once the core
forwards with TLS to add-on interfaces (betrieb K-03). The main listener on
8444 keeps Flow's own certificate.

The same listener is the address of the catalog entry `flow.me` (ADR 0203),
and it passes `/healthz` (liveness in the kit form
`{"status": "ok"}`, no detail) for the probe of `papaia-ctl doctor`;
`/readyz` and `/metrics` stay closed.

### Webhooks

Senders' webhooks have a host of their own: the host key `hooks`
(`hooks.<domain>`, renamed with `INGRESS_HOST_HOOKS`; `papaia-ctl proxy
list` names it). The core's proxy forwards it to `flow-hook-relay` (ADR
0207), which passes `POST /hooks/<path>` to the receiver `provider-webhook`
and answers `404` to everything else. A body above 1 MiB gets `413`, a
sender above 20 requests per second (burst 40) `429` with `Retry-After`;
the sender is the last entry of `X-Forwarded-For`. A caller waits at most
for the answer of its run (ADR 0121, 30 s at most), below the proxy's read
timeout. The relay follows the transport of the way in above: plain HTTP in
`standard`, its suite certificate under `kritis`. Hooks with the profiles
`standard`, `hmac` and `oidc` work; `mtls` hooks are not served, since the
proxy ends TLS. A sender that checks certificates needs the name in the
certificate of the core's proxy and a DNS record for it.

A run started by a webhook, a schedule or an event acts as the declared
service account `svc-flow-events` (ADR 0209), the only one a workflow may
name in the add-on (`run_as: {mode: service, identity: svc-flow-events}`).
It has no realm role and no audience: its runs reach systems through
approved connections. An administrator grants authors the right `use` on it
and the persons who approve the slot `service_account` of a release the
right `assign`. Its owner and deputy are the persons of
`PAPAIA_FLOW_NOTIFY_OWNER` and `PAPAIA_FLOW_NOTIFY_DEPUTY`.

A workflow that reads the knowledge base without a person (template S5, a
summary of a new document for a team) acts as the declared service account
`svc-flow-knowledge` (ADR 0197). Its only audience is the one of the search
server, as the manifest names it, its only effect read; the core keeps its key, and
flow-pki-init copies it to the identities of workflows on every start. What
the operator sets up once:

1. the pairing of `flow-engine` with that audience and the effect `r`
   (`papaia-ctl pairing approve --client=flow-engine --audience=<audience>
   --effects=r`, then `papaia-ctl start`);
2. the read right on the watched collection for the account itself, a
   grant to `user:<user id>` with access `r`; the id is shown by
   `papaia-ctl service-account list` (see below);
3. in Flow the links of the ingester and of the search server approved
   (ADR 0197 names them), the
   right `use` on the account for the authors and `assign` for the persons
   who approve the slot `service_account`;
4. the bridge `provider-link` (profile `flow-link`) for the link of the
   search server, as in steps 3 and 4 of "Search of the platform" below.
   Release `scroll_collection` and `read_document` of that link first: the
   workflow reads with these two, not with `search_my_collections`. Without
   the bridge the first read fails with `no_endpoint`, and the run shows only
   `FLOW-STEP-FAILED`.

The grant names the account by its id. In papaia-manager it is a holder of
the type *person* with that id; the name
`service-account-svc-flow-knowledge` as a holder is read as a role and grants
nothing. The grant needs the marker `"holder": "user"` in its `doc_policy`, or
the search server skips it; papaia-manager and the search server's tool
`grant_access` set it. After the account was removed and created again, for
example by uninstalling and installing Flow, grant it again. On a collection
filtered by identity the account sees only the documents whose persons name
`service-account-svc-flow-knowledge`. Flow names no route class, so the
search server applies its default, `internal`, and refuses a collection
above it.

The account gets the audience while the core's profile `rag` serves the
search; without it the read is refused before anything is sent
(`FLOW-LINK-NO-RUN-TOKEN`). The search server of an add-on does not limit an
account to reading, so the account gets no audience there. After
`papaia-ctl service-account rotate svc-flow-knowledge`, restart Flow.

A workflow that calls an add-on with service-only actions acts as the declared
service account `svc-flow-mail` (ADR 0239). It has no realm role and no audience
in the manifest: the add-on names the account among its callers, and Flow asks
for a token only for an entry that admits it, and never in a test run. The
core keeps its key like the one of `svc-flow-knowledge`, and flow-pki-init
copies it to the identities of workflows. Its owner and deputy are those of
`PAPAIA_FLOW_NOTIFY_OWNER` and `PAPAIA_FLOW_NOTIFY_DEPUTY`. The add-on sees the
account, not the workflow: who may name the account (`use`) and who fills the
slot `service_account` of a release (`assign`) decide who may act as it, so
grant both sparingly and switch `approvals.four_eyes` on where an author must
not assign the account of the own version. The address of the add-on must be
`https` (ADR 0227, open points); Flow sends the token to no `http://` address.

### Console

The console opens at `FLOW_HOST` after `papaia-ctl addon start papaia-flow`
(ADR 0147). The image carries the built console (`FLOW_CONSOLE_DIR`,
`/opt/flow-console`). flow-pki-init makes the client key of `flow-console`
once, in flow-api's own directory of the volume flow-pki
(`FLOW_CONSOLE_CLIENT_KEY`, read only by flow-api), and writes its public
JWK set to `$PAPAIA_CONFIG_DIR/addons/papaia-flow/keys/flow-console.jwks.json`
(mode 0644, never through a link). The manifest declares that file under
`client_keys`; the core's realm sync registers it with `private_key_jwt`.
The client has no secret and signs in persons with the code flow and PKCE
`S256`. The browser goes to `OIDC_ISSUER` for the sign-in; flow-api reaches
the token and end-session endpoints of Keycloak inside (`keycloak:8443`).

The client's sign-in addresses come from the manifest key
`client_addresses` (contract generation 18): the core's realm sync sets the
redirect `FLOW_HOST/auth/callback`, the web origin `FLOW_HOST`, the
post-logout address `FLOW_HOST/` and the back-channel logout
`FLOW_HOST/auth/backchannel-logout` on the host of `integration.nginx`, and
nothing else. Nobody enters an address in the realm, and Flow holds no realm
token in the stack (FLO-44-A1). A core that does not serve generation 32
refuses the add-on (`requires.addon_api: [32]`). The realm sync reads the key
files when it runs; `papaia-ctl addon start` runs it after flow-pki-init has
written them. `papaia-ctl addon upgrade` runs no realm sync: afterwards
`papaia-ctl realm keys apply papaia-flow` registers the keys once.

### Delegations

A person grants Flow the delegation `flow.run` once, on the grant page
`flow:delegation` (`FLOW_HOST/delegation`, ADR 0139). flow-control, the
holder of the delegation key, serves the page and its callback on its own
TLS port (`FLOW_DELEGATION_PORT`, 8448); the core's proxy reaches flow-api
only, and flow-api passes exactly `/delegation` and
`/auth/delegation/callback` there (`FLOW_DELEGATION_UPSTREAM`, ADR 0172).
The key lies in the volume `flow-delegation-key`, mounted read-only into
flow-control and never backed up; the sealed material lies in the database.
The manifest declares the delegation (`delegation` of the entry
`flow.runs`), so the realm sync keeps `offline_access` at `flow-engine`.

`flow-engine` signs in with `private_key_jwt` like the console: flow-pki-init
writes its public JWK set to `keys/flow-engine.jwks.json` next to the
console's file, and `client_keys` declares it. Without the registered key
Keycloak answers every request of the client with 401
(`invalid_client_credentials` in its events): no person can grant the
delegation, and no run acts as a person. `papaia-ctl realm sync --check`
names a declared client without its key.

The client `flow-engine` takes the grant at
`FLOW_HOST/auth/delegation/callback` and the silent sign-in of a test run at
`FLOW_HOST/auth/test-run/callback`, both with the code flow and PKCE `S256`;
the realm sync sets both from `client_addresses`, like the addresses of
`flow-console`. `PAPAIA_FLOW_PUBLIC_URL` names the same origin as
`FLOW_HOST`.

### Start from papaia-work

A person starts a workflow from a conversation in papaia-work once

1. the operator confirmed the pairing and applied it:

   ```sh
   papaia-ctl pairing approve --client=papaia-work --audience=papaia-flow-use --effects=rw
   papaia-ctl start
   ```

2. an administrator of papaia-work approved the server "Abläufe im Chat
   (Flow)" and its tools under *Anbindungen freischalten*; `run_workflow`
   writes, so papaia-work asks the person before each start;
3. the person may start the workflow in Flow. For a workflow that runs as the
   person who starts it they grant the delegation once at
   `<PAPAIA_FLOW_PUBLIC_URL>/delegation`; without it the start is refused with
   `FLOW-DELEGATION-REQUIRED`.

### Search of the platform

A workflow searches the collections of the platform (the template "Angebot aus
der Wissensbasis mit Quellen") through the bridge `provider-link`, which is off
by default:

1. The core pairs `flow-engine` with the audience of its search server
   (`papaia-ctl pairing list`). `flow link list` then shows the link of that
   server. The commands below use its name as `$LINK`.
2. A person with the role `flow-reviewer` releases the function
   `search_my_collections` of that link:

   ```sh
   flow link show "$LINK"
   flow link approve "$LINK" --digest sha256:... \
     --function search_my_collections --reason "search for offers"
   ```

3. Write the approved declaration for the bridge, readable for uid 10001:

   ```sh
   mkdir -p "$PAPAIA_CONFIG_DIR/addons/papaia-flow/link"
   flow link show "$LINK" --declaration \
     > "$PAPAIA_CONFIG_DIR/addons/papaia-flow/link/declaration.json"
   ```

4. Set in `$PAPAIA_CONFIG_DIR/addons/papaia-flow/.env`, with the full path of
   the folder of step 3, and start the add-on again. `<link>` is the name of
   the link, `<link_>` the same name with `_` for every `-`:

   ```sh
   COMPOSE_PROFILES=flow-link
   PAPAIA_FLOW_LINK_ADDON=<link>
   PAPAIA_FLOW_LINK_PROVIDER=<link_>
   PAPAIA_FLOW_LINK_DIR=/path/to/addons/papaia-flow/link
   PAPAIA_FLOW_LINK_SERVERS=<link>=https://qdrant-mcp-tls:8443/mcp
   PAPAIA_FLOW_LINK_BRIDGES=<link_>=https://provider-link:8443
   ```

After a changed declaration was approved, repeat steps 3 and 4. The search
runs with the rights of the person who starts the workflow
(docs/operations/links.md).

### Person directory

flow-control reads the persons of the realm (name, groups, roles, whether the
account is active) every 5 minutes with a client of its own,
`flow-directory` (ADR 0061). **The platform does not create this client**:
its accounts never hold a right on Keycloak's administration API. Flow runs
without it. flow-control says so once at its start, and
`papaia-ctl addon run papaia-flow doctor` shows it as a note.

Without the directory:

- **Notifications reach nobody.** Flow looks up recipients and their mail
  addresses in the directory. Tasks still appear in the console and in the
  personal area.
- **No workflow that writes, sends or deletes can be submitted.** It needs a
  deputy who is an active person (`FLOW-DEPUTY-REQUIRED`), and Flow knows no
  person as active. Workflows that only read are not affected. Set the client
  up before authors start.
- **No deputy can be chosen in the personal area.** The search finds nobody.
- **A person who leaves causes no follow-up.** No task to hand over their
  folders or to change the secrets they set, and delegations *to* them and an
  active break-glass access do not end by themselves. Keycloak still keeps the
  person out: a disabled account gets no new token, the last one is valid for
  minutes, and runs in the person's name stop at their next token.
- A connection shared with a group only is refused in the run of a person,
  names of persons are missing, and an approval nobody can decide is not
  reported.

When a person leaves, the host command `flow-outage` does what is missing.
The person id is the `ID` of the user in Keycloak:

```sh
docker compose -p papaia-flow exec -T flow-control \
  flow-outage --actor "<your name>" --reason "<why>" lock <person id>
```

Flow refuses the person from the next request on. Delegations to them and an
active break-glass access end, and the tasks are created
(`flow access tasks`). flow-admin lifts the lock with `flow access host-locks`
and `flow access lift-lock <id> --reason ...`; see
docs/operations/idp-outage.md.

#### Setting the client up by hand

This is the operator's decision, because the account reads **every** user of
the realm, not only those who use Flow: user name, name, mail address,
attributes, groups, roles, sessions, and which kinds of credentials exist
(never a password). It cannot change anything and sees no clients and no
events. Flow keeps the id, names, mail address, groups, roles and the active
state.

1. Save the public key. The private key (`.pem`) stays in the volume:

   ```sh
   docker compose -p papaia-flow exec -T flow-control \
     cat /run/flow/idp-directory/flow-directory-jwks.json > flow-directory-jwks.json
   ```

2. Admin console of Keycloak, realm `papaia`, **Clients > Create client**:
   type OpenID Connect, client ID `flow-directory`. **Client authentication**
   on; of the flows only **Service account roles**. No address under **Login
   settings**. Save.
3. Tab **Credentials**: **Client Authenticator** `Signed Jwt`, **Signature
   algorithm** `ES256`. Save.
4. Tab **Keys**: **Use JWKS URL** off, then **Import**: archive format
   `JSON Web Key Set`, the file of step 1.
5. Tab **Service account roles > Assign role**, client roles: `view-users` of
   `realm-management`, nothing else.
6. Tab **Client scopes > flow-directory-dedicated > Scope**: **Full scope
   allowed** off, then **Assign role** with the same `view-users`. Without
   it Keycloak answers 403.
7. Check it:

   ```sh
   docker compose -p papaia-flow exec -T flow-control flow-control reconcile-directory
   ```

   The line counts the persons or names the reason. flow-control itself
   follows within 5 minutes, then the doctor shows `OK    directory`.

The realm sync of the core leaves the client as it is and names it in a note.
Once persons are recorded, a missing client is a fault: locks no longer
arrive, flow-control warns in every round and the doctor reports an error.
Removing the add-on does not delete the client.

### Test runs

A test run of the console needs no delegation (ADR 0179). While the person is
signed in, flow-api sends the browser once to Keycloak for `flow-engine` with
`prompt=none` and scope `openid`; Keycloak answers without a sign-in page at
`FLOW_HOST/auth/test-run/callback`. flow-control redeems the code with the key
of `flow-engine` and holds the access token in memory for the test run only,
never longer than the token lives (240 s; 60 s in the test profile). An
offline session is refused and revoked. If Keycloak asks for a sign-in
(`login_required`), the console asks the person to sign in again and starts
nothing. `PAPAIA_FLOW_DELEGATION_IDLE_DAYS` and
`PAPAIA_FLOW_DELEGATION_MAX_DAYS` carry the lifetime the installation set
with `papaia-ctl delegations lifetime`; empty, 90 / 180 days (under
`kritis` 7 / 30).

### Flow in the module list and in the manager

The entry `flow.console` of kind `ui` under `exposes:` puts Flow into the
platform catalog with name, description and version (FLO-49, PLT-31): the
module list and the manager show the tile "Flow" with the summary
"Wiederkehrende Arbeit nach festen Regeln" to persons with one of the four
roles, the administration at `/admin`, and the named targets `task`,
`tasks`, `run`, `workflow`, `form` and `delegation`. The address comes from
`FLOW_HOST`. The state (`running`, `stopped`) is set by the core on
`papaia-ctl addon start|stop`; `/healthz` of Flow feeds only the hint "does
not answer" of other modules and the doctor. Removing the bundle removes the
entry.

### Doctor

`papaia-ctl addon run papaia-flow doctor` (service `flow-doctor`,
`flow-doctor --bundle`) prints one line per check point and a summary; exit
0 when all are green:

| Check point | Green when |
|---|---|
| `catalog` | `$PAPAIA_CONFIG_DIR/platform/services.json` is readable and valid, lists `flow.console` and `flow.runs` of `papaia-flow`, state `running` |
| `roles` | the entry of Flow carries `flow-member`, `flow-author`, `flow-reviewer`, `flow-admin` |
| `realm` | the discovery document of the realm offers the scope `aud-flow` |
| `halt` | the halt folder of the core is there; a `halt.json` in it is readable |
| `directory` | the last reconciliation with the persons of the realm went through; without the client `flow-directory` a `NOTE`, see "Person directory" |

A `NOTE` is green. It mounts only the catalog folder, the halt folder and the
volume `flow-status` with the state flow-control reports, read-only, reaches
Keycloak through the link and holds no credential. The realm in full is the
core's to compare (`papaia-ctl realm sync --check`).

## Rauchtest

`papaia-ctl addon run papaia-flow smoke` (Dienst `flow-smoke`, feste
Argumente) prüft eine Installation im Stack mit derselben Liste, demselben
Protokollformat und demselben Rückgabewert wie `./flowctl smoke` der
Standalone-Ausgabe: 0, wenn alle Prüfpunkte bestanden sind, sonst 1.

| Prüfpunkt | Bestanden, wenn |
|---|---|
| Dienste bereit | flow-api antwortet, Datenbank und Verbindung zu Keycloak nehmen Verbindungen an |
| Bereitschafts-Endpunkte 200 | `/readyz` von flow-api ist 200; der Aussteller nennt sich in seinem Discovery-Dokument |
| API ohne Token 401 | ein Aufruf der API ohne Token wird abgewiesen |
| Prüfkonten eingetragen | `PAPAIA_FLOW_CHECK_ACCOUNTS` nennt drei Konten und die Kennwortdatei passt dazu |
| Anmeldung einer Person über den Code-Weg | jedes Prüfkonto meldet sich an der Konsole an (Code-Weg, PKCE `S256`) |
| Beispielablauf Webhook → Schritt → Freigabe durch zweite Person → Abschluss | A startet, B gibt frei (bei ausgeschaltetem Vier-Augen-Prinzip A selbst), der Lauf endet `succeeded` |
| Webhook ohne Token 401 | der Webhook ohne Sitzung oder Token wird abgewiesen |
| Zeitplan ohne Dienstkonto abgelehnt | `FLOW-SCHEDULE-NO-SA` |
| Selbstfreigabe abgelehnt | `FLOW-ACCESS-OWN-WORK` (Vier-Augen-Prinzip an) oder `FLOW-RELEASE-NOT-DESIGNATED` (aus) und `FLOW-APPROVAL-SELF` (an) oder `selbstfreigabe` (aus) |
| Prüfkette verifiziert | Governance-Kette und Anker sind unverändert |
| Bestand unverändert | Personen, Abläufe und Verbindungen zählen vorher und nachher gleich |

Hängt ein Prüfpunkt von einem anderen ab, der nicht bestanden ist, steht er
als „nicht geprüft“ mit „hängt ab von …“ und zählt als Fehler. Bei gestoppter
Datenbank ist „Dienste bereit“ mit `flow-db` nicht bestanden, alles Weitere
nicht geprüft. Die Zeilen im JSON-Format stehen im Protokoll des Containers
(Standardfehlerausgabe).

**Prüfkonten.** Der Rauchtest handelt als drei Personen des Plattform-Realms:
A reicht ein und startet, B prüft und gibt frei, C ist Datenverantwortlicher
des Prüfordners. Der Installer fragt sie als `PAPAIA_FLOW_CHECK_ACCOUNTS` ab
(drei Benutzernamen, durch Komma getrennt, in dieser Reihenfolge). Jedes
Konto ist eine Person nur mit Kennwort, ohne Rolle und ohne zweiten Faktor,
und Mitglied der Gruppe `flow-check` des Realms (und keiner anderen): Ihr
Token nennt die Gruppe mit vollem Pfad `/flow-check` (Client-Scope
`flow-groups`). Fehlt sie, ist „Anmeldung einer Person über den Code-Weg“
nicht bestanden mit „Token ohne Prüfgruppe /flow-check“. Der
Verzeichnisabgleich von flow-control gibt ihnen das Prüfrecht und sonst
nichts. Prüfobjekte bleiben im Prüfordner, den die Bibliothek ausblendet. Die
Aktion legt keinen Client, keinen Scope und keine Rolle im Realm an.

Die Kennwörter liegen in
`$PAPAIA_CONFIG_DIR/addons/papaia-flow/check/accounts`: drei Zeilen
`benutzer:kennwort` in derselben Reihenfolge, Eigentümer uid 10002 (der
Benutzer der Aktion), Rechte 0600, Ordner 0700. Nur `flow-smoke` bindet den
Ordner ein, schreibgeschützt; die übrigen Dienste laufen als uid 10001 und
können die Datei nicht lesen. Kein Kennwort erscheint in Ausgabe oder
Protokoll.

```sh
install -d -m 0700 -o 10002 -g 10002 "$PAPAIA_CONFIG_DIR/addons/papaia-flow/check"
install -m 0600 -o 10002 -g 10002 /dev/stdin \
    "$PAPAIA_CONFIG_DIR/addons/papaia-flow/check/accounts" <<'EOF_ACCOUNTS'
pruef-a:<Kennwort von A>
pruef-b:<Kennwort von B>
pruef-c:<Kennwort von C>
EOF_ACCOUNTS
papaia-ctl addon run papaia-flow smoke
```

Ohne Antwort auf die Frage oder ohne Datei ist „Prüfkonten eingetragen“
nicht bestanden und nennt, was fehlt.

Die Aktion erreicht flow-api und die Datenbank über `flow-data` und Keycloak
über die Verbindung `flow-idp-link`; den öffentlichen Aussteller fragt sie
dort unter seinem öffentlichen Namen. Ihr eigenes Verzeichnis in `flow-pki`
(`smoke`) enthält das Vertrauensbündel von flow-api, den öffentlichen Teil
des Ankerschlüssels und das Datenbankkennwort für die Prüfkette, die sie in
einer schreibgeschützten Sitzung liest. Sie startet keinen anderen Dienst.

## Triggers and blocks of other add-ons

flow-control reads the platform catalog of the core
(`$PAPAIA_CONFIG_DIR/platform/services.json`, mounted read-only as
`/etc/flow/platform`; flow-api mounts it as well, for the model routes only,
see "Models"). Every entry that declares operations or events is
listed as a proposed link within 60 s of `papaia-ctl addon install`,
`upgrade`, `start` or `remove`; after its approval each operation is a block
and each event a trigger (ADR 0136, `docs/operations/links.md`). Nothing is
copied into the bundle and no setting names an add-on. The directory
`$PAPAIA_CONFIG_DIR/platform` must exist before the bundle starts; the core
creates it when it renders the catalog. While `services.json` is not there
yet, flow-control changes no link; approvals outlast a restart.

A block that acts as the person (a search over the collections of the
knowledge base, for example) needs a run token for the audience of its
entry. flow-control asks for one only where the catalog names `flow-engine`
among the approved callers of the entry (`azp`), which the core renders from
the confirmed pairings (ADR 0196). With a core that renders `azp`, confirm the
pairing with
`papaia-ctl pairing approve --client=flow-engine --audience=<audience>
--effects=r` and run `papaia-ctl start`; the next render of the catalog
reaches Flow without a restart. Without the pairing the step fails with
`FLOW-LINK-NO-RUN-TOKEN` before anything is sent.

A tool server the core serves behind a TLS bridge of its own (an address
with a single service name) carries a certificate of the suite PKI. The link
bridge checks it against
`$PAPAIA_PKI_DIR/ca-bundle.crt` (mounted read-only, `FLOW_LINK_PLATFORM_CA`)
and nothing else (ADR 0198); without `PAPAIA_PKI_DIR` the step fails with a
message starting `tls:` and sends nothing. Restart `provider-link` after a new
CA.

## Providers of other add-ons

An add-on that brings a provider (OP-108; `flow provider init` writes one)
joins a network that this add-on creates and owns (ADR 0101). For each such
provider, pick a free private subnet outside Flow's own networks and run, on
the host (with `PAPAIA_FLOW_SUBNET_BASE` of the installation set, or
`--subnet-base`, so the check knows where Flow's networks lie):

```sh
flow-provider-networks \
  --compose <bundle>/docker-compose.yml \
  --egress <bundle>/integration/papaia-flow/egress.json \
  --subnet-base "$PAPAIA_FLOW_SUBNET_BASE" \
  --provider meter=10.231.40.0/24 \
  --override-out "$PAPAIA_CONFIG_DIR/overrides/addons/docker-compose.papaia-flow-providers.override.yml" \
  --egress-out "$PAPAIA_CONFIG_DIR/addons/papaia-flow/egress.json"
papaia-ctl addon start papaia-flow
```

`<bundle>` is this directory. The command is part of `papaia-flow-services`
and of the Flow image.

- The network `${PAPAIA_PROJECT}-flow-p-<name>` is internal, with an
  isolated gateway and the given subnet.
- flow-worker, flow-poller, flow-ingress and flow-egress (at `.10`) join it.
  flow-control, flow-api and the database never do.
- flow-egress gets a listener for the provider without any target. Targets
  come only from connections approved for that provider.
- `papaia-ctl addon start` applies the override because its name begins
  with `papaia-flow-`. Start the provider's add-on after this one.
- `flow-doctor --project papaia-flow` then checks the provider like Flow's
  own. Only Flow's containers count as peers, and a provider of another
  project must be labelled `operator`.
- The provider may have one second, internal network to services of its own
  add-on, such as a database. The add-on defines it with the label
  `de.fidonis.flow.network: <provider name>`; any container of Flow, of the
  core or of another add-on on it is an error (ADR 0229,
  `docs/providers/handbook.md`).
- Run the command again with every `--provider` to add or remove one;
  without any, it removes the override.

Then enrol the provider (ADR 0231). Make a directory only its owner may write,
outside `$PAPAIA_CONFIG_DIR/addons/papaia-flow`, and name it and the providers
in the `.env` of this add-on:

```sh
install -d -m 0750 /srv/papaia/providers
# PAPAIA_FLOW_PROVIDER_DIR=/srv/papaia/providers
# PAPAIA_FLOW_ENROL_PROVIDERS=meter
papaia-ctl addon run papaia-flow enrol-provider
```

- The action writes the certificate, its key, the CA certificates and the
  signing key of each provider into `<directory>/<name>`, readable by uid
  10001 only, and prints the endpoint and the public signing key for
  `flow provider register`; how an administrator signs in and enters it is in
  `docs/operations/connect-an-add-on.md`. It has no network; the key of the CA stays in the
  volume flow-pki.
- It refuses the providers Flow ships, a provider without a network of its
  own, and a directory in a volume, `$PAPAIA_CONFIG_DIR/addons` or the
  configuration of this add-on, the root of a file system, and a directory
  others may write. A disk mounted directly at the directory counts as such a
  root: name a folder on it. "bind source path does not exist" names a directory that is
  missing, or `egress.json` when `flow-provider-networks` has not run yet.
- The certificate lives 90 days. `flow-doctor` warns 14 days before the end;
  run the action again. Every run renews all the names on the list: stop and
  start the add-on of each of these providers afterwards. The signing keys
  stay. The certificates before stay valid until their own end.
- A name taken off the list withdraws nothing. To withdraw a certificate,
  revoke the serial the action printed, on the host:

  ```sh
  image="$(docker inspect -f '{{.Config.Image}}' papaia-flow-flow-control-1)"
  docker run --rm --network none --user 0:0 --cap-drop ALL \
    -v papaia-flow_flow-pki:/pki --entrypoint flow-pki "$image" \
    revoke <serial> --dir /pki/ca
  papaia-ctl addon start papaia-flow
  ```

  The start runs flow-pki-init, which hands the list to the services;
  flow-ingress and flow-control read it within a second and need no restart.
  They then refuse the provider: no events, artifacts or secrets. flow-worker
  does not read the list and still calls the provider, so stop its add-on as
  well. `papaia-flow` is the compose project of this add-on; use yours if it
  has another name.
- A folder with the name of a provider that holds anything but the files of an
  earlier run is refused and left as it is.

## Four eyes

Flow keeps no four-eyes setting of its own. Every approval of Flow follows
`approvals.four_eyes` of the core (ADR 0205), read from the platform catalog:

- `off` (the default): the person who asked approves alone - an author the
  own version (every slot the designation allows), the registering person a
  provider, the proposer a publisher key, lookup table, setting or channel,
  the creator a connection version, the activating person the break-glass
  access to payloads. Each such approval is flagged `selbstfreigabe: true`
  in the chain and in the platform row.
- `on`, and always under the profile `kritis`: a second person approves.
  Change it in the core with `tools/papaia-ctl settings set
  approvals.four_eyes on|off`.

Run approvals (`approval@1`) follow the setting too: with `off` whoever
started a run, or the person it acts as, may decide its approval step (flagged
`selbstfreigabe: true`); with `on` and under `kritis` they never do
(`FLOW-APPROVAL-SELF`).

## Works council

Without a policy file the installation has no works council; the suite's
forbidden purposes apply anyway. With one, copy
`integration/papaia-flow/codetermination.example.toml` to the add-on's
configuration directory, enter the categories of your Studio preset and set
`PAPAIA_FLOW_CODETERMINATION_FILE=/etc/flow/config/codetermination.toml`
(ADR 0073).

## Models

The step "Sprachmodell" (`llm@1`) calls language models only through the
model gateway of the platform (`http://model-gateway:4000/v1`) and only
by alias (ADR 0155):

- The manifest declares the aliases Flow uses under `models.needs` of the
  entry `flow.console`: `papaia-chat` (`chat`) and `papaia-structured`
  (`chat`, `json_schema`). At `papaia-ctl addon start` the core makes Flow's
  own key for exactly these aliases and writes it as `PAPAIA_MODEL_KEY` into
  the add-on's `.env`. flow-pki-init writes it as the file
  `/run/flow/flow-llm.key` into flow-worker's own directory (mode 0400, read-only
  mount); it is never an environment value of a container, and Flow never
  uses the master key.
- flow-worker reaches the gateway only through `flow-model-link` on the
  internal network `flow-model`; it stays off the shared network.
- The routes come from the model catalog of the platform (`models` of
  `services.json`): an alias may receive data up to its `max_class`. A
  workflow of a higher class is refused when it is checked
  (`FLOW-MODEL-CLASS`); a workflow whose alias the catalog does not list is
  kept from approval. Flow keeps no list of its own in the stack: flow-api
  (release check) and flow-control (claim) both mount
  `$PAPAIA_CONFIG_DIR/platform` read-only and read the same catalog again
  before every check and claim: a changed class or a new alias applies
  without a restart. While the catalog is missing or invalid no alias is
  known (no last version stands in): checks pin no route and claims are
  refused with `FLOW-LLM-ROUTE-REFUSED` until the core renders a valid
  catalog again.
- Every request names the data class of its run in the header
  `x-papaia-data-class` (the class of the workflow, never a value of the
  step's input); the gateway refuses a request above the class of the route
  as well. A refusal ends the step without repeat: above the route
  `FLOW-MODEL-CLASS` ("Die Datenklasse des Ablaufs liegt über der des
  Sprachmodells."), a class the gateway does not accept
  `FLOW-MODEL-CLASS-INVALID` ("Die Datenklasse des Laufs ist für das
  Modell-Gateway ungültig."), a route whose class the gateway does not know
  `FLOW-MODEL-ROUTE-CLASS-UNKNOWN` ("Das Modell-Gateway kennt die
  Datenklasse der Modellroute nicht."; bring the gateway's route file back,
  then retry from the step).
- An alias without `json_schema` gets `json_object` or no `response_format`;
  the answer is checked against the step's schema in Flow in every case.
  An answer outside the schema ends the step with `FLOW-OUTPUT-INVALID`
  ("Ausgabe ungültig"), without repeat.
- A gateway that does not answer is repeated by the step's settings; then
  the step ends with `FLOW-MODEL-UNREACHABLE` ("Sprachmodell nicht
  erreichbar"). One call waits at most `FLOW_LLM_TIMEOUT_S` seconds (180 in
  this bundle, 5 to 600).
- Without a cost header the cost of a call is unknown, not zero.

`PAPAIA_FLOW_LLM_GATEWAY_URL` left unset keeps the address above; empty
switches model steps off. An `.env` that sets the former address
`http://litellm:4000/v1` has to drop that line: on `flow-model` the link no
longer answers as `litellm`. The profile `kritis` refuses an `http` gateway:
there name the gateway's `https` address (ADR 0111) or leave it empty.

## Knowledge map

The manifest declares one entry, `papaia-flow.workflows`. It names no
workflow: `find_workflows` answers live with the asking person's rights
(ADR 0070). The `knowledge:` key belongs to contract generation 6.

The MCP surface `use` is the catalog entry `flow.use` (kind `mcp`, audience
`papaia-flow-use`, persons only). Its address is the relay
`flow-module-relay:8080/mcp/use` (ADR 0221), which every caller reaches: the
chat, papaia-work and the personal area on Flow's app network, papaia-assist
on the module network. The core derives the chat's tool server from the entry
and maps the audience into the chat's tokens, so the chat calls the surface
with the person's own token.

An address that changes counts as a changed tool server: after an upgrade
from a version whose entry named `flow-api`, an administrator releases Flow's
tools again in papaia-assist and approves the server again in papaia-work.
The entry declares every fixed tool of the surface, `find_workflows` (the
`key_tools` of the knowledge source) and the standard operations
`describe_access` and `check_access` among them.

The other way round, the block "Wissensquelle finden" asks the knowledge map
only as a person: a workflow that would ask it as its service account is
refused when it is checked (`FLOW-KNOWLEDGE-NEEDS-PERSON`, FL-33).

## Contract generations

The manifest requires `addon_api: [32]`, the generation of core 1.16.0. A core
that serves fewer generations reports the add-on as `INCOMPATIBLE` and names
the missing ones (`papaia-ctl addon check`). The comment under `requires:` in
`papaia-app.yaml` lists the generations the manifest uses with the meaning the
core gives them: 2 (network template), 4 (`actions`), 6 (`knowledge:`),
7 (`exposes:`), 8 (`personal_settings:`, `me-web`), 11 (`pki:`), 12 (add-on
ingress) and 32 (the neutral name of the model gateway, `model-gateway`).

## Personal area

The personal area of the platform (`me-web`) reaches Flow over the entry
`flow.me` of `exposes` (kind `me`): flow-api's way in on port 8080, base
`/api/v1/me/settings`, a token for the audience `papaia-flow-me` of a person
only (ADR 0183, ADR 0203). The entry names no scheme: the catalog gives
`http://flow-api:8080` in `standard` and `https://flow-api:8080` under
`kritis`, where the way in presents the certificate of the suite PKI and
`me-web` checks it against the platform CA. The bundle writes nothing into
the folder `personal-settings/` of the core. The task list of the person
comes over `flow.runs` from the relay on the app network.
The declaration `personal_settings:` follows version 2 of the contract
(ADR 0142): the groups `notifications`, `deputies` (role `delegation`) and
`workflows` ("Abläufe": start page greeting and default folder, ADR 0175),
a summary of seven categories with purpose and the retention taken from the
settings of the installation, the export with a fresh sign-in, and the
deletion of the notifications sent to the person. The export file is
described by the JSON Schema `contract/flow-personal-export.v1.schema.json`
(ME-10-A5). Flow's own route `/api/v1/me/workflow-settings` reads and
changes the same group, so a change made in one place shows in the other.

The deputy of a person is one record held by Flow for Studio and Flow
(N-08, ADR 0175): the personal area names it with a start (`from`) and an
end (`until`); Flow lists the person's approvals to the deputy within that
period only; Studio reads it with the person token of the reviewer over
`GET /api/v1/deputies/{sub}` (audience `flow`). The answer is only
`{deputy_sub, until}` of the deputy in force today, for the person and their
deputy; every other caller gets `404`. Each answer is one audit row
`deputy.read`. Beside the base,
`/api/v1/me/delegations` lists the delegations `flow.run` of the person and
revokes one with `DELETE /api/v1/me/delegations/{id}` (or `…/{id}/flow.run`)
without a fresh sign-in; granting stays on the grant page `flow:delegation`.
Nothing needs to be configured; the kit suite `me-v2` checks a test
instance:

```sh
uv run --locked papaia-kit conformance me-v2 deploy/papaia-addon/papaia-app.yaml \
  --url http://<flow-api>:8080/api/v1/me/settings --issuer <kit test issuer> \
  --audience papaia-flow-me --role flow-user --subject <person id>
```

Under `kritis` the address is `https://<flow-api>:8080/...`, as the catalog
names it. Run it against a test instance only: it writes one settings write that keeps
the values and deletes the notifications of the test person.

## Platform halt

flow-control and flow-worker mount `$PAPAIA_CONFIG_DIR/state` read-only at
`/run/papaia-halt` and read the state file `halt.json` of the platform there
(ADR 0134). While the halt is active no step starts, runs pause and starts
are refused; the operations manual (`docs/operations/emergency-stop.md`)
describes the effects.

The folder must exist before the bundle starts; the core creates it. The
bundle does not create it (a folder made by the container runtime would
belong to root and the host command could not write into it) and does not
start without it. An empty folder is no halt.

## Backup

The manifest lists every volume of the project under `volumes:` (contract
generation 13) with what it holds, and the core's `backup` reads that list
(ADR 0160). Every restore point holds `flow-pgdata` (database), `flow-pki`
(keyring of the secret store, certificate authority and keys; without it no
signature of the audit chain can be verified), `flow-files`,
`${PAPAIA_PROJECT}-papaia-flow-federation`, `flow-block`, `flow-siem` and
`flow-egress`. `flow-prometheus`, `flow-delegation-key` ("Vollmachten gelten
nach Wiederherstellung nicht"), `papaia-erasure` (local copy of the erasure
journal), `flow-journal` (socket of the journal service) and `flow-status`
(state for the doctor) are never backed up.

### Erasure journal

Each deletion of personal data in Flow (a run or a person erased on request,
the notifications a person deletes in the personal area) and each revocation
of a delegation writes one line to the journal `papaia-flow.jsonl` at the
core's backup target before it commits: the reference of the object and the
HMAC of the person under the installation key `erasure-hmac`, never content
(ADR 0160, ADR 0182).

The bundle mounts nothing of the backup target. The core creates
`erasure-journal/papaia-flow.jsonl` there and binds that one file into the
writer services of the add-on: `flow-lifecycle`, the service of the action
`erasure-replay`, and `flow-api`, the service behind the `me` entry, which
writes no line. `flow-lifecycle` runs as the account that owns the core's
configuration (`PAPAIA_FLOW_JOURNAL_UID`, which `addon install` takes from
`UID` of the core's `.env`), the only account that can write the file, and is the journal service: it holds the key, the local copy
(`papaia-erasure`) and the journal, and writes the lines flow-control hands it
over a socket in the volume `flow-journal`, which only the two mount.
flow-control holds neither the key nor the journal. While the journal service
does not answer, a deletion does not go ahead and the line of a revocation
waits in the database; while the backup target is away, the lines wait in the
local copy and are delivered later. Without the key the journal service does
not start, and without it flow-control does not start either.

### Restore

`papaia-ctl restore` and `rollback` run two reserved actions of the manifest
(contract generation 14) with the database up and before any Flow service
starts; `addon run` does not offer them:

1. `erasure-replay` applies every journal line after the last one the
   restored database knows. A journal that cannot be read in full keeps Flow
   down; the core retries on the next start. Without a journal at a backup
   target it reads the local copy, see below.
2. `post-restore` (service `flow-post-restore`) replaces the delegation key
   flow-control reads, ends every
   delegation of the restore point and halts every unfinished run that acts
   as a person with `identity_revoked`. Runs of service accounts go on. When
   the person grants a new delegation, their halted runs continue and can be
   decided. A delegation the person or a lock ended after the backup is ended
   again by step 1 with its reason; those runs stay halted, also after a new
   grant (ADR 0172). No step of the operator is needed beyond
   `papaia-ctl restore`.

**Without a journal at a backup target** (the core's profile `lifecycle` is
off, the default) every line lies in the local copy alone, the volume
`papaia-erasure`. `papaia-ctl restore` leaves that volume as it is, so
`erasure-replay` applies its lines again: deleted runs and notifications stay
deleted. `papaia-ctl rollback` and `restore --restart-clean` delete the volumes
of every add-on first, this one too. `papaia-ctl` says when the copy does not
reach far enough:

| Copy | Meaning |
|---|---|
| `complete` | every deletion since the restore point is applied again |
| `behind` | the copy ends before the state of the restore point |
| `missing` | no copy: `rollback` or `--restart-clean` deleted it, or this is a new host |

With `behind` and `missing` Flow starts, and runs and notifications deleted in
Flow since the restore point may be back. **Repeat those deletions.** The audit
of the platform names them, in the rows of `papaia-flow`: `run.erased` carries
the id of the run, `person.notifications_erased` the person, who deletes them
again in the personal area. No delegation comes back: `post-restore` ends them
all. But a run whose person had revoked the delegation after the restore point
continues once that person grants a new one.

A copy that is damaged or has a gap keeps Flow down. Bring back an intact copy
of the volume, or set it aside; nothing is deleted, and Flow then starts as
with `missing`:

```sh
papaia-ctl addon run papaia-flow journal-set-aside
papaia-ctl addon start papaia-flow
```

The audit of the platform records it as `restore.journal_set_aside` with the
new name of the file.

Turn the profile `lifecycle` on to keep the journal outside this host. It then
survives the loss of the host too.

## Upgrade

`papaia-ctl addon upgrade` keeps the volumes; flow-control migrates the
database on start before any other service connects. From the release with
ADR 0099 on, the start stops until `PAPAIA_FLOW_INSTALLATION_ID` is set.

From the release with ADR 0198 decision 6 on, the network of the link bridge
has a name (`${PAPAIA_PROJECT}-papaia-flow-p-link`) and the range
`<base>.61.0/24` instead of `<project>_flow-p-link` on `<base>.60.0/24`. The
upgrade creates the new network, moves provider-link, flow-egress, flow-worker
and flow-ingress onto it and removes the old one; nothing to do by hand. A
firewall or address plan that names the old range follows the move.

The network between the event relay and flow-ingress is now
`flow-link-ingress` with the range `<base>.62.0/24`. The upgrade creates it and
moves both containers onto it; the old network `<project>_flow-link-in` stays
behind unused and can be removed (`docker network rm`). An address plan or
firewall that lists Flow's ranges takes the new one in, and the range must be
free when the add-on starts.

The upgrade runs no realm sync. `papaia-ctl realm keys apply papaia-flow`
afterwards registers the public keys of `flow-console` and `flow-engine` in
the realm; from 0.1.0 it is needed once, since that release did not hand over
the key of `flow-engine`.
