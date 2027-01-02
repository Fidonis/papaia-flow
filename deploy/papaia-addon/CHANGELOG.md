# Changelog

All notable changes to the papaia Flow add-on bundle.

## [Unreleased]

### Added

- Two relay routes for Studio's gateway: `GET /api/v1/studio-apps/{app}/workflows`
  and `GET /api/v1/catalog-operations/{entry}/{operation}/workflows`, the
  workflows the person may see that use an app or an operation (ADR 0234).
  `GET /api/v1/runs/{run_id}` names the step a waiting run waits at
  (`waiting_step`, ADR 0236).
- Three relay routes for Studio's gateway to ask for a workflow as the
  person and to read her own requests: `POST /api/v1/workflow-requests`,
  `GET /api/v1/me/workflow-requests`, `GET /api/v1/workflow-requests/{request}`
  (ADR 0235). The write route needs an `Idempotency-Key`.

### Changed

- The traces Flow sends to `PAPAIA_FLOW_OTLP_ENDPOINT` are other ones (ADR
  0237): one trace per run with its steps, model and tool calls; every provider
  is the service `flow-provider`; HTTP requests, run numbers and folders are no
  longer sent. New: `PAPAIA_FLOW_OTLP_SECRET` for a collector that asks for a
  sign-in. An endpoint with a user, a query or a fragment, and a CA or secret file
  that is not usable, only switch the export off.
- Only flow-control and flow-worker send traces (ADR 0240). Providers get no
  setting of the collector any more, and only `provider-http` still mounts
  `/certs`. Administrators switch the traces off for the installation or for one
  workflow in the console.
- After `papaia-ctl restore` the traces are off until an administrator switches
  them on again under *Einstellungen* (ADR 0241).
- New: `PAPAIA_FLOW_RATINGS_SECRET`, the secret of Flow for ratings at the telemetry
  add-on (ADR 0245). Empty, as it is at first, results of runs cannot be rated.
- New: `PAPAIA_FLOW_DELETIONS_SECRET`, the secret of Flow for deletions at the telemetry
  add-on (ADR 0243). Set it where you set a collector: while it is empty, the traces of
  erased runs stay there until their own period ends.
- `provider-link` may use 512 MiB of memory (before: 256 MiB): it holds a file
  of the run while it hands it to an action (ADR 0228).

### Fixed

- `provider-link` calls flow-ingress directly (`NO_PROXY`), as every other
  provider does. Its requests went to flow-egress, which opens no way there,
  so the key of a connection could not be redeemed.
- The action `send_signal` declares the largest `run_id` as 2^53-1. The larger
  number did not fit the canonical JSON of the platform catalog, and the core
  stopped every add-on command with it (ADR 0238).
### Added

- The command `flow` works in the container `flow-api` without further
  settings: `flow login` with a browser and a code, then `flow provider` and
  `flow link` (ADR 0233). Needs core 1.16.2 for the scope of `flow-cli`.
- Another module client of the relay: it may call `POST /api/v1/runs` and
  `POST /api/v1/workflows/{name}/signals` as the person and no other route. It
  needs the pairing with the audience `flow` (w) that an operator confirms
  (ADR 0232, ADR 0238).
- The action `send_signal` takes `run_id`: the signal is then for this run of
  the person only. Whoever sends it handles the answer `409`
  `FLOW-SIGNAL-NOT-WAITING-YET`, since nothing repeats the action by itself
  (ADR 0238).
### Added

- The action `enrol-provider` and the settings `PAPAIA_FLOW_ENROL_PROVIDERS`
  and `PAPAIA_FLOW_PROVIDER_DIR`: certificate and signing key of a provider
  another add-on brings, issued and renewed without a command inside a
  container of Flow (ADR 0231).

## [0.3.1] - 2026-12-30

