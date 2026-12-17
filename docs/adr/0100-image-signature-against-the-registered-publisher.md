---
adr: 0100
title: Check a new provider image against the registered publisher
status: Accepted
date: 2026-11-18
deciders:
  - WilhelmSebastian
tags:
  - providers
  - security
  - registration
supersedes: null
superseded_by: null
---

# ADR 0100: Check a new provider image against the registered publisher

> Amended by ADR 0186 on 2026-12-16: a capability change is approved by a
> second person while `approvals.four_eyes` is on; while it is off the
> registering person may approve it.

## Context

SE-96 splits changes of a provider into two classes:

- (a) A maintenance change is a new image digest with unchanged
  capabilities, schemas, trust level and egress targets. It needs a
  signature check against the registered publisher and one administrator.
  It needs no second person and pauses no run.
- (b) Everything else is a capability change. It needs a second person, and
  the affected capability is locked until approval.

T-70 tests three cases:

| Case | Expected |
|---|---|
| unchanged capabilities, valid signature | one administrator suffices |
| invalid signature | refused |
| changed egress targets | capability change with a second person |

Until now every registration over the API was `proposed` and needed a second
person (ADR 0050, ADR 0066). Class (a) did not exist, and the registration
named no publisher. The template signs the image with the customer's own key
(`cosign sign --key`, ADR 0079), but Flow had nothing to check that signature
against.

OP-102 also asks `papaia-ctl` to start only signed images. That part belongs
to the core and is not covered here.

## Decision

1. **The publisher is part of the registration.**
   - `POST /api/v1/providers` takes an optional `publisher`, which holds
     `image` (the repository, without tag or digest) and `keys` (1 to 5 PEM
     public keys, ECDSA P-256 or Ed25519).
   - It also takes `image_digest`, the declared image.
   - Both are stored with the registration. A second person approves them
     together with manifest, endpoint and trust level. A pending
     registration does not change the approved publisher (T-40).
2. **Maintenance change, `POST /api/v1/providers/{name}/maintenance`.** Only
   `flow-admin` may call it, with the same right as registration. The
   request carries `manifest`, `image_digest` and `signature {payload,
   signature}`, which are the `Payload` and `Base64Signature` of `cosign
   download signature`. Flow-control checks, in this order:
   - The provider has an accepted registration and no pending proposal.
     Otherwise it answers `FLOW-PROVIDER-NOT-MAINTAINABLE`.
   - The trust level is `operator`. For `platform`, the release signature
     covers the image (SE-96 a). For `external`, no image can be checked
     (S6), so endpoint identity and capability hash carry the check.
   - The approved registration names a publisher.
   - A key of that publisher signed the exact payload bytes. The payload is
     the simple-signing format and names the publisher's repository and
     the declared digest. Any other result is
     `FLOW-PROVIDER-SIGNATURE-REFUSED`, and nothing changes.
   - The new manifest equals the approved one except `metadata.version` and
     `spec.conformance`. If so, the change is accepted at once:
     - the registration stays `accepted`;
     - the administrator is recorded as the decider;
     - the reason names the image and the publisher.

     If not, it is a capability change and is stored as `proposed` for a
     second person (SE-96 b), and the approved registration stays in force.
   The comparison is stricter than the capability hash: a changed
   connection schema or secret list is a capability change too.
3. **Audit.** The command is chained in the governance chain as
   `provider.maintained` with object `<name>@<digest>`. Like every governed
   command, it writes a `requested` entry, then `done` or `failed`.
4. **CLI.** `flow provider register` takes `--publisher-image`,
   `--publisher-key` (repeatable) and `--image-digest`. `flow provider
   maintain <manifest> --image-digest <d> --signature <file>` takes the JSON
   line of `cosign download signature`.

## Consequences

- T-70 is shown at the registry (`test_maintenance.py`) and over the API
  (`test_provider_maintenance.py`). The signature check is shown on its own
  in `test_publisher.py`, including a valid signature of the same publisher
  for another image.
- Flow adds no dependency. The check uses `cryptography` and does not run
  `cosign`. Flow does not fetch the signature from a registry, because the
  administrator hands it in.
- A new publisher key is a change of the registration. It needs a second
  person, so a stolen administrator account cannot add its own key and then
  roll out images alone.
- Open:
  - The registry does not yet compare the declared digest with the digest
    of the running image (OP-102, second sentence). Flow does not learn the
    digest of a running container. That needs the start check in
    `papaia-ctl` or an admission policy (OP-102, B-13).
  - A session is still checked against the current manifest digest. During
    a rolling swap, instances of the old build stop at their next session.
    `POST /v1/drain` and two builds side by side (OP-101, B-11) are not
    done.
  - Keyless signatures (certificate and transparency log) are not accepted.

## Alternatives considered

- **Run `cosign verify` in flow-control.** Rejected. It adds a binary to
  the service image and a registry connection from flow-control, which has
  no route out (ADR 0055).
- **Accept a maintenance change by capability hash only.** Rejected. The
  connection part of the manifest is not in the hash, and secrets follow it.

## References

- SE-96, T-70, OP-101, OP-102, OP-107; ADR 0050, ADR 0066, ADR 0079
- `packages/flow-contract/src/papaia_flow_contract/publisher.py`
