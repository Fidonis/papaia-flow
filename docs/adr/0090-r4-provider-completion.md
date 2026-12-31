---
adr: 0090
title: Complete the R4 providers - webhook profiles, claim-check, mqtt bridge, sql
status: Accepted
date: 2026-11-18
deciders:
  - WilhelmSebastian
tags:
  - providers
  - webhook
  - contract
supersedes: null
superseded_by: null
---

# 0090. Complete the R4 providers: webhook profiles, claim-check, mqtt bridge, sql

## Context

The provider list of R4 had open points after WP3 of M4:

- `webhook`:
  - the profiles `oidc` and `mtls` of SE-40;
  - bodies above the 64 KiB envelope (GW-51), although GW-04 allows 1 MiB;
- `mqtt`: not shipped;
- `sql`: `verify-full` through an egress forward, and dialects other than
  PostgreSQL.

The secrets of hooks come with ADR 0089.

papaia Studio's gateway delivers app egress to Flow as it does today. Each
delivery is one `POST`:

- `Authorization: Bearer` with an ES256 JWT:
  - `kid`, keys at the gateway's `/.well-known/jwks.json`;
  - `iss`, `aud = egress:workflow/<target>`, `sub` (the person), `act.sub`
    (`app:<app>@<release>`), `ty_app`, `ty_ver`, `ty_tenant`, `iat`, `nbf`,
    `exp` (at most 300 s), `jti`;
- `X-Request-Id`;
- a body of at most 256 KiB: `{app_id, release_id, sent_at, data_class,
  payload}`.

Studio reads only the status.

## Decision

### Webhook profile `oidc`

1. **Per-hook settings.** Each hook sets `issuer` (https), `audience`, and
   either `jwks_url` (https) or an inline `jwks`.
2. **Subject binding (SE-40).** Each hook also binds the subject, with at
   least one of:
   - `subjects`: accepted `sub` values;
   - `actors`: accepted `act.sub` values. A trailing `@*` accepts every
     release of one app.

   A token of the right issuer and audience alone is not enough. For Studio
   the binding is the app (`actors: ["app:<app>@*"]`), because `sub` is the
   person.
3. **Checks.** All of these must hold:
   - `alg` is ES256 or RS256 only, so `none` and HS* are refused;
   - the key type matches `alg`, and `kid` names a key of the hook;
   - `iss` and `aud` match exactly;
   - `exp`, `nbf` and `iat` are present, checked with a leeway of 30 s by
     default and 60 s at most;
   - the lifetime is at most 300 s (P-17);
   - `jti` is present;
   - a body in Studio's envelope names the token's `ty_app` and `ty_ver`.

   Every failure gets the same `401` with `{"status": "unauthorized"}`.
4. **Event id.** The event id is `<path>/<jti>`, so Flow's duplicate window
   (GW-26) removes a replayed token.
5. **Verified facts.** They go to `data.caller`, apart from `data.body`:
   - `issuer`, `sub`, `actor`, `app`, `release`, `tenant`;
   - `data_class` as the authenticated sender declared it in the envelope.
6. **Key fetching.** The receiver fetches the keys of `jwks_url` itself:
   - only through `flow-egress` (`HTTPS_PROXY`), so the JWKS host must be a
     target of an approved connection of the `webhook` provider;
   - without redirects, at most 64 KiB;
   - kept 300 s; an unknown `kid` causes at most one new fetch every 30 s;
   - if a fetch fails, the receiver keeps the last keys.

   So the receiver's network changes from "no way out" to "out only through
   flow-egress, to approved targets".

### Webhook profile `mtls`

7. **Second listener.** A second listener takes `mtls` hooks:
   - it is configured with `FLOW_WEBHOOK_MTLS_PORT`, `FLOW_WEBHOOK_TLS_CERT`
     and `FLOW_WEBHOOK_TLS_KEY`;
   - it verifies client certificates against `FLOW_WEBHOOK_CLIENT_CA`, set
     by the operator.
