# Provider handbook

This handbook is for developers who connect a system to papaia Flow by
writing a provider. It covers the SDK `papaia-flow-sdk` (Python), the
template from `flow provider init`, the conformance suite
`flow-provider-test`, and how a provider is delivered.

A provider for another language follows the OpenAPI documents of the
contract (`packages/flow-contract-core/src/papaia_flow_contract_core/documents/`). The
conformance suite tests over HTTP, so it works for any language.

Requirement IDs refer to the specification: AR-35 (SDK), AR-60 (conformance),
AR-62 (artifacts), AR-64 (event ids), GW-56 (buffers), OP-107 (template).

## 1. What a provider is

A provider is a container that Flow talks to over mutual TLS. It has two
sides:

- **Provider side (`/v1`), served by you.** It answers the manifest, health,
  the connection check, action calls and, for pull triggers, polls.
- **Flow side (`/provider/v1`), served by flow-ingress.** The provider calls
  it for stream triggers, the back channel, artifacts and secret redemption.

Every body the provider sends to flow-ingress is signed (SE-91). Flow
registers the provider from its **manifest**: name, version, actions,
triggers and JSON schemas. A flow-admin registers it, and it is approved
before it becomes active (SE-96): by a second person while the four-eyes
setting of the platform is on, otherwise also by the registering person
(ADR 0205).

## 2. Start from the template

```sh
flow provider init meter --vendor "Example Works" --title "Meter readings" \
    --source https://git.example.com/meter --dir meter-provider
# or, without the Flow CLI: flow-provider-init meter --vendor ...
```

The generated repository:

| Path | What |
|---|---|
| `src/meter_provider/provider.py` | Your provider: decorated functions |
| `src/meter_provider/__main__.py` | Process entry: `serve`, `manifest`, `keygen` |
| `tests/test_conformance.py` | Conformance job: levels `core` and `pull`, current registration file |
| `integration/flow/providers/meter.yaml` | Registration file: the manifest (JSON is valid YAML) |
| `Dockerfile` | Built from `wheels/` without internet (B-02), runs as uid 10001 |
| `Makefile` | `wheels`, `venv`, `test`, `manifest`, `image`, `sign` |
| `.github/workflows/provider.yml` | Conformance job on every change, signing step on a version tag |
| `deploy/papaia-addon/` | Add-on bundle: `papaia-app.yaml`, `docker-compose.yml`, `.env.example` |

The template passes `core` and `pull` without any change (B-12). Keep it
that way while you replace the example action and trigger. After each change
to an action or trigger, run `make manifest`; the test fails while the
registration file is out of date.

## 3. Actions

```python
from dataclasses import dataclass
from typing import Annotated

from papaia_flow_sdk import ActionFailure
from papaia_flow_sdk.provider import Call, Provider

provider = Provider("meter", vendor="Example Works", license="MIT")


@dataclass
class ReadInput:
    meter_id: Annotated[str, {"minLength": 1, "maxLength": 64}]


@dataclass
class Reading:
    meter_id: str
    kwh: float


@provider.action(effect="read", retry="safe", title={"en": "Read meter", "de": "Zähler lesen"})
async def read(data: ReadInput, call: Call) -> Reading:
    kwh = await meter_api.read(data.meter_id)
    return Reading(data.meter_id, kwh)
```

- **Schemas come from the type annotations.** Supported are primitives,
  lists, dicts with string keys, unions and `None`, `Literal`, enums,
  `TypedDict` (with `NotRequired`), dataclasses, and `Annotated` with
  JSON-schema bounds. The SDK checks the input against the derived schema
  before your function runs: types, required fields, enums, lengths, ranges
  and patterns. A call that fails the check is answered `invalid_input`.
- **`effect`**: `read`, `write` or `delete`. It drives approvals and the
  works-council view, so be honest.
