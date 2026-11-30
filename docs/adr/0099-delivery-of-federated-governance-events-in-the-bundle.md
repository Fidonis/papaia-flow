---
adr: 0099
title: Deliver the federated governance events into a named volume and hand out the key by an action
status: Accepted
date: 2026-11-18
deciders:
  - WilhelmSebastian
tags:
  - m4
  - audit
  - suite
  - deploy
supersedes: null
superseded_by: null
---

# ADR 0099: Deliver the federated governance events into a named volume and hand out the key by an action

## Context

ADR 0085 built the signed outbox of `papaia.governance.event/v1`. The
leader of flow-control fills and delivers it in its control loop when
`FLOW_FEDERATION_DIR` and `FLOW_INSTALLATION_ID` are set. Neither the dev
stack nor the add-on bundle set them, so nothing was filled.

The receiver is the Manager's verifier (MANAGER-P01). It needs two things:

- the delivered files, read-only;
- the product's public key, taken out of band and never from the delivery
  channel (`docs/federation/governance-events-v1.md`, section 6).

The HTTPS and syslog transports of the events are not built (ADR 0085). The
directory is the only transport.

The installation id is part of every event id
(`flow:<installation>:<kind>:<seq>`). Two environments with their own
databases (AR-36) under the same id would give the receiver conflicting
events.

## Decision

1. **The outbox is on in both stacks.**
   - flow-control sets `FLOW_FEDERATION_DIR=/var/lib/flow/federation`.
   - The outbox loop is the existing round of the leader (ADR 0085): fill
     after export and anchor, deliver, prune after 30 days. No new service.
2. **The installation id is a required setting of the bundle**
   (`PAPAIA_FLOW_INSTALLATION_ID`, prompt with the event id's pattern
   `^[a-z0-9][a-z0-9-]{0,62}$`).
   - It has no default and is not derived from the tenant. One tenant may
     run dev, test and prod, and each needs an id of its own.
   - The dev stack uses `dev`.
3. **Delivery into a volume of its own with a fixed name**:
   `${PAPAIA_PROJECT}-papaia-flow-federation`.
   - Only flow-control writes it. flow-pki-init hands it to uid 10001 with
     mode 0750, and the outbox writes files with mode 0640, so the receiver
     reads as group 10001 or as root.
   - The receiver mounts it read-only as an external volume. The name does
     not depend on the compose project of the add-on.
   - Nothing else of Flow is in that volume.
4. **The public key comes from an action without a network or a secret.**
   - flow-pki-init writes the public half of the anchor key to the
     directory `public` of the PKI volume (`governance-event-key.pem`) at
     every start.
   - The action `federation-key` (service `flow-federation-key`, profile
     `actions`, `network_mode: none`) mounts only that directory and prints
     the file.
   - The operator places the output in the receiver's key directory. The
     key never travels in the event volume.

## Consequences

- **Positive**:
  - Every installation of the bundle produces verifiable events from its
    first start. Delivery is at least once and the receiver deduplicates
    (ADR 0085).
  - The action that hands out the key sees no private key.
- **Negative**:
  - An upgrade of the bundle stops at `PAPAIA_FLOW_INSTALLATION_ID` until
    the operator sets it. This is deliberate: a guessed id could clash with
    another environment for ever.
  - Until the Manager mounts the volume, events pile up in it. Delivered
    rows leave the outbox after 30 days, but the files in the volume stay.
    Their size grows with the chain (one line per entry and anchor).
  - The volume is mounted read-write in flow-control, next to the SIEM copy
    and the block protocol.
- **Neutral**: the HTTPS transport for events can reuse the SIEM channel of
  flow-egress (ADR 0098) once the Manager has an endpoint. That is a change
  of the Manager (MANAGER-P01), not of the bundle.

## Alternatives considered

- **Bind mount into `$PAPAIA_CONFIG_DIR/manager/governance/inbox/`** (as
  sketched in MANAGER-P01): writes into another module's configuration
  directory and depends on its layout. A named volume keeps the data Flow's
  and lets the core decide where to mount it.
- **Default the installation id to the tenant**: dev, test and prod of one
  tenant would collide.
- **An action that runs `flow-federation public-key` on the private key**:
  works, but the action container would mount the directory of
  flow-control with every secret in it.
- **Put the public key into the event volume**: the receiver would take the
  key from the channel it verifies.

## References

- ADR 0074 (add-on), ADR 0085 (outbox), ADR 0098 (SIEM channel)
- `docs/federation/governance-events-v1.md`,
  `docs/upstream/manager-p01-governance-verifier.md`
- Spec: SE-60, SE-61, OP-73, AR-36
