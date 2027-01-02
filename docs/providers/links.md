# Links of add-ons

A **link** makes an application that an add-on brought into the platform
usable in workflows without writing a provider: the add-on declares what
happens in the application (**events**) and what can be asked of it
(**actions**), and Flow turns an approved declaration into trigger types and
step types. Decision record: [ADR 0115](../adr/0115-links-of-add-ons.md).

In the stack an add-on declares operations and events once, under
`exposes:` of its manifest, and Flow derives the link from the platform
catalog ([ADR 0136](../adr/0136-triggers-and-blocks-come-from-the-platform-catalog.md),
[operations](../operations/links.md)). The section `flow:` described below
is read only where Flow runs without the platform.

For anything a declaration cannot express — polling, streams, files, own
logic — write a provider ([handbook](handbook.md)).

## 1. Declare

The declaration is the section `flow:` of the add-on manifest
`papaia-app.yaml`. Schema:
`packages/flow-contract-core/src/papaia_flow_contract_core/documents/link.v1.schema.json`.

```yaml
flow:
  api: 1
  source: urn:papaia:addon:archive-standin   # must name the add-on
  events:
    - name: document.added
      version: 1
      title: {de: "Dokument hinzugefügt", en: "Document added"}
      delivery: webhook
      auth: hmac
      format: plain                # plain | cloudevents
      map:                         # plain only
        id: 'string(input.body.doc_id) + ":added"'
        subject: "string(input.body.doc_id)"
        data:
          document_id: "input.body.doc_id"
          title: "input.body.title"
      data_schema: integration/flow/schemas/document-added.v1.json
      data_class_hint: personal
  actions:
    - name: add_note
      version: 1
      title: {de: "Notiz anlegen", en: "Add note"}
      via: tools                   # tools | rest
      server: crm-tools
      tool: add_note
      identity: service            # person | service
      effect: write                # read | write | send
      # tags: [knowledge.store]    # optional: the action stores knowledge (ADR 0194)
      input_schema: {type: object, required: [customer, text]}
      output_schema: {type: object}
      data_class_max: personal
      timeout: 10s
```

Rules a declaration must meet, or it has no effect and Flow records
`link.invalid`:

- `source` is `urn:papaia:addon:<name of the add-on directory>`.
- `data_schema` is inline or a JSON file inside the add-on directory (no
  links, at most 256 KiB).
- An event with `format: plain` has a `map`; one with `format: cloudevents`
  has none.
