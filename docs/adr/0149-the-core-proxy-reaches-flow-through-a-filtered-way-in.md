---
adr: 0149
title: The core's proxy reaches Flow through a filtered way in of flow-api
status: Accepted
date: 2026-11-22
deciders:
  - WilhelmSebastian
tags:
  - deployment
  - security
  - platform
supersedes: []
superseded_by: null
---

# ADR 0149: The core's proxy reaches Flow through a filtered way in of flow-api

> Completes the add-on bundle (ADR 0074) for contract generation 12 of the
> core. The relay for other modules (ADR 0127) is unchanged.

## Context

Up to now the operator created the Flow host in the reverse proxy by hand
from a fragment of the bundle that forwarded `/api/`, `/mcp/` and
security.txt to `https://flow-api:8444` and refused every other path. From
generation 12 on the core creates proxy hosts itself from the list
`integration.nginx` (`host_key`, `service`, `port`, `websocket`,
`max_body`); it forwards the whole host to one port of one service and
speaks HTTP to it. The installation must need no manual step (FLO-44-A1),
and the realm objects come from the realm sync of the core, so no action of
the bundle may read a realm administration token from the host (FL-21,
P33/T58).

## Decision

1. flow-api opens a second listener, `FLOW_API_EDGE_PORT` (8080 in the
   bundle), in front of the same application. A filter passes `/api/`,
   `/mcp/` and `/.well-known/security.txt` only; every other path, dot and
   empty segments among them, answers `404` with `FLOW-EDGE-NOT-SERVED`, and
   websockets are closed. The main listener on 8444 is unchanged.
2. The transport of the listener follows what the core's proxy speaks, not
   whether a certificate is present. The core writes `PAPAIA_PKI_DIR` into
   the environment of every stack and forwards add-on ingress with plain
   HTTP. In `standard` the listener therefore serves plain HTTP on the app
   network, also when `FLOW_API_EDGE_CERT`/`FLOW_API_EDGE_KEY` are handed
   over. Under `kritis` it presents the server certificate of flow-api from
   the suite PKI (the manifest requests it), and the profile refuses the
   listener without it.
3. The manifest declares `integration.nginx` as one entry (`flow`,
   `flow-api`, 8080, no websocket, 2 MiB) and the entry `flow.console` of
   kind `ui` with the four registered roles; the fragment file is removed.
4. The bundle ships no `idp-setup` action. The action `doctor` runs
   `flow-doctor --bundle`, which reads only the catalog and the halt folder
   of the core and the public discovery of the realm.

## Consequences

- No proxy host and no realm object is created by hand; no token file lies
  on the host.
- In `standard` the hop from the core's proxy to flow-api is plain HTTP on
  the internal app network, as betrieb K-03 allows there; the token check and
  the rights check of flow-api are unchanged.
- The ingress entry carries no read timeout, so the proxy's default (about
  60 s) applies where the fragment allowed 330 s. No operation under `/api/`
  waits on purpose and database statements end after 60 s, but a large
  export may come near it; a timeout field of the ingress list is a change of
  the core. The MCP surfaces keep their own limit of 1 MiB plus the envelope
  behind the proxy's 2 MiB.
- Under `kritis` the host works only once the core's proxy forwards with TLS
  to add-on interfaces (betrieb K-03). Without the PKI flow-api refuses to
  start there; with it the listener speaks TLS, which the core's proxy does
  not speak to add-ons yet. This is a change of the core.
- The console of Flow behind `/` follows with its own ticket; until then the
  module tile opens a `404` of the way in.