8. **Hook checks.** The hook names `client_names` (DNS name or common name)
   and may pin `client_fingerprints` (SHA-256 of the certificate). The event
   id comes from `id_header` or the digest of the body. On the plain
   listener an `mtls` hook answers `401`.

### Claim-check (AR-62, GW-04)

9. **Event extension.** An event may carry the CloudEvents extension
   `flowartifacts`: up to 8 space-separated artifact references.
   flow-ingress accepts the event only if each reference was uploaded by the
   same provider for the same subscription and has not expired. Otherwise
   the event is `rejected` with `unknown_artifact`. On acceptance, the
   artifacts are marked referenced in the same transaction and no longer
   expire.
10. **Upload.** The toolkit gains `FlowClient.upload_artifact`.
11. **Webhook bodies.** The webhook receiver handles large bodies like this:
    - bodies up to 48 KiB stay in `data.body`;
    - larger ones are uploaded after the signature check, up to 1 MiB, or
      per hook up to 25 MiB with `max_body_bytes` (GW-04);
    - the event then carries `data.body_artifact` (`ref`, `size`, `sha256`,
      `media_type`) and names the artifact in `flowartifacts`.

    A workflow reads such a body like any artifact of its trigger's
    subscription; `batch` already does.

### Provider `mqtt`

12. **Library.** paho-mqtt 2.1.0 (EPL-2.0 OR BSD-3-Clause; spec 4.7). It
    keeps sessions only in memory, so redelivery is the broker's job
    (FA-36).
13. **One connection per subscription.** Every leased subscription is one
    MQTT connection:
    - client id `flow-<subscription>`, persistent session, QoS 1 by default,
      manual acknowledgement;
    - settings and secrets by lease redemption at every connection setup
      (ADR 0089);
    - the trigger's topic filter must lie inside the connection's
      `subscribe_topics`, if the connection sets them.
14. **Acknowledgement (AR-53).** A message is acknowledged to the broker
    only after flow-ingress answered, and only on the MQTT connection it
    arrived on: packet ids are per connection. A message of an earlier
    connection is left to the broker, which sends it again.
    - `stale_lease` acknowledges nothing and ends the bridge.
    - A message the filter drops is acknowledged without an event.
    - The buffer holds at most 1,000 messages (GW-56). When it is full,
      the network thread waits, so the broker keeps the rest.
    - The bridge uses the SDK's client, errors and telemetry, but not its
      `StreamBridge` (ADR 0079). `StreamBridge` lets a source go on once an
      event is in the provider's buffer. An MQTT message must stay
      unacknowledged until Flow has answered, so `mqtt` keeps its own loop.
      The `webhook` receiver keeps its own loop for the same reason: the
      sender gets `202` only after flow-ingress has accepted the event.
15. **Filter state.** The filter (`value_path`, `change_only`, `deadband`,
    `threshold`, `min_interval`; the same rules as `modbus`) keeps its state
    in the position marker that goes with every delivery. An instance that
    takes over continues from it.
16. **Event ids (AR-64).** The strategies are `assigned`, `payload_field`
    and `content_hash`. With `assigned`, a redelivery after a lost session
    gets a new id.
17. **Action `publish`.** `send`, `at_most_once`, only to topics in the
    connection's `publish_topics`. A connection without them is read only.
18. **Transport.** The broker is reached only through a target-bound forward
    of flow-egress (`via`). TLS verifies the broker's own `host` name; an
    optional `tls_ca` adds a private CA. Plain MQTT is allowed only with
    `FLOW_MQTT_ALLOW_PLAINTEXT=1`.

### Provider `sql`

19. **`verify-full` through a forward.** The connection gains `via`
    (`address:port` of the target-bound forward of flow-egress) and
    `tls_ca`. With `verify-full`, the provider dials `via` but puts `host`,
    the server's own name, into the TLS handshake and checks the certificate
    against it: an `SSLContext` whose `wrap_bio` always uses that name, so
    the driver's address does not matter. A certificate that does not verify
    is `permanent`.