- **`retry`**: `safe` (Flow may repeat it), `idempotent` (repeat with the same
  idempotency key has no second effect) or `at_most_once`.
  - Within one process the SDK answers a repeated key from memory. Flow sends
    every attempt of a step with the same key, so the first answer stands. When
    your function stops before it sent anything to the target system, say so:
    `ActionFailure("retryable", "...", nothing_sent=True)`. That answer is not
    kept, and the next attempt runs your function again.
  - Across restarts your code must keep the key, usually in the target
    system: `call["idempotency_key"]`.
- **Errors**: raise `ActionFailure(error_class, message)`. The classes are
  `invalid_input`, `auth`, `forbidden`, `not_found`, `conflict`,
  `rate_limited`, `retryable`, `permanent` and `unknown_outcome` (the effect
  may or may not have happened). Flow decides retries from the class. Never
  put secrets or personal data in the message.
- **`call`** carries `execution_id`, `idempotency_key`, `deadline` and
  `connection` (`config` and, after redemption, `secrets`), and
  `run_context` when your manifest declares it (see below).

### Connections and secrets

Declare the connection's configuration type and the names of its secrets:

```python
@dataclass
class MeterConnection:
    base_url: str


provider = Provider("meter", vendor="...", connection=MeterConnection, secrets=["api_key"])


@provider.check
async def check(connection: dict) -> None:
    if not await meter_api.signs_in(connection):
        raise ActionFailure("auth", "the credentials are refused")
```

Flow sends a secret reference, not the value. The runtime redeems it at
flow-ingress with the provider's certificate key. Your function finds the
values in `call["connection"]["secrets"]`. They are never logged, never
stored, and never part of an answer: the SDK replaces any secret value in an
answer with `[redacted]`.

The declaration is binding (FLOW-112). Flow stores, refers to and hands out
only the secrets your manifest names in `spec.connection.secrets`: a secret
of another name is refused when it is set
(`FLOW-CONNECTION-SECRET-NOT-DECLARED`), and a call of a connection whose
contract declares no secret carries no reference. Declare every secret your
provider reads, and none it does not: a provider that declares secrets needs
the redemption channel (`FLOW_INGRESS_URL` and its certificate, section 7).

When the SDK refuses a call before your function runs, the answer names a
reason code in `error.message` and the runtime logs one warning line, never
a value, token or reference:

```text
call refused: action=write_file class=auth reason=secret_unredeemable
```

| Reason | Class | Meaning |
|---|---|---|
| `secret_unredeemable` | `auth` | the call carries a secret reference, the provider has no redemption channel |
| `redemption_refused` | `auth` | flow-ingress refused the redemption (reference used, expired or not for this provider) |
| `redemption_unavailable` | `retryable` | flow-ingress answered 5xx |
| `redemption_unreachable` | `retryable` | flow-ingress could not be reached |
| `sealed_answer_invalid` | `auth` | the answer of the redemption could not be opened |

A refusal by your own function with the class `auth` or `forbidden` is
logged the same way with `reason=action`. The run page shows the reason
next to the error class.

### The run a call belongs to

A provider that holds data of one event, for example the sender of a
message, may need to check that the calling run may have it. A reference in
the input does not show that: every active subscription gets the event, and
another workflow can name the same reference. Declare that you need the
context of the run (ADR 0230):

```python
from papaia_flow_sdk import run_context

provider = Provider("desk", vendor="...", run_context=True)


@provider.action(effect="send", retry="idempotent")
async def reply(data: Reply, call: Call) -> Sent:
    run = run_context(call)
    message = await store.get(data.reference)
    event = run.event
    if event is None or (event.origin, event.id) != ("provider:desk", message.event_id):
        raise ActionFailure("forbidden", "not the event of this run")
    ...
```

The manifest then has `spec.run_context: true`, and every action call has:

```json
"run_context": {
  "workflow": "inbox-reply",
  "version": "sha256:5e8c...",
  "identity": {"kind": "service", "subject": "svc-flow-events"},
  "run": 4711,
  "first_run": 4702,
  "event": {
    "origin": "provider:desk",
    "provider": "desk",
    "type": "x.desk.message.v1",
    "subscription": "inbox-reply.incoming",
    "id": "m-2026-118"
  },
  "test": false
}
```

- Flow fills it from its own records. A definition or an input cannot set
  it; a field `run_context` in the input is input.
