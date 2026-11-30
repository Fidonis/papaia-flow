---
adr: 0177
title: One model network for worker and API in the standalone delivery
status: Accepted
date: 2026-11-24
deciders:
  - WilhelmSebastian
tags:
  - standalone
  - security
  - network
supersedes: []
superseded_by: null
---

# ADR 0177: One model network for worker and API in the standalone delivery

> `flow-worker` and `flow-api` reach an outside model gateway through the
> channel "model" of `flow-egress` on one internal network, `flow-model`.
> This puts the worker and the API on a shared network for the first time.
> The path is accepted: the API authenticates every request, and the
> network carries nothing else. A separate status network for `flow-api` is
> the way to close it if a later review asks for it.

## Context

FLO-24-A3 asks for a model gateway the operator enters with
`flowctl model-gateway`. The worker calls the gateway for `llm@1`; the page
"Angebundene Dienste" of `flow-api` asks the same gateway whether it
answers. Both have to leave the delivery through `flow-egress`, which opens
exactly the origin of the gateway (`FLOW_MODEL_TARGET`) on its channel
"model" (10.231.23.10:3128). The ticket allows one network for this.

Before, `flow-worker` shared no network with `flow-api`: the worker talks to
`flow-control` on `flow-workers` and to its providers on their own networks.
With `flow-model` a compromised worker can open a connection to `flow-api`
directly, and the API to the worker, which listens on no port.

Docker offers no per-destination rule inside one bridge network: switching
off inter-container traffic (`enable_icc: false`) also cuts the worker off
from `flow-egress` and so from the gateway.

## Decision

1. `flow-model` (10.231.23.0/24, internal, gateway mode isolated) has
   exactly three members: `flow-egress` at 10.231.23.10, `flow-worker` and
   `flow-api`. A test gateway of the local test profile joins it through
   `config/compose.override.yml`. The static tests of the delivery check
   these members.
2. The direct path between worker and API is accepted. `flow-api` checks a
   token on every request it serves, the same as on `flow-web`; the worker
   holds no token of a person and no right at the API. The worker listens on
   no port, so the API has nothing to reach there.
3. If a later review needs the path closed, `flow-api` gets its own status
   network to a second channel of `flow-egress`, which opens the same
   origin. That costs a second listener and a second network and is left
   open until then.

## Consequences

- The lateral reach of a compromised worker grows by the API's TLS port,
  which it could already reach through `flow-edge` with a token only.
- No new listener, no new network address beyond the ticket.
- `flowctl model-gateway` restarts `flow-pki-init`, `flow-worker` and
  `flow-api` after every change, so a new key or CA file takes effect even
  when the address stays the same.