20. **Further dialects: not shipped in this release.** The candidates of
    spec 4.7 and why each waits:
    - MySQL/MariaDB with PyMySQL (MIT);
    - SQL Server with pyodbc (MIT-0) and an ODBC driver that is not shipped
      (OS-59);
    - Oracle with python-oracledb (UPL-1.0 or Apache-2.0).

    The licences would pass, but the safety of `sql` rests on the table
    range check (SE-44, T-48). The server plans each statement (`EXPLAIN`)
    and every relation of the plan must be in `tables`. Plan formats and
    their relation names differ for each server and have to be built and
    tested against each one; a dialect without that check would weaken
    SE-44. Until a dialect is built with its own check, its connections are
    refused with `invalid_input`. An installation that needs one today uses
    an external provider under the same contract.

All of this is additive within `v1alpha` (ADR 0009):

- a new optional event attribute;
- a new rejection reason;
- new optional trigger settings.

## Consequences

- **Positive**:
  - Studio's egress reaches a workflow unchanged, with the verified caller
    beside the payload.
  - Bodies up to GW-04 arrive.
  - All three SE-40 profiles exist.
- **Negative**:
  - The webhook receiver has an egress leg.
  - `data_class` in `data.caller` is what the sender declared, not something
    Flow verified (Flow sets the event's own class, AR-52).
- **Neutral**: an `mtls` deployment needs its own client CA and TLS
  listener. The development stack leaves it off.

## Addendum (2026-12-21): `sql` without a forward

The standalone edition ships `sql`. An operator should not have to write a
forward into `flow/egress.json` for every database. A connection without
`via` now reaches `host:port` through the CONNECT listener of flow-egress,
as `http`, `soap` and `mail` do. flow-egress opens only the hosts of the
approved connections of the provider.

asyncpg dials by itself and takes no socket. The provider therefore:

1. opens the tunnel first, so a refusal of the way out is `forbidden`
   before the driver starts;
2. hands the tunnel to a listener on `127.0.0.1` that accepts one
   connection and then stops listening;
3. points the driver at that listener.

Decision 19 still holds: `verify-full` checks the certificate against
`host`, not against the address the driver dials. `via` wins when it is
set, so the forwards of the development stack are unchanged.

## Addendum (2026-12-31): when the keys of a sender are read

Replaces the last two points of item 6.

- The keys are cached for 300 s at most. Between two fetches of one address
  lie 30 s, whatever the last one brought. Deliveries that need a running
  fetch wait for it, 5 s and 20 deliveries per address at most.
- A fetch replaces all keys. Malformed entries are left out.
- While the address does not answer, the keys hold for 15 minutes. A sender
  signs its tokens itself and goes on while only its key address is away, so
  the time is short.
- Without keys nobody can judge a token. The delivery gets `503` with
  `Retry-After` and not `401`, because many senders drop an event at `401`.
- The same holds for an unknown `kid` while no fetch succeeded for the
  delivery, because the pause runs or the fetch failed: the key may be new.
  After a fetch that succeeded an unknown `kid` gets `401`.
- A key set has at most 100 keys, an RSA key 2048 to 8192 bit.

## Alternatives considered

- **Only inline JWKS in the hook**: rejected. Key rotation at the gateway
  would need a new release of every workflow.
- **Have flow-control fetch the JWKS and hand it over with the lease**:
  rejected.
  - It moves an outbound call into flow-control, which has no egress by
    design.
  - It does not save the approval of the target.
- **Bind `oidc` to `iss` and `aud` only, as Studio's own contract does**:
  rejected. SE-40 requires the subject binding per hook.
- **Terminate mTLS at the proxy and trust a forwarded header**: rejected.
  The receiver would have to trust a header it cannot verify.

## References

- SE-40, P-17, GW-04, GW-26, GW-51, AR-52, AR-62, OP-34, OP-85, P-09, R4
- ADR 0009, ADR 0053, ADR 0089