- `identity.kind` is `person` or `service`. The subject of a person is
  **personal data**: do not log it, do not put it into an error message, and
  keep it only as long as you need it. Declare the need only if you have it.
- `first_run` differs from `run` when a person continued a failed run at its
  failed step. Such a run keeps the event of its first run. A run repeated
  from the start is a new run without an event.
- **Compare `event.origin` with `event.id`.** The sender of an event chooses
  its id, so another sender can deliver an event with the id of one of yours,
  and a workflow subscribed to it would pass a check of the id alone. The
  origin is recorded when Flow accepts the event:

  | The event comes from | `event.origin` | `event.provider` | `event.type` |
  |---|---|---|---|
  | a provider with its own manifest | `provider:desk` | `desk` | the type of the event: `x.desk.message.v1` |
  | an entry of the platform catalog | `catalog:probe.items` (the entry id) | `probe_items` | the declared event name: `item.added` |
  | the `flow:` section of an add-on | `addon:archive-standin` (the add-on) | `archive_standin` | the declared event name: `document.added` |

  `event.provider` alone is not enough: every character outside `a-z0-9_`
  becomes `_`, so the entries `a.b` and `a-b` share the provider `a_b`. A
  catalog link that gets an event without its entry id (the older signature
  profile) states `link:<link name>`; such an event matches no entry.
  **Limit:** entries whose ids differ only in `.`, `_` and `-` share one link
  and its signing secret, so each of them can state the id of the other.
  Choose an entry id that stays unique without these characters.
- `event.type` of a link carries **no version**: version 1 and version 2 of
  `item.added` look the same. Tell them apart by the data you kept.
- If your events reach Flow over a link and your actions are a provider of
  their own, compare with the origin of the link, not with the name in your
  manifest. An action of a link itself gets no `run_context`: a link has no
  place to declare it.
- One provider may receive for many senders, such as the shipped `webhook`.
  Its origin is then not one sender; compare `event.subscription` as well.
- `event` is absent when no event of a subscription started the run: a start
  by hand, a form, a subflow, a chunk of a batch.
- `test` is true for a reading step of a test run. `run`, `first_run` and
  `event` are then absent.
- The SDK refuses a call without a valid context with `auth` and
  `run_context_missing` before your action runs. Flow sends none until the
  declaration is approved: adding it to a registered provider is a change
  that needs an approval, also with a signed new image (section 8). Install
  the new image after the approval, or expect refused calls until then.
- Flow makes no call when it cannot state the context. The step then fails
  before anything is sent:

  | Class | When |
  |---|---|
  | `identity` | the run names no identity; the step stands in the service section of a run as the caller; a run as the caller was handed over to another person |
  | `run_context` | the first run of the chain or the event is no longer on record, or the event was accepted before Flow recorded its origin |

- For a repeated idempotency key the SDK gives the kept answer to a run of
  the same workflow that belongs to the same chain (`first_run`), whoever
  continues it, or acts as the same identity; never to another workflow. If
  your code keeps keys itself, keep them with `workflow` and find them by
  `first_run` too. With the identity alone, a run that another person
  continues repeats the effect.
- A provider in another language checks the object against `RunContext` in
  `provider-side.v1alpha.yaml`.

## 4. Triggers

Pick the delivery that fits the source.

### Pull (`poll_trigger`)

Flow asks the provider with the last position it confirmed, and the
provider answers one page:

```python
@provider.poll_trigger(event_type="x.meter.reading.v1", title="Readings")
async def readings(req: PollRequest[ReadingsConfig]) -> Page[Reading]:
    rows = await source.after(req.position, limit=req.limit)
    return Page(
        [Item(Reading(...), id=row.id) for row in rows],
        position=rows[-1].seq if rows else req.position,
        more=len(rows) == req.limit,
    )
```

- The position is opaque to Flow (at most 4096 bytes). Flow stores it only
  after the events of the page are written.
- Use this for systems with a change log, a modification time or sequence
  numbers.

### Stream (`stream_trigger`)

The provider keeps a connection to the source and pushes events:

```python
@provider.stream_trigger(event_type="x.meter.reading.v1", compaction=True, event_id_choice=True)
async def live(sub: Subscription[LiveConfig]) -> AsyncIterator[Item[dict]]:
    async for msg in source.subscribe(sub.config.topic, start=sub.position):
        yield Item({"value": msg.value}, id=msg.id, key=sub.config.topic, position=msg.offset)
```

The stream bridge (`StreamBridge`, started by the runtime) does the rest:

- It holds a session and heartbeats with a long poll, and runs one source per
  subscription this instance holds the lease for (20 s lease).
- It stops a source when the lease is lost, the epoch changes, or Flow
  answers `stale_lease`.
- It buffers events and sends them in batches within GW-52 (100 events or
  1 MiB). A single event over 64 KiB (GW-51) is refused: hand the data over
  as an artifact (section 5) and send the reference.
- It drops a batch from the buffer only after Flow has answered it. On `429`
  it waits and sends again; nothing is lost.
- It sends the position of the last item with the batch, and restarts the
  source from the confirmed position after a crash.

**Buffers (GW-56).** In memory a buffer holds 1,000 events or 10 minutes.
At the network edge set `FLOW_BUFFER_DIR`: the buffer is then on disk (SQLite
with a full sync before the source is acknowledged) and holds 100,000 events
or 24 hours. While the buffer is full, the source is held.

**Event ids (AR-64).** Flow removes duplicates by `(source, id)`. Prefer, in
this order:

1. the id the source gives (`event_ids.from_source`);
2. the position (`event_ids.from_position`);
3. a strategy chosen per subscription when the source has neither
   (`event_id_choice=True` adds `event_id` to the configuration): `assigned`
   (a counter stored in the disk buffer), `payload_field` (with
   `event_id_field`), or `content_hash`.

**Compaction.** A measuring source would start a run per reading.
`compaction=True` adds the manifest's `filter` to the subscription's
configuration. The filter conditions are `change_only`, `deadband`,
`threshold` (`{op, value}`) and `min_interval` (`"500ms"`, `"10s"`, ...),
plus `value_path` to pick the field. All given conditions must hold. The
state is per `key` and lives in memory.

### Back channel

A provider that Flow cannot reach (behind a firewall, at the edge) takes
action calls over the back channel: `BackChannel(client, provider.app())`
fetches jobs from flow-ingress and answers them through the same app. The
conformance level `back_channel` tests it.

## 5. Artifacts and exports

Data over the envelope limit goes as artifacts (AR-62):

- The runtime gives the provider its client of flow-ingress as `provider.flow`
  when `FLOW_INGRESS_URL` is set; it is `None` in the tests in process.
- `provider.flow.upload_artifact(data, media_type, execution=call["execution_id"])`
  uploads at most 25 MiB (GW-02) with a SHA-256 checksum, bound to one
  execution or one subscription. It returns `{ref, sha256, size, media_type}`.
- A step can read an artifact with the token Flow puts into the call
  (`FlowClient.fetch_artifact`).

**Rows for `batch@1` (ADR 0078, ADR 0080).** An action that produces many
rows returns them as pages:

```python
from papaia_flow_sdk.artifacts import export_rows

pages, count = await export_rows(provider.flow, rows, execution=call["execution_id"])
return {"pages": pages, "row_count": count}
```

Each page is JSON lines (`application/x-ndjson`, one object per line) within
GW-02. A workflow passes the list on with `items: "${steps.export.output.pages}"`.
The shipped `sql` (`query`) and `docs` (`csv_read`) do this with
`export: true`.

## 6. Testing

```sh
make test                                          # in process, from the template
flow-provider-test https://provider:8443 --level core --action read \
    --input '{"meter_id": "m-{n}"}' --invalid-input '{"meter_id": 5}'
```