- `via: tools` names `server` and `tool`; `via: rest` names `base_url`,
  `method` and `path`. A segment `{name}` of the path is filled from the
  required input field `name` as one percent-encoded segment (no `/`, `\`,
  control characters, `.` or `..`) and leaves the body (ADR 0227).
  `GET` and `DELETE` send the rest of the input as query (scalars only),
  the others as JSON body. Redirects are not followed; an answer is read up
  to 1 MiB. A REST action derived from the platform catalog names its entry
  as `server` instead of `base_url`, and may list `run_fields:
  [data_class]`, a field Flow fills with the class of the run; a section
  uses `base_url` (see "REST operations of the catalog" in
  docs/operations/links.md).
- `audience` on an action with `identity: service` is valid only with `via:
  rest` and `server` (a REST operation of the platform catalog whose entry
  offers service identities only, ADR 0239): the bridge then sends the run
  token of the service account for that audience, never a secret, and never
  over `http://`. Such an action asks for no connection secret. Only the
  derivation from the platform catalog may declare it: an add-on's own `flow:`
  section with it is no link (`link.invalid`, reason `run_token`).
- A string field of `input_schema` with `contentEncoding: base64` also takes a
  file of the run; the bridge fills it with the content. Its `maxLength`
  bounds the file (see "Files in an action" in docs/operations/links.md).
- An action with `identity: person` names an address `https://`: over
  `http://` the token of the person would travel readable (`link.invalid`,
  reason `clear_text`). Under the security profile `kritis` this holds for
  every action, and for the addresses in `FLOW_LINK_SERVERS`; the bridge
  refuses to start otherwise.
- `tags` is a closed list. `knowledge.store` says that an action with
  `effect: write` stores a document or text in a knowledge base of the
  system; the editor offers such actions under "Wissen ablegen". Flow keeps
  no knowledge store of its own (ADR 0194).
- `retry` defaults to `at_most_once`. Say `safe` only for an action that
  changes nothing, `idempotent_with_key` only when the application honours
  the header `Idempotency-Key`.

### Type names

Provider and capability names of Flow consist of lowercase letters, digits
and `_`. A link's types are therefore named

```
<add-on with - as _>/<name with . and - as _>@<version>
```

`archive-standin` with `document.added` version 1 is
`archive_standin/document_added@1`. Two names of one declaration that fall
together are refused. The event keeps its declared name (`document.added`)
as the `type` of the envelope.

### The map of a plain event

Each value of `map` is an expression of Flow's expression language
([definition reference](../../packages/flow-definition/README.md)). Its root
is `input`: `input.body` is the parsed JSON body, `input.headers` the
request headers in lowercase without the signature and credentials. `id` is
required and must give a non-empty string; `subject` and `time` are
optional; `data` is the event data checked against `data_schema`.

The `id` decides what a repetition is: Flow drops an event whose id it has
already seen for the same subscription within the deduplication window.
Build it from what identifies the occurrence (document and kind of change),
not from the time of sending.

## 2. Approve

flow-control reads `FLOW_ADDON_DIR/<add-on>/papaia-app.yaml` with its file
pass. A new or changed section is a **proposal**. Nothing of it is usable —
not in validation, not in a plan, not in the catalogue — until a second
person with the role that approves providers decided:

```sh
flow link list
flow link show archive-standin
flow link approve archive-standin --digest sha256:... --reason "reviewed the declaration"
flow link reject  archive-standin --digest sha256:... --reason "..."
```

A decision names the declaration it is about: `--digest` is the
`decision_digest` that `flow link show` printed with the declaration you
reviewed (in the API: `declaration_digest` in the body of `POST
/links/<add-on>/decision`). When the add-on changed its file in between,
the decision is refused with `FLOW-LINK-DECLARATION-CHANGED` and nothing is
decided; read the link again.

The proposer is the file; the person who approves is on the governance
chain (`link.proposed`, `link.decided`). While a changed declaration awaits
its decision the approved one stays in force.

States: `proposed` → `active` → `suspended` → `retired`.

## 3. Receive events

Give the link a signing secret (at least 32 random bytes, base64). The
value is read from a file or standard input, never from the command line,
and is never shown again:

```sh
head -c 32 /dev/urandom | base64 > signing.b64
flow link secret archive-standin --from-file signing.b64
```

Setting a new secret keeps the one before valid until the next change, so
the application can be switched over without a gap.

The application posts to flow-ingress (listener `FLOW_LINK_PORT`, behind
the TLS proxy):

```
POST /links/<add-on>/events/<event name>
webhook-id: <unique id of this delivery>
webhook-timestamp: <seconds since 1970>
webhook-signature: v1,<base64 of HMAC-SHA256(secret, signed content)>
```

The signed content is, as octets and in this order:

1. the value of `webhook-id`,
2. one full stop `.`,
3. the value of `webhook-timestamp` (decimal digits),
4. one full stop `.`,
5. `<add-on>/<event name>` exactly as in the path, for example
   `archive-standin/document.added`,
6. one line feed (the single octet `0x0A`),
7. the body exactly as it is sent.

```
m-4711.1795000000.archive-standin/document.added
{"doc_id": 12, "title": "Invoice 2026-17"}
```

The key is the signing secret as raw octets (the base64 value decoded), the
MAC is HMAC-SHA256, its 32 octets are written in standard base64 after
`v1,`. Add-on and event are part of what is signed: a delivery signed for
one event is refused for every other event and every other add-on. A
signature over `<id>.<timestamp>.<body>` alone (the profile of providers)
is refused.

The timestamp may differ from Flow's clock by five minutes. The body is at
most 64 KiB. Use a new `webhook-id` for every delivery and the same one
when a delivery is repeated: a delivery that was refused or quarantined and
arrives again within ten minutes gets the answer of the first time and
leaves no second entry.

| Answer | Meaning |
|---|---|
| `202` `{"status": "accepted"}` | handed to the subscriptions (`subscriptions` says how many) |
| `202` `{"status": "duplicate"}` | this event id was already taken |
| `202` `{"status": "ignored"}` | no active workflow listens |
| `202` `{"status": "quarantined"}` | the body does not map, or the data violates the schema; kept for a replay |
| `401` | no valid signature, the link has no secret, or there is no such add-on or event name; the answers do not differ and nothing is stored |
| `403` | signed, but a foreign `source`, an undeclared event or a link never approved; recorded without the body (`link.event_refused`) |
| `410` | the link is suspended (the event is kept) or retired (nothing is kept) |
| `413` | body too large |
| `429` | rate limit or backlog of a subscription; `Retry-After` says when |

Event data is foreign content. It carries `trust: untrusted` into the run
like the data of every provider, whoever signed it.

### Quarantine and replay

```sh
flow link quarantine archive-standin
flow link replay archive-standin <id>
```

A replayed event is handled against the declaration in force at that time;
if it still does not pass it stays in quarantine with the new reason.
Headers are not kept: a `map` that reads `input.headers` does not replay.
Quarantined bodies are deleted after 30 days.

## 4. Use in a workflow

`flow catalogue --origin link` lists the types of all active links with
titles, schemas, effect, identity and data class. Example
([examples/note-on-document.yaml](examples/note-on-document.yaml)):

```yaml
triggers:
  - id: added
    type: archive_standin/document_added@1
steps:
  - id: note
    type: crm_standin/add_note@1
    connection: crm
    input:
      customer: c-1
      text: "Document ${trigger.data.document_id}: ${trigger.data.title}"
```

An event can also wake a waiting run instead of starting one: give the
trigger a `signal` with a `correlation`, as for any provider trigger.

### Identity of an action

- `identity: person` — the step acts as the identity of the run: the
  bridge passes the step's token on, and the application's own rights for
  the account the token names decide. In a section of a person that is the
  person; in a run of `mode: service` it is the service identity (see
  [Identity of runs started by events](#identity-of-runs-started-by-events)).
  The token exists only for a link whose catalog entry names `flow-engine`
  among its approved callers (`azp`, the confirmed pairing `flow-engine` →
  audience; ADR 0196) or for an add-on the installation lists in
  `FLOW_OIDC_RESOURCES`, which wins; otherwise the step gets no call
  (`FLOW-LINK-NO-RUN-TOKEN`).
- `identity: service` — the step acts with one key of the application. The
  key is a secret of the step's `connection` (name `api_key`, or what the
  action names as `secret`) and reaches the bridge by one-time reference.
  Such an action is refused in a step that runs with a person's rights
  (`FLOW-REL-LINK-IDENTITY` at validation, `FLOW-LINK-IDENTITY` at the
  call): the application could not tell who acted.

### Identity of runs started by events

An event of an add-on has no person behind it, and neither has the run it
starts. Decision record: [ADR 0123](../adr/0123-identity-of-runs-started-by-events-of-add-ons.md).

- **Only `mode: service`.** A definition with `run_as.mode: caller` and a
  trigger of a provider or a link does not validate
  (`FLOW-IDENTITY-SERVICE-REQUIRED`). The run acts as its service identity
  from the first step on and never as a person -- not as the owner of the
  document, not as whoever caused the event. The owner in the event data is
  data, untrusted like all event data.
- **What the event carries is read first.** An add-on declares the metadata
  of the occurrence in the event (the archive: number, title, owner,
  correspondent, type, tags, link; never the text), so the usual chain needs
  no call back. The templates S2 and S4 read nothing in the archive.
- **One run, two kinds of credential.** In such a run both kinds of action
  are allowed in any step:

  | Action | What the application gets | Who it sees |
  |---|---|---|
  | `identity: service` | the key of the step's connection, by one-time reference | the application's own account for Flow (the wiki: `Papaia-flow`) |
  | `identity: person` | a token of the run's service identity, one audience, at most 300 s | the account named by the token (Keycloak: `service-account-<identity>`) |

  Neither action sees the other's credential. The refusal of ADR 0115 stays:
  a `service` action in a section of a person is refused.
- **Setting up a read as the service identity:** the link is a resource of
  run tokens (a confirmed pairing `flow-engine` → audience the catalog
  shows in `azp`, or `<add-on>=<audience>` in `FLOW_OIDC_RESOURCES`), the identity
  provider lets the client of the service identity obtain that audience, and
  the application gives the account of the service identity exactly the
  rights the workflow needs (for the archive: view, on the documents meant
  for Flow). Without the first, the step fails with
  `FLOW-LINK-NO-RUN-TOKEN` before anything is sent.
- **Audit.** A run started by an event has no starter; the run carries the
  event (`source`, `id`, `flowlink`), and the context assertion of every
  call that gets a run token names the workflow, its release and the subject
  of that token (the service identity's account).
  The application records its own account: the wiki's history names the
  wiki account, the archive's the service account.

### Data class

A workflow classified above an action's `data_class_max` does not pass the
release analysis (`FLOW-REL-LINK-DATA-CLASS`); a run above it gets no call
(`FLOW-LINK-DATA-CLASS`).

### Errors a workflow can catch

A step that flow-control refuses fails with the class `permanent`; the
reason is in `error.detail`:

| `error.detail.class` | `error.detail.code` |
|---|---|
| `link_suspended` | `FLOW-LINK-SUSPENDED` |
| `link_data_class` | `FLOW-LINK-DATA-CLASS` |
| `link_identity` | `FLOW-LINK-IDENTITY` |
| `link_action` | `FLOW-LINK-ACTION-NOT-DECLARED` |
| `link_token` | `FLOW-LINK-NO-RUN-TOKEN` |
| `link_changed` | `FLOW-CAPABILITY-CHANGED` (links of the platform catalog: the capability changed and is not approved yet) |
| `link_gone` | `FLOW-BLOCK-GONE` (links of the platform catalog: the entry was removed) |

`link_action`: the approved declaration does not, or no longer, hold the
action. `link_data_class` also answers a run whose data class Flow does not
know.

```yaml
- id: guard
  type: try@1
  steps:
    - {id: note, type: crm_standin/add_note@1, connection: crm, input: {...}}
  catch:
    - id: why
      type: set@1
      values: {reason: "${steps.note.error.detail.class}"}
```

## 5. Suspend, remove, bring back

```sh
flow link suspend crm-standin --reason "incident"
```

One administrator stops a link at once; resuming is `flow link approve` by
another person, with the `decision_digest` of the suspended link (the digest
of the approved declaration that comes back into force). `flow link show` names the affected workflows.

When the add-on directory or its `flow:` section is gone, flow-control
suspends the link (`link.suspended`, reason `removed`, with the affected
workflows). Events get `410`, steps fail with `link_suspended`. After the
grace time (seven days) the link is retired and its subscriptions end. An
add-on that comes back is a new proposal.

## 6. Run the bridge for actions

Actions are executed by the **link bridge**, one per add-on, hosted like a
shipped provider:

| Setting | Meaning |
|---|---|
| `FLOW_PROVIDER=link` | host the link bridge |
| `FLOW_LINK_ADDON` | name of the add-on |
| `FLOW_LINK_DECLARATION` | file written by `flow link show <add-on> --declaration` |
| `FLOW_LINK_SERVERS` | `name=url,...` for the tool servers the declaration names |
| `FLOW_LINK_PLATFORM_CA` | CA bundle of the platform PKI: the only trust anchor of `https` addresses inside the installation (a single service name); without it they get no call (ADR 0198) |

flow-control learns where each bridge listens from `FLOW_LINK_BRIDGES`
(`<provider name>=https://host:port,...`), read when a link is approved.
After a changed declaration was approved, write the declaration file again
and restart the bridge. The bridge reads the file once, when it starts;
what keeps a removed action from being called until then is flow-control:
a step whose action the approved declaration no longer holds gets no call
(`link_action`). An add-on with events only needs no bridge.
