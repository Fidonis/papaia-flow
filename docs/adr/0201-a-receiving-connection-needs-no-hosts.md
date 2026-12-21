---
adr: 0201
title: A receiving connection needs no hosts
status: Proposed
date: 2026-12-21
deciders:
  - WilhelmSebastian
tags:
  - connections
  - egress
  - webhook
supersedes: null
superseded_by: null
---

# ADR 0201: A receiving connection needs no hosts

> A webhook connection holds the secret that checks calls coming in. It
> needs no target; it names a host only for the key set of an oidc hook.

## Context

A connection names its target hosts (ADR 0052), and flow-egress lets the
connection's provider reach exactly these (T-06, ADR 0053). The API, the
table (`cardinality(hosts) BETWEEN 1 AND 20`) and the console form all
required at least one host.

A connection of the provider `webhook` is different: its secret checks the
signature of calls that come in (`hmac`, `standard` with a shared secret;
ADR 0089). The receiver dials out for one thing only: the key set of an
`oidc` hook at its `jwks_url`, and only to a host of an approved webhook
connection (ADR 0090, decision 6). A hook with a shared secret has no such
host. To create its connection, an operator had to enter some host, in
practice the sender, and since `webhook` is listed in the egress
configuration, that host became a way out of the one process outsiders
reach (TB1): a grant nobody needs.

## Decision

1. A provider whose connection receives is listed in `RECEIVING_ONLY`
   (today `webhook`). Its connection may name no host. A host it names is
   a way out as before and belongs only there for the key set of an `oidc`
   hook, never for the sender. Every other connection still names at least
   one host.
2. The table allows 0 to 20 hosts (migration 0050); the rule which
   providers may name none lives in the API, next to the list.
3. `hosts` is no longer a required field of `POST /connections`; a missing
   list is an empty one and is refused for every provider that dials.
4. The console form keeps the host field for such a provider, optional,
   with a note that it is only for the key set of an `oidc` hook.

## Consequences

- An operator creates a webhook connection for `hmac` or `standard` with
  name, contract, effect and data class only; the secret follows as
  before, and the receiver gets no way out from it.
- A version approved before this record that names the sender stays in
  force and keeps its grant; a new version without hosts removes it.
- Considered and rejected: refusing every host of a receiving connection.
  It would cut the key set of `oidc` hooks, which ADR 0090 fetches through
  exactly these hosts.