| Level | Checks |
|---|---|
| `core` | Manifest valid, health, connection check, idempotency, deadline, error classes (invalid input fails), cancel, no secrets in answers; with `run_context` in the manifest also: a call without a context fails, the contexts of a person, a continued run and an event are accepted |
| `context` | Context assertion of Flow (only for OIDC resources) |
| `pull` | Positions, pages, repeat from a position, invalid configuration |
| `async` | Long-running actions with callbacks |
| `back_channel` | Jobs over the back channel |
| `stream` | Session, lease, batches, buffer, restart from the marker, `stale_lease` |

If your action accepts only an event or a workflow it knows, name them with
`--run-context '{"event": {"origin": "provider:desk", "provider": "desk", "type": "x.desk.message.v1", "subscription": "s.start", "id": "known"}}'`.

The suite brings a Flow stand-in for the levels that need the Flow side.
`badprovider` is a deliberately faulty provider. Use it to see what a
failure report looks like.

## 7. Running

The runtime (`papaia_flow_sdk.runtime`, called by the template's
`__main__`) reads its settings from the environment:

| Variable | Meaning |
|---|---|
| `FLOW_PROVIDER_CERT`, `FLOW_PROVIDER_KEY` | Certificate and key from the Flow CA (action `enrol-provider`, section 8); required |
| `FLOW_WORKER_CA` | CA of the callers; required |
| `FLOW_LISTEN_HOST`, `FLOW_LISTEN_PORT` | Listener, default `0.0.0.0:8443` |
| `FLOW_INGRESS_URL`, `FLOW_SERVICE_CA` | flow-ingress, for streams, artifacts, the back channel and secrets |
| `FLOW_SIGNING_KEY` | Ed25519 private key file (`v1a`); register its public key with `--signing-key` |
| `FLOW_SIGNING_SECRET` | Shared-secret file (`v1`), only for providers of the platform |
| `FLOW_INSTANCE` | Instance name, default the host name |
| `FLOW_BUFFER_DIR` | Disk buffers at the network edge |

Without the certificate settings the provider does not start: it is never
served without mTLS. The compose file of the template sets all of them except
the last two. The action `enrol-provider` also makes the signing key. To bring
your own, write it with `meter-provider keygen <path>/signing.key` (mode 0600,
prints the public key) before the first enrolment: a key that is there is kept.

## 8. Delivering

1. **Build without internet.** Fill `wheels/` from the offline package of
   papaia Flow (`make wheels WHEELS_FROM=...`), then run `make image`.
2. **Sign.** Push the image and sign it by digest with your own key
   (`make sign SIGNING_KEY=... IMAGE_REF=...@sha256:...`). The CI job does
   this on a version tag.
3. **Hand over the publisher**: the image repository (without tag) and the
   public key (`cosign.pub`) go to Flow's operators.
4. **Ship** `deploy/papaia-addon/` as an add-on of the papaia platform, or
   the image through `extraProviders` in Flow's chart. The add-on joins a
   network that Flow creates: the operator runs
   `flow-provider-networks --provider meter=<subnet>` and starts papaia-flow
   again before your add-on starts (OP-108, ADR 0101). If the provider needs
   egress, set `PROVIDER_METER_EGRESS_PROXY` to `http://<address>:3128` with
   the address of flow-egress the command prints.
5. **Enrol** (ADR 0231). The operator makes a directory for the certificates
   of such providers, which only its owner may write and which lies outside
   the configuration of papaia-flow (`install -d -m 0750 /srv/papaia/providers`).
   In the `.env` of the add-on papaia-flow they set
   `PAPAIA_FLOW_PROVIDER_DIR=/srv/papaia/providers` and
   `PAPAIA_FLOW_ENROL_PROVIDERS=meter`, then run
   `papaia-ctl addon run papaia-flow enrol-provider`. It writes
   `provider.pem`, `provider.key`, `worker-ca.pem`, `service-ca.pem` and
   `signing.key` into `/srv/papaia/providers/meter`, readable by uid 10001
   only, and prints the public signing key. Set
   `PROVIDER_METER_PKI_DIR=/srv/papaia/providers/meter` and start your add-on.
