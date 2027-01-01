# Links of add-ons

What another add-on offers to flows (events that start or signal a flow,
actions a flow can call) is a link. Nothing of a link is usable before a
person approved it (a second person while four eyes are on, see
[Four eyes](#four-eyes)).

## Declarations

In the stack the one source is the platform catalog of the core (ADR 0136):
flow-control reads `$PAPAIA_CONFIG_DIR/platform/services.json`
(`FLOW_PLATFORM_CATALOG`, mounted read-only) and lists every entry that
declares operations or events as a proposed link. Nothing is copied and
nothing is configured in Flow; no directory of copied manifests exists.

| In the catalog | In Flow |
|---|---|
| entry `paper.archive` | link `paper-archive` (`.` and `_` become `-`), proposed by `catalog:paper-archive` |
| operation `add_note`, version 1 | block `paper_archive/add_note@1` |
| event `document.added`, version 1 | trigger `paper_archive/document_added@1` |
| effect `delete` / `check` | rated as `write` / `read` in release and risk |
| entry without operations and events, user interfaces, standard operations | nothing |

- A new entry is a proposal within 60 s of the end of the command that
  rendered the catalog (the file is looked at every 30 s); no restart.
- An entry that is removed suspends its link: its blocks are no longer
  offered, `flow link show` names the workflows that use them, and a step
  that still calls one fails with `FLOW-BLOCK-GONE`. Seven days later the
  link is retired. An entry that comes back is a new proposal.
- An entry whose capability changed (operation, schema, effect, data class,
  audience, identity) is a new proposal. Until it is approved, a step that
  calls the changed capability fails with `FLOW-CAPABILITY-CHANGED` and
  nothing is sent; unchanged capabilities of the entry stay usable.
  Starting or stopping an add-on changes no capability.
- Rejecting the changed declaration approves nothing: the changed or
  withdrawn capability stays without a call (`FLOW-CAPABILITY-CHANGED`) and
  is not offered in the catalogue of blocks, while the link stays `active`
  for its unchanged capabilities. It is usable again when the add-on
  declares again what was approved (no decision needed) or when a later
  declaration is approved. `flow link show` lists under `types` what is
  usable at present.
- Migration from copied manifests: a link that was approved from a `flow:`
  section and is now declared by the catalog under the same name is a new
  proposal of `catalog:<link>`. Until a person decided on it, none of its
  actions is called or offered; plan one decision per link when the stack
  moves to the catalog. Events of such a link are still received against
  the approved declaration until the decision.
- An entry that cannot be a link (an id that has no link name or shares one
  with another entry, a name that collides, a schema that refers outside
  itself, an operation or event that cannot be named) gives no declaration
  and leaves one entry `link.invalid` with the reason in the governance
  chain. It proposes nothing, and it keeps nothing in use: when a link of
  that name was approved before, **all** its actions fail with
  `FLOW-CAPABILITY-CHANGED` and are not offered while the catalog declares
  the link so (the entry then carries `held: true`; `flow link show` and
  `GET /links/{link}` show the reason as `source_unsound` and no action
  under `types`). There is nothing to approve in Flow. Repair the source:
  remove the second add-on that shares the name, or install a version of
  the add-on whose entry is sound. With the next pass (30 s) the link is
  usable as approved when the catalog declares the approved state again,
  or it is a proposal when the declaration is new. Triggers of the link
  are still received against the approved declaration.
- A catalog file that is not valid changes nothing: the last valid state
  stays in use. The same holds for a file that is missing: when flow-control
  starts before the core has rendered the catalog it logs
  `platform catalog: no file yet` once and leaves every link as it is until
  the file is there; no approval is lost by a restart. An empty catalog that
  is there removes its entries. Flow's own entry is not offered as a block.

Stand-alone (no catalog) a delivery may still bring `flow:` sections (ADR
0115, docs/providers/links.md): flow-control reads
`<add-on>/papaia-app.yaml` below `FLOW_ADDON_DIR`. Where both name a link
the catalog comes first and the section is not read (logged once, outcome
`link.shadowed`).

```sh
flow link list
flow link show archive
flow link approve archive --digest sha256:... --reason "reviewed the declaration"
```

`--digest` is the digest `flow link show` printed for the declaration that
was read; a declaration that changed since is not decided
(`FLOW-LINK-DECLARATION-CHANGED`).

## Approval at the installation of an add-on

The administrator who installs an add-on can approve its declaration as
part of the installation (ADR 0122). The installer of the core
(`papaia-ctl addon install`) renders the catalog, waits until Flow shows the
proposal, prints what the link may do (events, actions, identity, data
class, address) and, after the confirmation (`--approve-flow-link` when
nobody can answer), sends:

```sh
flow link approve archive --at-install --digest sha256:... \
  --addon-version 1.4.0 --reason "installed with the add-on"
```

The call needs `flow-admin` and a person token of the installing
administrator; it names the digest and the version of the add-on that were
shown. Flow approves when the policy of the installation allows it:

| Setting | Add-on variable | Meaning |
|---|---|---|
| `FLOW_LINK_APPROVE_AT_INSTALL` | `PAPAIA_FLOW_LINK_APPROVE_AT_INSTALL` | "Freigabe bei Installation". `on`: the installation releases what the policy allows; empty or `off` (default, FLO-58): every entry stays a proposal until a person releases it. Refused `on` under `kritis` |
| `FLOW_LINK_INSTALL_MAX_CLASS` | `PAPAIA_FLOW_LINK_INSTALL_MAX_CLASS` | highest data class (`data_class_max`) of a function that writes or sends the installation releases; default `internal`. Reads and events are released up to the class they declare |
| `FLOW_LINK_INTERNAL_HOSTS` | `PAPAIA_FLOW_LINK_INTERNAL_HOSTS` | comma-separated service names inside the installation (one label, starting with a letter) a REST action may call and still be approved by one person; empty by default: every REST action leaves. An entry that is not a plain service name refuses the start |

The installation releases per function (ADR 0174, FLO-58-A2). A function
stays a proposal ("Vorschlag") when it writes or sends and has no data class
limit or one above the ceiling (`data_class:<name>`), or when it leaves the
installation (`egress:<name>`: `effect: send`, or a REST address whose host
is not one of the names in `FLOW_LINK_INTERNAL_HOSTS`: a domain, an IP
address or a number in any notation, or a name nobody listed); every other
function and the events are released. The whole entry stays a proposal
when the profile is `kritis`, the switch is off (`switched_off`) or a person
suspended the link (`suspended`). The answer names the reasons, what the
declaration widens against the approved one (`widened`), the functions
released (`functions`) and those that stay proposals (`kept`). An approval
is chained as `link.approved_at_install` with digest, version of the add-on,
person, `functions` and `kept`.

## Release per function

`flow link show` lists each function of the declaration with its state:
`released` (in force as declared), `requested` (a first person asked to
release it) or `proposed`. A link with a function still proposed stays
pending; what is released is usable, an earlier release of a changed
function stays in force until that function is decided. A decision releases
named functions only:

```sh
flow link approve archive --digest sha256:... --reason "read only" \
  --function find-document
```

Without `--function` the decision covers every function still proposed. A
rejection covers the whole pending declaration; what is released stays in
force. `POST /api/v1/links/{addon}/decision` takes the same choice as
`functions` (one to 64 distinct names, approvals only); a name the
declaration does not have or a function already released is refused.

## Four eyes

Who releases follows the four-eyes setting of the platform (ADR 0141,
ADR 0205, E-18): `approvals.four_eyes` in `platform/services.json`, always on under
`kritis`, off by default elsewhere; Flow keeps no setting of its own. A
catalog that is configured but not valid yet counts as on.

- **On**: the first person asks (the installer with `install-approval`, or
  a reviewer with `decision`), the link stays "proposed" with
  `awaiting: second_person`, and a second, other person releases with
  `flow link decide`. The person who asked gets `FLOW-LINK-SAME-PERSON`
  (403), in every role.
- **Off**: one person releases alone, whatever the data class of a
  function; the chain entry (`link.released` or `link.approved_at_install`)
  carries `selbstfreigabe: true`. The person who suspended a link may
  resume it.

The ceiling of the release at install (`FLOW_LINK_INSTALL_MAX_CLASS`) is no
person rule and stays: a function above it is not released at install, a
person releases it with `flow link decide`.

A request belongs to the declaration and the functions it was made for: a
new proposal or a rejection drops it, and while four eyes are on a second
person releases exactly the functions the first one asked for. A second
person who names other
functions asks anew and becomes the first person of those. `flow link show`
names the person who asked (`release_requested_by`) and the functions
(`release_requested_functions`).

The page "Einstellungen" of the console shows both settings in force under
"Freigaben": the four-eyes principle and the release at install, as
flow-control follows them (`GET /api/v1/admin/settings`, `approvals`). Each
change of either is a chain entry (`four_eyes.followed`,
`release_at_install.followed`) with the old and the new value.

An upgrade of the add-on with changed capabilities is a new proposal
and is checked against the whole policy again; nothing of an earlier
approval is inherited. An upgrade with the same capabilities has nothing to
decide. When the add-on is removed its entry leaves the catalog and Flow
suspends the link (seven days later it is retired).

## Events

flow-ingress listens for signed events on `FLOW_LINK_PORT` (8446). The
relay `flow-link-in` is the only way to it: it joins the shared network of
the platform and the network `flow-link-ingress` (`<base>.62.0/24`), where it
connects to the fixed address of flow-ingress (`<base>.62.10`), relays bytes
and holds no key.
In the add-on it runs whenever Flow runs; the development stack starts it
with the profile `flow-links`. Applications post to
`http://flow-link-in:8446/links/<add-on>/events/<event>`; flow-ingress
checks signature, age and repetition and asks flow-control for the signing
secret of the link. The signature covers the message id, the timestamp,
`<add-on>/<event>` and the body (docs/providers/links.md, "Receive
events"); an add-on or event nobody knows answers `401` like a wrong
signature.

A link derived from the platform catalog also takes events as the platform's
event contract has add-ons send them (papaia-kit `contract/events.md`, add-on
API generation 23): the Standard Webhooks signature over message id, timestamp
and body without the target (the core's secret belongs to this pair of entry
and receiver alone), `source` the entry id (`paperless.documents`) and `type`
`<entry id>/<event>@<version>` (`paperless.documents/document.added@1`). Any
other entry id or event is refused with `403` as before.

In the development stack the relay starts with its profile:

```sh
docker compose --profile flow-links up -d flow-link-in
```

A link whose secret the core does not provision (see below) gets it by hand:

```sh
flow link secret archive --from-file signing.b64
```

In the stack the core provisions the secret (ADR 0204, core 1.13.0): an
add-on that declares `events.send` gets the address
`http://flow-link-in:8446/links/<link>/events` and a secret, and papaia-ctl
writes every secret of Flow into `FLOW_EVENT_SECRETS` of Flow's bundle,
`<link>:<secret>` per link and, while a rotation window is open,
`<link>:<secret>:<previous>:<not after>`. flow-pki-init writes it into
`/run/flow/event-secrets` of flow-control at every start, and flow-control
reads the file again when it changes; for such a link the stored secret no
longer counts. `papaia-ctl events
list` shows the deliveries; `papaia-ctl events rotate --entry=<entry>
--consumer=papaia-flow` gives a new secret (start Flow first, then the
sender). The relay joins the network `flow-modules` too, which senders dock
onto. Under `kritis` the core writes the address with `https` under the
name `flow-link-in`, which the manifest requests a certificate of the suite
PKI for (`pki.services`). The relay passes the bytes through and holds no
key; flow-ingress serves the listener with that certificate
(`FLOW_LINK_CERT`, `FLOW_LINK_KEY`, mounted read-only from
`<PAPAIA_PKI_DIR>/papaia-flow/flow-link-in`) under `kritis` only and plain
HTTP in `standard`, where the core writes `http`. A missing certificate
file stops flow-ingress under `kritis`; a new generation restarts it. The
sender checks the certificate against the platform CA.

Without that certificate the listener speaks HTTP; the events are signed, not
encrypted. Publish it to applications outside the platform network only behind
the TLS proxy.

Events that match no approved declaration wait in quarantine:

```sh
flow link quarantine archive
flow link replay archive 17
flow link discard archive 17
```

`flow_link_events{state}` counts them; the alert
`FlowLinkEventsQuarantined` fires while one waits.

## Actions: the link bridge

The service `provider-link` (profile `flow-link`) executes the actions of
one add-on. It has one isolated network and leaves only through flow-egress
to the hosts of the approved connections of that add-on.

| Setting | Add-on variable | Meaning |
|---|---|---|
| `FLOW_LINK_ADDON` | `PAPAIA_FLOW_LINK_ADDON` | name of the add-on; flow-pki-init issues the certificate and the signing secret of the bridge for it |
| `FLOW_EGRESS_LINK_PROVIDER` | `PAPAIA_FLOW_LINK_PROVIDER` | name of the add-on as a provider (`flow link list`); flow-egress opens the way out under it |
| `FLOW_LINK_DECLARATION` | `PAPAIA_FLOW_LINK_DIR` | `declaration.json` in that directory, written by `flow link show <add-on> --declaration` |
| `FLOW_LINK_SERVERS` | `PAPAIA_FLOW_LINK_SERVERS` | `name=https://...,...` for the tool servers the declaration names; for a REST operation of the catalog it overrides the address of the catalog (ADR 0227) |
| `FLOW_LINK_DIRECT_PEER` | `PAPAIA_FLOW_LINK_DIRECT_PEER` | the one service name of the add-on when the core reaches it over a network of its own (below); only a catalog address with exactly this host is called direct, without the proxy. Empty: none is |
| `FLOW_LINK_PLATFORM_CA` | fixed (`$PAPAIA_PKI_DIR/ca-bundle.crt`, empty without `PAPAIA_PKI_DIR`) | the only trust anchor of `https` addresses inside the installation (a single service name, ADR 0198) |
| `FLOW_LINK_BRIDGES` | `PAPAIA_FLOW_LINK_BRIDGES` | read by flow-control: `<provider>=https://provider-link:8443` |
| `FLOW_PLATFORM_CATALOG` | fixed (`$PAPAIA_CONFIG_DIR/platform/services.json`) | read by flow-control: the platform catalog, the source of links in the stack; unset stand-alone |
| `FLOW_ADDON_DIR` | none (stand-alone only) | read by flow-control: directory of a delivery with workflow files, provider manifests and `flow:` sections |
| `FLOW_INGRESS_URL`, `FLOW_SIGNING_SECRET` | fixed | where the bridge redeems secrets of connections and fetches files of the run (ADR 0228) |

```sh
flow link show archive --declaration > integration/papaia-flow/link/declaration.json
docker compose --profile flow-link up -d flow-pki-init provider-link
docker compose up -d flow-control flow-egress
```

After a changed declaration was approved, write the file again and restart
the bridge. Under `kritis` every address in `FLOW_LINK_BRIDGES` and
`FLOW_LINK_SERVERS` must be `https`.

An `https` address whose host is one service name, such as the TLS bridge of
the search server `https://qdrant-mcp-tls:8443/mcp`, carries a certificate of
the platform PKI. The bridge checks it against `ca-bundle.crt` of the suite
PKI and nothing else (ADR 0198); dotted names keep the public trust store.
Without the bundle such an action gets no call and fails with a message
starting `tls:`; so does a certificate the platform CA did not issue for that
name, before the token is sent. The bridge reads the bundle when it starts:
restart `provider-link` after a new CA (`papaia-ctl pki rotate-ca`).

The bridge reaches the core's TLS bridges of the search server
(`qdrant-mcp-tls`) and of the ingester (`qdrant-ingest-tls`) on its own
network, not through flow-egress (ADR 0198, decision 6 and addendum): the
add-on names the network `${PAPAIA_PROJECT:-papaia}-papaia-flow-p-link`
(`<base>.61.0/24`), the core attaches each of them to it while its pairing
counts, and `provider-link` sets `NO_PROXY:
flow-ingress,qdrant-mcp-tls,qdrant-ingest-tls`; every other address still
leaves through flow-egress. `flow-doctor` accepts these two core services there
and refuses any other foreign member. Before, the network was
`<project>_flow-p-link` on `<base>.60.0/24`; `addon upgrade` creates the new
one and removes the old one by itself, and a firewall or address plan naming
the old range follows the move.

The compose file holds one bridge; a
second add-on with actions needs a copy of the service with its own
network (open point of ADR 0118).

### The service of an installed add-on

An add-on installed next to Flow that offers service-only actions to Flow's
service accounts (ADR 0239) is reached over a network of its own, not through
flow-egress (ADR 0198, addendum of 2027-01-01). What the core does: it
creates the network for the pair of Flow and the add-on, labels it
`de.fidonis.papaia.link` (`<module>:<add-on>`), makes it `internal` with the
driver option `com.docker.network.bridge.gateway_mode_ipv4=isolated` (and
`..._ipv6` when IPv6 is on) and gives it two members, `provider-link` and the
service of the add-on, which serves `https` with a certificate of the suite
PKI for its service name. It attaches the bridge to that network and puts
`https://<service>:<port>/` into the catalog. The bridge calls that address
directly with `ca-bundle.crt` and writes one line per call
(`"event":"link_direct"`, target, correlation id, outcome, status, bytes; no
token, no body). Only the service named in `PAPAIA_FLOW_LINK_DIRECT_PEER` is
called this way: an address you name in `PAPAIA_FLOW_LINK_SERVERS`, a catalog
address with another host and every address while the setting is empty keep the
proxy of the environment, which has no route to the service, so the step fails
as not connected and nothing reaches it.

What stays manual for each such add-on, as for every link:

1. Approve the link (`flow link approve <add-on> --digest ... --reason ...`, a
   second person while four eyes are on).
2. Set `PAPAIA_FLOW_LINK_ADDON`, `PAPAIA_FLOW_LINK_PROVIDER`,
   `PAPAIA_FLOW_LINK_BRIDGES` and `PAPAIA_FLOW_LINK_DIRECT_PEER` (the service
   name of that add-on as the catalog gives it) for the bridge of that add-on;
   one bridge serves one add-on.
3. Write the declaration: `flow link show <add-on> --declaration >
   integration/papaia-flow/link/declaration.json`.
4. Start `provider-link` and restart it after every changed declaration.
5. Give the service account `use` and `assign` (ADR 0152) and keep
   `approvals.four_eyes` on where an author must not assign it.

`flow-doctor` accepts the network when it carries the label, is internal and
isolated and has exactly two members, one of them the bridge and the other a
container of another compose project that names the add-on of the label (by
project, service or container name); a network made
with a plain `internal: true` is refused with the option named.

### Files in an action

A field an action declares as a string with `contentEncoding: base64` takes a
file of the run as well as Base64 text (ADR 0228). The add-on changes nothing;
the editor offers "Datei" with the files of earlier steps for such a field.
The example files the invoices of a mailbox, a PDF as well as a photo (JPEG),
with `upload_document` of the document archive; the whole workflow is
[docs/examples/file-invoice.workflow.yaml](../examples/file-invoice.workflow.yaml):

```yaml
- id: fetch
  type: mail/attachment@1
  connection: invoice-mailbox
  input: {message: "${trigger.data.ref}", index: "${item.index}"}
- id: file
  type: paperless_documents/upload_document@1
  input:
    file_base64: "${steps.fetch.output.artifact}"
    filename: "${steps.fetch.output.name}"
```

- **Which file.** Only an artifact of the run (ADR 0096); any other fails
  with `artifact_not_of_run` before the bridge is called. The value must be
  the reference alone, not text around it.
- **How large.** At most 25 MiB for all files of one call, and no more than
  the `maxLength` of the field takes as Base64. The server of the target may
  take less: a tool server built on the `mcp` library 1.30.0 refuses a request
  above 4 MiB, which is a file above about 3 MiB. The bridge cannot know that
  bound before the call; raise it at the target.
- **What stays.** The run record and the logs hold the reference, never the
  content. When the target gives the content back in its answer or its error,
  `[file content]` stands in its place.
- **Whose rights.** The target decides over the identity of the action, as
  for every other call.
- **Not in an address.** A field of the path or of the query of a reading
  method takes no file.

A `try` catches these errors; in all of them the target did nothing:

| Class | Message starts with | Meaning |
|---|---|---|
| `invalid_input` | `file_too_large: <field>` | above 25 MiB or above what the field takes |
| `invalid_input` | `file_too_large: <field>: the target takes no request of this size` | the server of the target refused the size of the request (413) before it read it |
| `invalid_input` | `file_not_handed_over: <field>` | the call does not come from a step of a run (a test run, a compensation) |
| `permanent` | `file_unavailable: <field>` | the file expired (24 h), changed, or the bridge has no way to flow-ingress |
| `retryable` | `file_unavailable: <field>` | flow-ingress did not answer |
| `retryable` | `busy` | files of other calls took more than half of the step's time or more than four minutes; the bridge hands over one call with files at a time |

Flow repeats a `retryable` error only for a step that names an
`idempotency_key`. A step without one is not repeated: the run is held
("Angehalten") and goes on when a person continues it. Inside a `try` the
`catch` runs instead of the hold, also for `busy` and `file_unavailable`: the
example then files nothing and tells the role `accounting`, who files that
invoice by hand. With `idempotency_key` a repeat after an unclear answer may
file a document twice in a target that does not know the key; the tool call
does not carry it. When the last attempt of such a step ends without a clear
answer, the run is held also inside a `try`, because the target may have
filed it (ADR 0157, addendum 1).

The bridge of an MCP server (`FLOW_PROVIDER=mcp`) does the same; it needs
`FLOW_INGRESS_URL`, `FLOW_SIGNING_SECRET` and `FLOW_SERVICE_CA` like the link
bridge.

### REST operations of the catalog

An operation the catalog declares `via: rest` is a REST action of its link
(ADR 0227): the bridge calls the declared method and path at the address of
the entry. That address is the one in `FLOW_LINK_SERVERS` under the link
name (`studio-api=https://...`), else the one flow-control reads from the
catalog and hands over with each call; without either nothing is sent. The
catalog address follows the file without a restart.

- **Path fields.** `{app}`, `{entry}` and the like are filled from the
  input field of that name, percent-encoded as one segment; the field
  leaves the body. The rest of the input is the JSON body, for `GET` and
  `DELETE` the query.
- **Class of the run.** When the input of the operation has a field
  `data_class`, Flow writes the data class of the workflow into it at every
  call. It is not part of the block's form, and a definition that sets it
  is refused.
- **As the person.** The call carries the person's token, exchanged for the
  audience of the entry while the pairing `flow-engine` → that audience is
  confirmed (ADR 0196), with the groups of the person. A step that acts as
  a service identity fails with `FLOW-LINK-PERSON-ONLY` before anything is
  sent, except for the one case below.
- **As a service account (ADR 0239).** An entry that offers service
  identities only, names an audience and names the account of the run among
  the callers it admits (`azp`, rendered by the core from the confirmed
  pairings) is called with the client-credentials token of that account for
  the audience, and never with the secret of a connection. The step must run
  as `service` under that account. An entry that offers persons too stays
  person-only, whoever it admits. A reading step of a test run never calls
  such an action: the right of use of the account is no release. The
  add-on sees the account, not the workflow; who may act as the account is
  decided by the rights `use` and `assign` on it and by the release of the
  workflow (ADR 0152), and an author may fill the slot `service_account` of
  the own version while `approvals.four_eyes` is off (ADR 0205). Flow does
  not enforce a second person here: set `approvals.four_eyes` on for an
  installation that wants one. A change of a pinned `env.*` value needs only
  the right `use` (an adoption), so name the variables that carry a mailbox
  or a recipient under `governed` in the environment file, which makes a
  change of them a release. The callers count while the catalog file is
  readable and valid; a missing or invalid file gives no token. A link
  declared by an add-on itself that names an audience for a service action
  is no link (`link.invalid`, reason `run_token`).
- **Idempotency.** The call carries `Idempotency-Key`, the step's declared
  key or `<run>:<step>:0`, the same in every attempt.
- **Clear text.** An `http://` address never carries the token of a person
  or of a service account (ADR 0239): in
  the profile `standard` the core renders module addresses as `http://`, so
  such a step fails with a message starting `clear text:` until the module
  is reached over `https` (for example a TLS front with a certificate of
  the platform PKI, named in `FLOW_LINK_SERVERS`). An `http://` address in
  `FLOW_LINK_SERVERS` stops the bridge at its start.
- **Test runs** never call a writing REST operation; a reading one is
  called once, as in a run.
