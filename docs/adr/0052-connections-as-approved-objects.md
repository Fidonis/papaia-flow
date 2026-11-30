---
adr: 0052
title: Connections as approved objects, rights of use and the connection check at the call
status: Accepted
date: 2026-11-16
deciders:
  - WilhelmSebastian
tags:
  - m2
  - security
  - governance
supersedes: null
superseded_by: null
---

## Context

SE-23: every connection is bound to target hosts and approved as an object of
its own (`flow-admin`, plus the data owner from data class `personal` on); a
host change is a new version with one approval, the workflows using it take
it over without a release of their own, and the approver sees them. SE-24: a
right of use per connection. SE-58: connection use is the capability
`connection:<name>:<effect>`, one account per effect class, scope part of
the connection, checked per call (SE-16 rule 7). SE-14: the author ceiling
compares a release with the rights of use of its author. Until WP8 the
connections came only from the installation file `FLOW_ENVIRONMENT`
(name, contract, endpoint) without approval, provider or effect class.

## Decision

* `flow_api.connections` holds versions of a connection: contract, provider,
  effect class (`read`, `write`, `send`), hosts (`host[:port]`, no scheme,
  no path, no wildcard), scope, data class, folder and a small config
  object. Provider and effect class are the identity of a connection; a
  version may not change them (`FLOW-CONNECTION-IDENTITY-CHANGED`).
* `POST /connections` (`flow-admin`) proposes a version; an open proposal of
  the same name is replaced. Slots: `admin` always, `data_owner` from
  `personal` on. The `admin` slot needs the administrator role and is never
  the creator; the `data_owner` slot needs the designation for the folder of
  the connection; one person decides one slot per version. When every slot
  approves, the version is in force and the previous one is `superseded`; a
  rejection ends the version. Every proposal and decision is chained. The
  answers of proposal and decision list the active workflows whose lock file
  names the connection.
* The environment of flow-api and flow-control is the installation file plus
  the connections in force (an approved connection replaces a file entry of
  the same name). The lock file keeps name and contract, and the effect class
  for approved connections; hosts never enter it, so a host change needs no
  release. Planning refuses a step whose provider is not the provider of the
  connection (`FLOW-REL-CONNECTION-PROVIDER`) or whose effect the class does
  not serve (`FLOW-REL-CONNECTION-EFFECT`; `write` and `send` may also read).
* At every claim flow-control checks the step's connection against the
  connections in force: not in force or bound to another provider gives no
  target; the step fails permanently with `connection` and the access log
  records `deny` with reason `connection`. Connections of the installation
  file are bound to the provider named by their contract.
* Rights of use (`flow_access.use_rights`: person, group or service identity
  per environment) are granted and revoked by `flow-admin` over the API and
  chained; they feed the principal of every request, so a revocation holds
  from the next request on. `GET /connections/{name}/usage` is the matrix
  row "use a connection": an author with an editor binding on the folder of
  the connection and a right of use, or the administrator.
* Secrets of a connection are set and deleted over the API by `flow-admin`
  and stored by flow-control (ADR 0051). The value is kept out of the
  idempotency fingerprint, the command record and the chain.
* The matrix row "confirm connection use" (reviewer) is the reviewer slot of
  a release that exceeds the author ceiling (level H, ADR 0048); there is no
  separate operation.

## Open

* (Decided in ADR 0053.) Handing a secret to the provider (SE-93, P-41: a reference through the
  worker, redeemed by the provider over its own mTLS channel at
  flow-control). In the dev stack the providers cannot reach flow-control by
  design (`flow-doctor` refuses it); the redemption needs a decision on the
  channel (through flow-ingress with its own narrow command to flow-control,
  or a separate listener of flow-control for provider certificates). No
  shipped provider of M2 needs a secret; until the decision no secret leaves
  flow-control.
* (Decided in ADR 0053.) Egress pinning per connection host (T-06) uses the hosts of the version in
  force with `flow-egress`; wiring follows with the secret hand-over.

## Addendum (2026-11-25): one binding in flow-api and flow-control

The process of flow-api built its API without the connection store, so the
environment it checked a release against held the installation file only. A
connection proposed and approved over the API or the console was in force at
flow-control, yet `POST /releases` of a workflow that used it answered
`FLOW-REL-UNKNOWN-CONNECTION`.

1. **One factory, one merge.** `api_service.build_api` is the only place the
   process puts flow-api together, and it passes the store on the process's
   pool. flow-api and flow-control build the environment of every request and
   every command with `ConnectionStore.environment`; there is no second merge.
   flow-api only reads connections, so its store has no list of protected
   hosts: those are checked where versions are written, at flow-control
   (ADR 0131).
2. **What is bound.** The version in state `approved` (at most one per name).
   A proposal, a rejected version and a superseded version bind nothing. A
   proposal of a new version leaves the version in force bound until it is
   approved; a rejected proposal leaves it bound as well. There is no
   operation that revokes a version in force; a version leaves force only when
   a newer one is approved.
3. **Name clash.** An approved connection replaces the entry of the same name
   in the installation file; every other entry of the file stays bound.
4. **No cache.** The environment is read per request and per command, so a
   version that leaves force is unbound from the next request on.
5. **Start-up check.** While `flow_api.connections` exists, flow-api refuses
   to start without a store (`WiringError`, exit with the reason), so the gap
   cannot come back unnoticed.
6. **Secrets.** The binding carries name, contract, provider, effect class,
   hosts and data class; secret values stay with the secret store of
   flow-control and are in no answer of a release.