The images of papaia Flow 0.3.1; nothing to set up, no new setting. The bundle
needs core 1.16.0 or later, as 0.3.0 does. What the release fixes is in the
changelog of papaia Flow: the console keeps the session of a person who works,
a form names why it was refused, a busy host no longer ends a run at an
expression, and the test-set run of a model step starts on the review page.

## [0.3.0] - 2026-12-29

Version 0.2.0 was never published: this is the first release after 0.1.0 and
holds everything that was prepared for 0.2.0. The bundle needs core 1.16.0 or
later; upgrade the core first.

### Known issues

- **In the platform notifications reach nobody, until the operator sets up the
  client `flow-directory`.** Flow reads the persons of the realm with it, and
  the platform does not create it. Without it:
  1. notifications have no recipient; tasks still appear in the console and in
     the personal area;
  2. no deputy can be chosen in the personal area;
  3. a person who leaves causes no tasks (hand over folders, change secrets),
     and delegations to them and an active break-glass access do not end by
     themselves. Keycloak still keeps the person out. `flow-outage ... lock
     <person id>` in flow-control does the rest.

  Release 0.1.0 is affected as well; the standalone edition is not. Section
  "Person directory" of the README has the command and the steps to
  set the client up by hand. Fidonis/papaia-flow#57 replaces the client.
- **After the loss of the erasure journal a later restore can bring deletions
  back.** When the journal at the backup target begins anew while Flow keeps its
  database, the next deletions get numbers the database counts as applied, and a
  restore leaves them out without a message. Release 0.1.0 is affected as well;
  Fidonis/papaia-flow#59 and Fidonis/papaia-kit#115 track the fix.

### Added

- The webhook receiver (`provider-webhook`) and its way in
  `flow-hook-relay` under the host key `hooks` (ADR 0207). The core's proxy
  forwards `https://hooks.<domain>/hooks/<path>`; mtls hooks are not served.

### Changed

- **Flow's tools have a new address in the platform catalog** (ADR 0221):
  `flow.use` names the relay `flow-module-relay:8080/mcp/use` in place of
  `flow-api:8080/mcp/use`. papaia-assist sits on the module network only and
  could not resolve the old one, so none of Flow's tools worked there. The
  relay forwards `POST /mcp/use` for every client whose token carries the
  audience `papaia-flow-use`, which a confirmed pairing gives. **An
  administrator who had released Flow's tools before releases them again**: in
  papaia-assist each tool, in papaia-work the server "Abläufe im Chat (Flow)"
  under *Anbindungen freischalten*. Until then persons do not get them.