6. **Register.** A flow-admin runs
   `flow provider register integration/flow/providers/meter.yaml --endpoint https://provider-meter:8443 --trust operator --signing-key <public key> --publisher-image <repository> --publisher-key cosign.pub --image-digest sha256:...`.
   It is approved with `flow provider approve` (by a second person while four
   eyes are on, ADR 0205). Registration by file only ever creates
   `proposed` (OP-108).
7. **Renew.** The certificate lives 90 days; `flow-doctor` warns 14 days
   before it ends. Run the action of step 5 again. It renews every name on
   the list, so stop and start the add-ons of all of them: a provider reads
   its certificate at the start. The signing keys stay, so nothing is
   registered again. A name taken off the list withdraws nothing. To
   withdraw a certificate, the operator revokes the serial the action printed
   and starts papaia-flow again:

   ```sh
   image="$(docker inspect -f '{{.Config.Image}}' papaia-flow-flow-control-1)"
   docker run --rm --network none --user 0:0 --cap-drop ALL \
     -v papaia-flow_flow-pki:/pki --entrypoint flow-pki "$image" \
     revoke <serial> --dir /pki/ca
   papaia-ctl addon start papaia-flow
   ```

   flow-ingress and flow-control then refuse the provider. flow-worker still
   calls it, so stop its add-on as well.
8. **New image, same capabilities.** Sign the new image as in step 2. A
   flow-admin then runs
   `flow provider maintain integration/flow/providers/meter.yaml --image-digest sha256:... --signature sig.json`,
   where `sig.json` is the line of `cosign download signature <image>@sha256:...`.
   If the signature comes from the registered publisher and the manifest
   differs only in `metadata.version` and `spec.conformance`, the change
   needs no approval and pauses no run (SE-96 a, ADR 0100). Any other
   change is a proposal that needs an approval. A signature by another key is
   refused.

The add-on's provider runs read-only, without capabilities, on an internal
network of its own. If the provider must reach a system outside, add a
target-bound forward through flow-egress; never give the container a general
way out.

### A network to your own services

If your add-on keeps its state in a service of its own, such as a database,
the provider may have **one** second network to it (ADR 0229). Define it in
your add-on's compose file:

```yaml
services:
  provider-meter:
    networks: [provider, data]
  database:
    networks: [data]        # only here, never on the network of Flow

networks:
  provider:
    name: ${PAPAIA_PROJECT:-papaia}-flow-p-meter
    external: true
  data:
    internal: true
    driver_opts:
      com.docker.network.bridge.gateway_mode_ipv4: isolated
      com.docker.network.bridge.gateway_mode_ipv6: isolated
    labels:
      de.fidonis.flow.network: meter   # the name of your provider
```

`flow-doctor` checks the network and reports an error for:

- a missing label, or one that names another provider;
- a network that is not internal, has no isolated gateway, has another driver
  than `bridge` or uses a named bridge of the host;
- any member that is not a running container of your add-on's own compose
  project: containers of Flow, of the core and of other add-ons;
- another provider on it, also one of your own add-on;
- a third network of the provider.

Your add-on must have a compose project of its own. The installer of the
core refuses one that shares the project of the core or of another add-on;
only this keeps their containers off the network. Give no service of this
network the name or an alias of a service of Flow, such as `flow-ingress` or
`flow-egress`: the provider would reach your service in its place.

If a service on this network, or one behind it on further networks of your
add-on, also stands on a network outside your add-on, such as a web
application behind the platform's proxy, `flow-doctor` names it in a warning.
A further network counts as outside unless it meets the same rules as this
one. That service must not pass calls of the provider on. The way out stays
`flow-egress`. If the provider has `HTTPS_PROXY` set and calls a
service of the second network over HTTP, list its name in `NO_PROXY`.

## 9. Limits

| Limit | Value | ID |
|---|---|---|
| Event envelope | 64 KiB | GW-51 |
| Batch | 100 events or 1 MiB | GW-52 |
| Artifact | 25 MiB | GW-02 |
| Position marker | 4096 bytes | |
| Lease | 20 s | |
| Buffer in memory / on disk | 1,000 events or 10 min / 100,000 events or 24 h | GW-56 |
| Rows of one batch | 1,000,000 | GW-16 |
