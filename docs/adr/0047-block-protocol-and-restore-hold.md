---
adr: 0047
title: Block protocol outside the database and the hold after a restore
status: Accepted
date: 2026-11-16
deciders:
  - WilhelmSebastian
tags:
  - m2
  - security
  - operations
supersedes: null
superseded_by: null
---

## Context

SE-66 asks that revocations, kill states, rotations, deletions and the
deduplication ids of outward effects are also written to an append-only
protocol kept apart from the restore point, and that after a restore the
installation stays on hold (no triggers, no outward effect) until the
protocol is applied again and the state is reconciled with the identity
provider and the audit anchor (T-34).

## Decision

* The leader of `flow-control` copies block entries of the governance chain
  (ADR 0046) every few seconds into a hash-chained JSON-lines file on its
  own volume (`FLOW_BLOCK_LOG`, fsync per write). Each line names the chain
  position (seq and hash) it vouches for. M2 copies binding revocations and
  kill states; revoked delegations and powers (WP10), key and secret
  rotations (WP8), deletions and the deduplication ids of outward effects
  (WP9, with the broker) add their actions.
* At its start the leader looks up the file's last chain position in the
  database. If it is missing or has another hash, the database is older
  than the file: the leader sets the hold (row `flow_gov.hold`, global kill
  switch), applies the lost entries again (revoke the binding, set the kill
  state) with an entry `restore.reapplied` each, and records failures.
* On hold the loops start no runs from triggers and hand out no provider
  leases; the global kill switch blocks every step and the ingress refuses
  deliveries.
* The hold ends only when an operator asks for it on the host of
  `flow-control` (`flow-restore release --actor --reason`) after reconciling
  with the identity provider and the audit anchor. The release is chained,
  and a `rebase` line in the file vouches for the new head.
* The copy runs after the entry is committed, so a database lost within
  seconds of a revocation can miss it; the SIEM export of the chain
  (ADR 0046) has the same window and is the second copy.

## Consequences

* T-34 is covered for revoked bindings and kill states; deleted payloads,
  rotated secrets and sent mails follow with WP8 and WP9.
* The file must be backed up separately from the database; the installation
  handbook says so.
