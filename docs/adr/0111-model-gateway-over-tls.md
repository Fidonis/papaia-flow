---
adr: 0111
title: The model gateway over TLS with an own trust anchor and mutual TLS
status: Proposed
date: 2026-11-19
deciders:
  - WilhelmSebastian
tags:
  - security
  - language-model
  - operations
supersedes: null
superseded_by: null
---

# ADR 0111: The model gateway over TLS with an own trust anchor and mutual TLS

## Context

- `flow-worker` sends prompts and run data to the model gateway of the
  platform (ADR 0084). The platform hands its services the gateway as plain
  HTTP on the internal network (`http://<gateway>:4000/v1`).
- Under the security profile `kritis` every Flow process refuses a
  `FLOW_LLM_GATEWAY_URL` that is not `https` (ADR 0110, section 7). With the
  gateway as the platform serves it today, a `kritis` installation therefore
  has no `llm@1` steps.
- The worker could only reach an `https` gateway with a certificate from the
  system trust store. The platform signs its internal certificates with its
  own local CA, and a gateway that asks for a client certificate could not be
  reached at all.

## Decision

1. **Trust anchor.** `FLOW_LLM_GATEWAY_CA_FILE` names the CA bundle against
   which the worker checks the gateway's certificate, for example the local
   CA of the platform. The named file is a trust anchor, also when it is an
   intermediate CA. Without it the system trust store applies.
2. **Mutual TLS.** `FLOW_LLM_GATEWAY_CLIENT_CERT` and
   `FLOW_LLM_GATEWAY_CLIENT_KEY` are the worker's certificate and key for a
   gateway that asks for mutual TLS. They are set together or not at all.
3. **TLS versions.** At least TLS 1.2 under `standard`. Under `kritis` only
   TLS 1.3; a gateway that offers less is not sent to (`not_sent`).
4. **Refusing the start.** The worker refuses to start, naming the variable
   and never the content of a file, when:
   - a TLS setting is set for an `http` gateway;
   - only one of certificate and key is set;
   - the CA bundle, the certificate or the key cannot be read.
5. **`kritis` stays as it is.** It still refuses an `http` gateway; there is
   no switch that lets it accept plain HTTP. Requiring a client certificate
   is the gateway's decision; Flow sends one when configured.
6. **`standard` changes nothing.** Without the new settings the worker uses
   the gateway as before.
7. **Core.** CORE-P05 proposes that the core serves the gateway over TLS
   with a certificate of its local CA under `PAPAIA_SECURITY_PROFILE=kritis`
   and hands the add-ons the `https` address and the CA file.

## Consequences

- **Positive**: `llm@1` works under `kritis` as soon as the platform serves
  the gateway over TLS; prompts and run data no longer cross the internal
  network in plain text; a gateway can restrict its callers by certificate.
- **Negative**: until CORE-P05 or an equivalent is in place, a `kritis`
  installation of the platform still has no model calls in Flow; the
  operator provides the worker's client certificate.
- **Neutral**: the gateway client has a default timeout of 10 s; a model
  call keeps its own limit (`GATEWAY_TIMEOUT_S` of the language model
  module).
- **Evidence**: checked against a local TLS server standing in for the
  gateway (CA, server and client certificates generated per test run), not
  against the platform's gateway:
  `packages/flow-services/tests/test_gateway_tls.py`.

## Alternatives considered

- **A switch that lets `kritis` accept an `http` gateway** — would weaken
  the profile for the most sensitive data a run sends; rejected.
- **Trusting the system store only** — the platform's internal certificates
  come from its own CA; operators would have to change the image's store.
- **Reusing the worker certificate of the Flow CA** — that CA is Flow's own
  (ADR 0034); the gateway belongs to the core and trusts the core's CA.

## References

- ADR 0034 (Flow certificate authority), ADR 0084 (language model calls),
  ADR 0110 (security profile `kritis`)
- [CORE-P05](../upstream/core-p05-model-gateway-over-tls.md)