- **The model gateway is addressed as `model-gateway`** (contract generation
  32, Fidonis/papaia#1009). The add-on attaches `model-gateway`,
  `flow-model-link` forwards to it and answers under that name on
  `flow-model`, and `FLOW_LLM_GATEWAY_URL` defaults to
  `http://model-gateway:4000/v1`. The bundle needs core 1.16.0 or later
  (`requires.addon_api: [32]`): upgrade the core first. An `.env` that sets
  `PAPAIA_FLOW_LLM_GATEWAY_URL=http://litellm:4000/v1` has to drop that line.
- **The database runs from an image of its own**,
  `ghcr.io/fidonis/papaia-flow-postgres` (ADR 0220): PostgreSQL 18.7 of the
  official image without its helper `gosu`. The service `flow-db` runs as
  999:999 from the start, without root and without a capability. An existing
  database volume starts as it is. A mirror needs the new image, and an
  installation that sets `PAPAIA_FLOW_POSTGRES_IMAGE` itself moves to it. The
  31 exceptions for findings of `gosu` are gone.
- **The network of the link bridge has a name and a new range** (ADR 0198,
  decision 6): `${PAPAIA_PROJECT}-papaia-flow-p-link` on `<base>.61.0/24`
  (before `<project>_flow-p-link` on `<base>.60.0/24`; flow-egress now at
  `<base>.61.10`). The core attaches its TLS bridge `qdrant-mcp-tls` to it;
  provider-link calls that service directly (`NO_PROXY`) with the platform
  CA, everything else still through flow-egress. `addon upgrade` replaces the
  network by itself.
- The service account `svc-flow-events` for runs started by webhooks,
  schedules and events (ADR 0209): no realm role, no audience; owner and
  deputy are those of `svc-flow-notify`, whose questions now name both
  accounts. Without it the add-on refused every such workflow with
  `FLOW-SERVICE-ACCOUNT-UNDECLARED`.
- **Signing secrets of add-on events come from the core** (ADR 0204). The manifest declares `events.receive`
  with the relay `flow-link-in`; papaia-ctl renders every secret into
  `FLOW_EVENT_SECRETS` of the `.env`, flow-pki-init writes it into a file of
  flow-control (`FLOW_EVENT_SECRETS_FILE`), and the sender gets the
  receiver's address. For such a link the secret of `flow link secret` no
  longer counts; during a rotation the old secret counts until the window
  ends. `flow-link-in` joins the network `flow-modules`, which senders dock
  onto.
- **Events of add-ons reach Flow under `kritis`** (ADR 0204). The manifest
  requests a server certificate of the suite PKI for `flow-link-in`, so the
  core writes the receiver's address with `https` there; flow-ingress serves
  the listener behind the relay with it (`FLOW_LINK_CERT`, `FLOW_LINK_KEY`)
  under `kritis` only and keeps plain HTTP in `standard`. The relay stays a
  byte relay without a key.

### Fixed

- The service account `svc-flow-knowledge` for workflows that read the
  knowledge base without a person (template S5, #182, ADR 0197): the audience of
  the search server only, effect read only, owner and deputy those of
  `svc-flow-notify`. The core keeps its key; flow-pki-init copies it to the
  identities of workflows. Before, the template named an account the add-on
  did not declare and could not be released. The account gets the audience
  while the core's profile `rag` serves the search; README says what the
  operator still sets up.
- The bridge to the search of the platform (`provider-link`) starts, and the
  README says how to switch it on ("Search of the platform").
- `default_model` is set to `papaia-structured`, which the templates with a
  language model need.
- **The receiver of add-on events runs in an installation** (ADR 0204,
  Fidonis/papaia#621): the relay `flow-link-in` no longer sits in the compose
  profile `flow-links`, which nothing enables; it runs whenever Flow runs.
- **The event relay reaches flow-ingress at a fixed address** (ADR 0204,
  addendum): their network is now `flow-link-ingress` with the range
  `<base>.62.0/24`. The upgrade creates it and leaves the old network
  `<project>_flow-link-in` unused; an address plan or firewall that lists
  Flow's ranges takes the new one in.
- **The link bridge reaches the ingester's tool server** (ADR 0198,
  Fidonis/papaia#868): `qdrant-ingest-tls` is in `NO_PROXY` of
  `provider-link` and accepted by `flow-doctor` on its network, beside
  `qdrant-mcp-tls`.
- **Flow starts after a restore without an erasure journal at a backup
  target** (the core's profile `lifecycle` is off, the default): with core
  1.14.0 or later `erasure-replay` applies the deletions since the restore
  point from the local copy (volume `papaia-erasure`), so deleted runs and
  notifications stay deleted. After `papaia-ctl
  rollback` or `restore --restart-clean`, which delete that volume, and on a new
  host there is no copy: Flow starts too, and `papaia-ctl` says that deletions
  in Flow since the restore point have to be repeated. New action
  `journal-set-aside` for a damaged copy. See "Restore" in the README.
- **Flow starts after `papaia-ctl recover-snapshot`.** Release 0.1.0 does not
  know this command: `post-restore` fails there, and Flow stays down.
- The action `doctor` shows the person directory: a note while the realm has no
  client `flow-directory`, an error when the reconciliation fails. flow-control
  logs the missing client once instead of every five minutes. New volume
  `flow-status` (never backed up).
- **Delegations work in the platform.** `client_keys` declares the public key
  of `flow-engine` too (`keys/flow-engine.jwks.json`, written by
  flow-pki-init), and the realm sync registers it. Up to 0.1.0 the realm held
  no key for this client, Keycloak refused it with 401, nobody could grant
  the delegation and no workflow ran as a person. **After `papaia-ctl addon
  upgrade papaia-flow` run `papaia-ctl realm keys apply papaia-flow` once**:
  the upgrade writes the key file but runs no realm sync. A new installation
  needs no step, `papaia-ctl addon start` runs it. `papaia-ctl realm sync
  --check` names a declared client without its key.
- flow-api starts only with a `PAPAIA_FLOW_BOOTSTRAP_ADMIN` that is a
  Keycloak user id or empty (#20). An install without questions leaves
  `CHANGE_ME` there; 0.1.0 bound it as owner for good. Check the value before
  the upgrade; see "A first administrator that is no person" in
  docs/operations/recovery.md.
- `flow.me` names flow-api's way in (`flow-api:8080`, no scheme) instead of
  the main listener 8444 with Flow's own CA, so the personal area can call
  it: plain HTTP in `standard`, TLS of the suite PKI under `kritis` (#25,
  ADR 0203). `flow-pki-init` no longer mounts
  `$PAPAIA_CONFIG_DIR/personal-settings/module-ca` and writes no trust
  bundle there.
- `flow-module-relay` joins the app network as well (alias
  `papaia-flow-api`), so `me-web` and the probe of `papaia-ctl doctor`
  resolve the address of `flow.runs`; it listens with TLS under `kritis`
  only and answers `/healthz` in the kit form. The way in of flow-api passes
  `/healthz` (#24, ADR 0203).
- The README and the install notes name the pairing `papaia-me` -> `flow` (r)
  and the command that confirms it. Without it the task list "Meine Aufgaben"
  of the personal area shows no tasks from Flow.

## [0.1.0] - 2026-12-05

The first release of the bundle: Flow installed as an add-on of the papaia
platform, with its own database, egress, providers, metrics and maintenance
actions (`idp-setup`, `doctor`, `smoke`, backup and restore through the core).

### Added

- The smoke test ships with the bundle as the maintenance action `smoke`
  (`papaia-ctl addon run papaia-flow smoke`, service `flow-smoke`, fixed
  arguments; FLO-20, FLO-44-A1): the list of `./flowctl smoke` against the
  addresses of the stack, with the same titles, protocol line and exit code.
  The installer asks for three check accounts of the platform realm
  (`PAPAIA_FLOW_CHECK_ACCOUNTS`); flow-api and flow-control take them as
  `FLOW_CHECK_ACCOUNTS`, so the directory reconciliation gives them the check
  grant only. Their passwords lie in `check/accounts` of the add-on's
  configuration folder (uid 10002, 0600), mounted read-only into the action
  only. flow-pki-init writes the action's own directory `smoke` (trust of
  flow-api, public anchor key, database password for the read-only check of
  the chain). The bundle smoke of CI runs the action with throw-away accounts
  and once more with the database stopped. README section "Rauchtest".

- The manifest declares the sign-in addresses of `flow-console` and
  `flow-engine` under `client_addresses` and requires contract generation
  18 (`requires.addon_api: [18]`): the core's realm sync sets them on the
  host of `integration.nginx`, including the callback of the silent sign-in
  of a test run, `/auth/test-run/callback` (ADR 0179). Nobody enters an
  address in the realm any more.

- flow-api takes the decision clients of the manifest
  (`decision_clients: [flow-console]`) as `FLOW_DECISION_CLIENTS` and
  refuses a decision of any other client except the module clients the
  relay contract names for a decision route (FLO-30-A6). The value is fixed
  in the compose file; no setting of the installation widens it.

- One base for Flow's fixed networks (OPS-22, PLT-65-A6): every fixed
  subnet, fixed address and proxy address of the compose file and of
  `integration/papaia-flow/egress.json` derives from
  `PAPAIA_FLOW_SUBNET_BASE` (first two octets of a private /16, default
  `10.231`, so an installation that does not set it keeps its addresses).
  The installer asks for it with a pattern that accepts private /16 ranges
  only; flow-egress resolves `{subnet_base}` from `FLOW_EGRESS_SUBNET_BASE`
  and does not start without a valid base. A copy of the bundle with other
  subnets no longer fails with `could not bind` in flow-egress.
  `make check-bundle` refuses a literal private address and a reference to
  the base with another default; `flow-provider-networks --subnet-base`
  checks provider subnets against the networks of that base.
- The console (ADR 0147): flow-api gets the client key of `flow-console`
  (`FLOW_CONSOLE_CLIENT_KEY`, made once by flow-pki-init in flow-api's own
  directory) and serves the console of the image at `FLOW_HOST`. The
  manifest declares the public key under `client_keys`
  (`keys/flow-console.jwks.json`). The way in passes the console's pages,
  `/auth/` (10 requests per second per client address, burst 20) and
  `/assets/`; probes, metrics and other `/.well-known/` addresses stay closed.
- `decision_clients: [flow-console]` in the manifest and in the realm setup
  outside the stack (SE-48 b, ADR 0147): the console asks for
  `flow:approval.decide` for one decision at a time. flow-pki-init hands the
  public key of `flow-console` to flow-control's directory for that setup.

### Changed

- `flow-module-relay` and the network `${PAPAIA_PROJECT}-papaia-flow-modules`
  run whenever Flow runs; the profile `flow-modules` is gone (ADR 0173).
  The catalog entry `flow.runs` names an address that resolves in a default
  install, and a consuming module joins the network through the core key
  `networks.join_addons[].network` instead of a hand-made external network.
  The relay stays Flow's only member of the network; routes and callers are
  unchanged.

- `PAPAIA_FLOW_CONNECTIONS_CLIENT_SECRET` has a question in the manifest
  (empty while `PAPAIA_FLOW_CONNECTIONS_URL` is empty): the installer
  asked for it without a label. The bundle check fails on any `CHANGE_ME` of
  `.env.example` without a question.
- The smoke test answers the installer's questions from the manifest
  (`env_prompts`) instead of a fixed list and names any question it cannot
  answer; it runs on every pull request and every push to a milestone branch.

- The notification preference of the core reaches Flow in the stack
  (FL-25, FLO-38, PLT-84): `prefs` is attached, the link `flow-prefs-link`
  on the internal network `flow-prefs` is flow-control's only way there, and
  `FLOW_PREFS_URL` defaults to `http://prefs:8080` without a question (empty
  switches it off for a core without the profile `me`). The manifest
  declares the service account `svc-flow-notify` (role `prefs-read`,
  audience `papaia-prefs`, effect `read`); the core's realm sync creates it
  and `flow-pki-init` copies its key apart from the workflow identities. New
  installer questions `PAPAIA_FLOW_NOTIFY_OWNER` and
  `PAPAIA_FLOW_NOTIFY_DEPUTY`.
- Installation through the core installer without manual steps (FLO-44,
  FLO-49): `integration.nginx` is the ingress list of generation 12 (host key
  `flow` to `flow-api:8080`); the core creates the proxy host. The fragment
  `integration/infra/nginx/papaia-flow.conf` is removed.
- flow-api opens the way in for the core's proxy on `FLOW_API_EDGE_PORT`
  (8080): only `/api/`, `/mcp/` and security.txt pass. Plain HTTP in
  `standard`, as the core's proxy forwards add-on ingress, also with
  `PAPAIA_PKI_DIR` set; TLS of the suite PKI under `kritis` only, required
  there. The manifest requests a server certificate for `flow-api`.
- New catalog entry `flow.console` (kind `ui`) with the roles `flow-member`,
  `flow-author`, `flow-reviewer`, `flow-admin`; new installer question
  `FLOW_HOST` for its public address.
- The action `idp-setup` and the service `flow-idp-setup` are removed: in the
  stack the realm sync of the core owns the realm. No action reads a realm
  administration token from the host any more.
- The action `doctor` runs `flow-doctor --bundle`: catalog entry, roles,
  realm scope `aud-flow` and halt folder, without any credential.

- flow-control reads the platform catalog of the core
  (`$PAPAIA_CONFIG_DIR/platform`, read-only, `FLOW_PLATFORM_CATALOG`) as
  the one source of what other add-ons offer to flows (ADR 0136). The
  directory `integration/papaia-flow/addons`, its mount and the variable
  `PAPAIA_FLOW_ADDON_DIR` are removed; copied manifests are no longer read.
- The manifest requires contract generation 12 (`requires.addon_api: [12]`,
  core 1.10.0 or later) and names the meaning of every generation it uses;
  the undecided marker for the knowledge map is gone (ADR 0130).
- The offer `flow.runs` under `exposes:` is an entry of kind `rest` with the
  operations `start_run`, `send_signal` and `list_tasks`, address
  `flow-module-relay:8080`, audience `flow`, persons only. The fields of the
  earlier kind `flow_provider` (`url`, `auth`, `token_exchange`, `max_class`,
  `data_owner_group`, `consumable`) are removed.
- flow-egress has no route out of its own any more (ADR 0131): its outside
  network is the internal network `${PAPAIA_PROJECT}-papaia-flow-egress`,
  declared as `networks.egress` with an empty allow list, and every tunnel
  goes through the exit of the platform (`egress-papaia-flow:3128`).
  Uses add-on API generation 7 (`networks.egress`). Outside targets of approved connections
  and of the SIEM export must be added to `networks.egress.allow`.
- flow-control and flow-egress mount `$PAPAIA_CONFIG_DIR/security`
  read-only and refuse the protected hosts of the platform
  (`protected-hosts.yaml`); an unreadable list closes every outbound
  connection.
- Every image is pinned by version and digest (`name:version@sha256:...`) in
  `docker-compose.yml` and `.env.example`; a mirror keeps the version and the
  digest. PostgreSQL 18.7 (was 18.3) and socat 1.8.1.3 (was 1.8.0.3) replace
  images with known critical findings; both are patch updates.
- `flow-db` uses PostgreSQL 18.7 at the digest upstream rebuilt with the
  Kerberos and zlib fixes (`PAPAIA_FLOW_POSTGRES_IMAGE`, same version, new
  digest); an installation that sets the variable itself takes the new pin
  from `.env.example`.
- `PAPAIA_FLOW_POSTGRES_IMAGE` names the digest the tag `postgres:18.7` names
  now; upstream rebuilt only its linux/riscv64 image, so the images of
  linux/amd64 and linux/arm64 are unchanged.
- The bundle mounts nothing of the backup target and no longer asks for
  `PAPAIA_BACKUP_DIR` (core 1.10.0 refuses an add-on that does; ADR 0182).
  The core binds the journal `erasure-journal/papaia-flow.jsonl` into
  `flow-lifecycle` and `flow-api`. `flow-lifecycle` now runs all the time
  as the journal service, as the account of `PAPAIA_FLOW_JOURNAL_UID`
  (asked at install, taken from `UID` of the core's `.env`), with the new
  volume `flow-journal` (never backed up); flow-control starts after it.
  `post-restore` runs in `flow-post-restore`.
- The manifest declares the MCP surface `use` as the catalog entry
  `flow.use` (kind `mcp`, audience `flow`): the core derives the chat's
  tool server `flow` from it, and the knowledge source names that server
  and its operation `find_workflows`, which core 1.10.0 requires.
- The variables of the connection registry follow its name in core 1.10.0,
  `papaia-connect`: `PAPAIA_FLOW_CONNECT_URL`, `PAPAIA_FLOW_CONNECT_CLIENT_ID`,
  `PAPAIA_FLOW_CONNECT_CLIENT_SECRET`, `PAPAIA_FLOW_CONNECT_ALLOW_PLAINTEXT`,
  `PAPAIA_FLOW_CONNECT_CA_FILE`, `PAPAIA_FLOW_CONNECT_CLIENT_CERT` and
  `PAPAIA_FLOW_CONNECT_CLIENT_KEY` (were `PAPAIA_FLOW_CONNECTIONS_*`);
  flow-pki-init writes the client secret to `control/connect-client.secret`.
  The manifest attaches no `connect`: flow-control joins no shared network
  and the bundle has no link container to the registry yet (ADR 0108).

### Fixed

- The manifest requires add-on contract generation 20 (core 1.10.1,
  `papaia_compat: ">=1.10.1"`): core 1.10.0 lacks the audit client
  certificate of add-ons and the clients `papaia-flow-use` and
  `papaia-flow-me`, so it refuses the bundle instead of running it
  without them.
- `papaia-ctl addon install` of core 1.10.0 refused the bundle: `pki:`
  named `flow-control` and `flow-ingress` with neither a server nor a client
  certificate, and the core issues nothing else. flow-control now requests
  the client certificate it presents to the ingest of the platform audit
  with `PAPAIA_MODE=suite` (ADR 0132); flow-ingress, which reads only
  `ca.crt` of its directory, requests a client certificate it never
  presents, so that the core writes the directory.
- `PAPAIA_FLOW_PUBLIC_URL` takes its default from the core
  (`default_from_core: FLOW_HOST`), the address the core gives the host key
  `flow`: an install without questions no longer leaves it at `CHANGE_ME`.
- `papaia-ctl addon install` of core 1.10.0 refused the bundle because the
  relay and flow-api served the same audience `flow` (the core allows one
  server per audience). The relay keeps `flow` for `flow.runs`; `flow.use`
  now has the audience `papaia-flow-use` and `flow.me` the audience
  `papaia-flow-me` (ADR 0183). flow-api accepts each only on its own surface
  and `flow` everywhere. The personal area pairs `papaia-me` with
  `papaia-flow-me` (r, w, d) instead of `flow`; the assistant offers Flow's
  tools through the pairing `assist-gate` -> `papaia-flow-use` (r, w). The
  knowledge source names its target by the catalog id `flow.use`.
- `.env.example` no longer sets the keys the core owns (`PAPAIA_PROJECT`,
  `PAPAIA_CONFIG_DIR`, `PAPAIA_SECURITY_PROFILE`, `PAPAIA_PKI_DIR`,
  `PAPAIA_MODE`): they are named commented out only, and the manifest asks for
  none of them. The core passes its own values to every compose call of the
  add-on; the bundle smoke does the same.
- Audit rows reach `papaia-audit`. The bundle fixes `PAPAIA_MODE: suite`
  (the core sets no mode, so Flow wrote no row) and no longer names it in
  `.env.example`. The manifest attaches `papaia-audit`; the new link
  `flow-audit-link` reaches its ingest for flow-control on the internal
  network `flow-audit`, TLS end to end. flow-pki-init mounts the core's
  folder `infra/audit/clients/papaia-flow` read-only and copies the audit
  client certificate, its key and the ingest CA for flow-control
  (`FLOW_AUDIT_CLIENT_DIR=/run/flow/audit`); flow-control presents that
  certificate instead of the one of the suite PKI. Until the core issues the
  certificate at install and start, run `papaia-ctl audit cert papaia-flow`
  and `papaia-ctl addon start papaia-flow` (install notes). Without it Flow
  starts, its rows wait in the outbox, and `FlowAuditOutboxBehind` names the
  missing certificate. Rows name the writer `papaia-flow/<component>`.

### Added

- `PAPAIA_MODE` (ADR 0132): `suite` in the papaia stack. Flow then writes its
  audit rows to the audit of the platform and has no route that reads them;
  flow-control then needs `PAPAIA_PKI_DIR`.

- Halt of the whole platform (ADR 0134): flow-control and flow-worker mount
  `$PAPAIA_CONFIG_DIR/state` read-only at `/run/papaia-halt` and read
  `halt.json` there (`FLOW_HALT_DIR`). The folder must exist (the core
  creates it); the bundle does not create it and does not start without it.

- Section `personal_settings:` in the manifest (ADR 0124): groups
  notifications and deputies of a person for the settings area.
- Requires add-on API generation 4 and attaches `me-web`; `flow-pki-init`
  writes the public trust bundle of flow-api to
  `$PAPAIA_CONFIG_DIR/personal-settings/module-ca/papaia-flow.pem`.

- Profile `flow-notice` (ADR 0120): `provider-http` for notification
  channels with an approved internal target and the relay `flow-notice-out`
  to one receiver on the shared network, for example the assistant module;
  settings `PAPAIA_FLOW_NOTICE_UPSTREAM`, `_PORT`, `_NAME`, `_TARGETS`,
  `_CA`; alert `FlowNotificationSignatureRefused`. The provider has no leg
  of flow-egress.
- `flow-prometheus` (Prometheus v3.16.0, as pinned by the platform): reads
  `/metrics` of every Flow process over a metrics network of its own with a
  token per process, keeps 15 days and evaluates the SLO rules; each alert
  links to its runbook (ADR 0081).
- flow-prometheus also scrapes the providers `files` and `schedule` on their
  one network, with a token each, without redirects and with bounds
  (ADR 0098).
- SIEM export in the bundle: `PAPAIA_FLOW_SIEM_TARGET` and files in
  `siem/` of the configuration directory; flow-control reaches only the
  channel `siem` of flow-egress over the new internal network `flow-siem-out`
  (ADR 0098).
- OTLP span export of every process and provider, off until
  `PAPAIA_FLOW_OTLP_ENDPOINT` is set; no collector in the bundle (ADR 0098).
- Federated governance events delivered into the volume
  `${PAPAIA_PROJECT}-papaia-flow-federation`; action `federation-key` prints
  the public key for the receiver (ADR 0099).

### Changed

- `idp-setup` (ADR 0129): `flow` is bearer-only, `flow-engine` holds
  flow-control's IdP key and exchanges, no client policy is created and the
  retired `flow-downscope` and scope `flow` are removed; no foreign client
  is changed (`exchange_clients` is gone): while a client of another module
  still holds the scope `flow`, the scope stays and the action names the
  client (exit 1). On a core with the realm sync the action refuses to run
  and the core creates Flow's clients.

- `PAPAIA_FLOW_ANSWER_COMPUTED` is empty by default: computed answers to
  webhook callers are on under `standard` and off under `kritis` (ADR 0121,
  amended).

- `PAPAIA_FLOW_INSTALLATION_ID` is required (ADR 0099).

### Security

- flow-worker names the data class of the run in every request to the model
  gateway (`x-papaia-data-class`), so runs below the class Flow declares for
  an alias pass the gateway's class check; its refusals end the step with a
  named error (`FLOW-MODEL-CLASS`, `FLOW-MODEL-CLASS-INVALID`,
  `FLOW-MODEL-ROUTE-CLASS-UNKNOWN`) (FLO-45-A8, PLT-06-A3, ADR 0155).
- flow-api and flow-control read the model routes of the platform catalog
  again before every release check and claim, so a class lowered for an
  alias applies without a restart; a missing or invalid catalog leaves no
  route of the earlier version (FLO-45-A8, ADR 0155).

### Added

- First bundle: flow-control, flow-api, flow-ingress, worker, poller, egress,
  the files and schedule providers and PostgreSQL 18.3, hardened, without
  published ports (ADR 0074).
- Link container to the core's Keycloak, so flow-control never joins the
  shared network.
- Actions `idp-setup` and `doctor`; knowledge-map entry `papaia-flow.workflows`
  answered by `find_workflows`; LibreChat fragment for the MCP surface "use".
