---
adr: 0089
title: Hand connections to trigger providers by poll reference or lease
status: Accepted
date: 2026-11-18
deciders:
  - WilhelmSebastian
tags:
  - providers
  - secrets
  - triggers
supersedes: null
superseded_by: null
---

# 0089. Hand connections to trigger providers by poll reference or lease

## Context

ADR 0053 hands the secrets of a connection to a provider through a one-time
reference. The worker passes that reference with a step call.

ADR 0053's section "Open" left triggers out. A poll is not inside a step
claim, and neither is a standing connection (MQTT, IMAP, a webhook profile
with a key). So nothing could issue a reference for them, and a subscription
did not even record which connection its trigger names.

The requirements on this point:

- SE-93: a trigger provider with a standing connection fetches the secret at
  every connection setup and keeps it no longer.
- OP-85: names the missing hand-over.

A second gap showed up on the way. Action calls carried the name and the
reference of a connection, but never its settings. A provider reading
`connection.config` saw an empty object outside tests.

## Decision

1. **Subscriptions record their connection.** The column `connection` of
   `flow_providers.subscriptions` holds the connection the trigger names. It
   is set on binding. The listing of `/provider/v1/subscriptions` carries the
   name, never settings or secrets.
2. **Pull.** For a subscription with a connection, flow-control answers a
   poll claim with `connection: {name, config, secret_ref}`.
   - The reference is one-time and lives 30 s (P-41).
   - It is bound to the subscription and the epoch of the claim, instead of
     run, step and fence. The references table takes either binding, never
     both.
   - Redeeming it fails with `stale_lease` once the epoch has moved on.
   - flow-poller passes the field on unchanged and never sees a value.
3. **Stream and push.** At every connection setup, the provider holding the
   lease names it: `lease.<epoch>.<unix time>.<subscription>`. It signs this
   with the key of its provider certificate, like any redemption request.
   flow-control answers only if both hold:
   - the certificate's provider holds the lease of that subscription at that
     epoch now: instance open, not disturbed, lease not run out;
   - the time is within 30 s.

   The answer is not spent. It is bound to the lease, the provider
   certificate and the ephemeral key. The eligibility rules of ADR 0053
   (trust, enforced egress, connection approved and bound to the provider)
   apply unchanged.
4. **What the answers carry.** A trigger answer carries
   `connection: {name, config}` beside the sealed values. A connection
   without secrets gets its settings and an empty sealed set. Action calls
   now carry `config` too.
5. **Audit.** Every delivery or refusal is an entry in the governance chain
   with its binding: run and step, or subscription and epoch. The access log
   stays per run.
6. **Toolkit.** The toolkit offers `SecretRedeemer.connection(subscription,
   epoch)`. A provider keeps the answer for one connection setup only. A
   receiver that checks inbound requests with a secret (webhook `hmac`) asks
   again at least every 60 s (P-09).

## Consequences

- **Positive**:
  - Providers of all three delivery modes get settings and secrets on the
    same sealed path.
  - A provider that lost its lease gets nothing any more.
  - Production calls no longer carry an empty `config`.
- **Negative**: the lease holder can repeat a lease redemption within its
  30 s window. This is accepted: only the holder of the certificate key can
  sign it, and the holder may ask again anyway.
- **Neutral**: the change is additive within `v1alpha` (ADR 0009):
  - new optional fields;
  - a wider pattern for `reference`;
  - documented `422` and `503` answers of a poll.

## Alternatives considered

- **Issue a one-time reference with every listing**: rejected.
  - The long poll answers every 30 s, so references would pile up
    unredeemed.
  - A reconnect between two listings would have none.
- **Hand the settings out in the listing**: rejected.
  - The listing goes to every instance of the provider, and the conformance
    stub caches it.
  - Settings belong to the holder of the lease only.

## References

- ADR 0009 (contract versions), ADR 0053 (secret hand-over)
- SE-93, P-41, P-09, OP-85
- AR-63 (leases and epochs)
