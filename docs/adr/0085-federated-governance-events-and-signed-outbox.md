---
adr: 0085
title: Federated governance events from a signed outbox
status: Accepted
date: 2026-11-18
deciders:
  - WilhelmSebastian
tags:
  - m4
  - security
  - audit
  - suite
supersedes: null
superseded_by: null
---

# ADR 0085: Federated governance events from a signed outbox

## Context

The review panel (roadmap item 17, conflict 1) and the client's decision C1
(2026-11-18) rule out a shared governance chain: each product keeps its own
chain, and no module writes into `flow_gov`. The suite still needs one place
that sees every chain: the Manager, which verifies them and records the head
of each in a chain of its own that is never pruned.

Flow already has the parts (ADR 0046): an append-only chain with
`hash = sha256(prev_hash || body)`, hourly signed anchors (P-25), a
pseudonymised export (SE-61) and `governance.verify`. OP-73 asks for an
audit export "from an outbox, continuous, at least once". What was missing:
a format the other products can share, a signature on each delivered item,
ids that make repeated delivery harmless, and a verifier that needs nothing
but the delivered items and a public key.

## Decision

- **One event format for the suite**, `papaia.governance.event/v1`, specified
  in `docs/federation/governance-events-v1.md` with a JSON Schema shipped in
  `papaia_flow_services/documents/governance-event.v1.schema.json`. An event
  is one chain entry or one anchor of one source (product, installation).
  The chain body stays in the product; the event carries type, object,
  actor, the short `detail`, `prev_hash` and `hash`, persons pseudonymised as
  in the SIEM export.
- **Signature**: Ed25519 over `papaia-governance-event-v1\n` followed by the
  canonical JSON of the event (RFC 8785 for the value set used; no floats).
  Flow signs with its existing anchor key (`FLOW_GOVERNANCE_KEY`); the prefix
  keeps these signatures apart from the anchor messages. No new key, no new
  mandatory setting.
- **Idempotent ids**: `<product>:<installation>:<entry|anchor>:<seq>`. Ed25519
  is deterministic and the pseudonyms are keyed, so building an event twice
  gives the same bytes. Receivers deduplicate by id; the same id with other
  bytes is a `conflict`.
- **Outbox** `flow_gov.outbox` (rows never updated) with
  `flow_gov.outbox_position` (filled up to entry and anchor, delivered up to
  position, last failure). The leader of flow-control fills it after the
  export and the anchor of a round (entries, then the anchors up to the last
  entry filled) and delivers it in order. The delivery position moves only
  after the transport confirmed the batch; a failure is recorded and retried
  with a doubling wait up to 300 s. Delivered rows older than 30 days are
  pruned hourly; the outbox can always be filled again from the chain.
- **Transport in this step: a directory.** One JSON-lines file per batch,
  written under a temporary name, synced and renamed. It reaches the Manager
  through a shared volume, or by hand where there is no network path. Enabled
  with `FLOW_FEDERATION_DIR` and requires `FLOW_INSTALLATION_ID`; without
  them nothing is filled. HTTPS and syslog over TLS come with the SIEM
  transport of roadmap item 11 behind the same `Sink` interface.
- **Offline verification** in `federation.verify_events` and the command
  `flow-federation verify DIR --key PEM`: shape, schema version, id, key,
  signature, conflict per line; gaps, links and anchors per source; the
  result is the verified head of each source, from which the next run starts.
  The Manager's verifier is proposed with the same rules
  (`docs/upstream/manager-p01-governance-verifier.md`).

## Consequences

- **Positive**: the products stay decoupled at the database, backup and
  restore layers; the Manager can verify every chain without access to any
  product; repeated delivery is harmless; a later delivery that contradicts
  an earlier one (a rewritten chain) is caught by the receiver.
- **Negative**: the receiver cannot recompute an entry hash, because the body
  stays in the product. It checks that the product signed a contiguous,
  linked sequence; a rewrite before delivery is caught in Flow by
  `governance.verify` against the exported copy and the anchors (T-13), not
  by the receiver.
- **Negative**: the anchor key now signs every event. It stays in
  flow-control on the database host until keys move off it (roadmap item 19).
- **Neutral**: cross-product correlation of pseudonyms needs a shared
  pseudonym key; version 1 does not require one.

## Alternatives considered

- **Write into one shared chain** (Assist's proposal): rejected by C1.
- **A separate signing key for events**: one more mandatory secret with no
  gain while both keys live in the same process; the signing prefix already
  separates the uses.
- **Random event ids**: would turn every repeated fill into new events and
  make deduplication depend on content comparison.
- **Ship the clear body with the event**: the receiver could recompute the
  hash, but persons would leave Flow unpseudonymised (SE-61).

## References

- ADR 0046 (governance chain), ADR 0074 (add-on of the platform)
- `docs/m3/review-panel.md`, conflict 1, roadmap item 17, decision C1
- Spec: SE-60, SE-61, OP-73, P-25, T-13
