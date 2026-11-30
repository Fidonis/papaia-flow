# CORE-P05: The model gateway over TLS under the profile kritis

| | |
|---|---|
| Target | `papaia` (core) at `fbdb54e` |
| Status | draft, not filed |
| IDs | Flow ADR 0111, Flow ADR 0110 |
| Dependencies | CORE-P04 |
| Patch | no |

## Problem

- The core's services reach the model gateway as plain HTTP on the internal
  network (`http://<gateway>:4000/v1`). Prompts, retrieved documents and run
  data cross that network unencrypted.
- Under `kritis` Flow refuses a model gateway that is not `https` (Flow
  ADR 0110). Without a TLS address of the gateway a `kritis` installation has
  no model calls in Flow.
- The core already keeps a local CA (`${PAPAIA_CONFIG_DIR}/certs/local-ca.crt`)
  and mounts it into several services.

## Proposal

1. **TLS listener.** Under `PAPAIA_SECURITY_PROFILE=kritis` the core serves
   the gateway on the internal network over TLS, for example on port 4443,
   with a server certificate of its local CA for the gateway's service name.
   TLS 1.3 only.
2. **Mutual TLS.** The listener asks module services for a client
   certificate of the local CA and refuses callers without one. The core
   issues one certificate per module (for Flow: `flow-worker`).
3. **No plain path.** Under `kritis` the plain port is not reachable from
   the networks of the add-ons.
4. **Hand-over.** `papaia-ctl addon install` passes to the add-on:
   - `FLOW_LLM_GATEWAY_URL=https://<gateway>:4443/v1`;
   - `FLOW_LLM_GATEWAY_CA_FILE` pointing to the local CA mounted read-only;
   - `FLOW_LLM_GATEWAY_CLIENT_CERT` and `FLOW_LLM_GATEWAY_CLIENT_KEY` for the
     module's client certificate.
5. **Nothing changes under `standard`.**

## Effect on Flow

Flow reads these settings since ADR 0111 and refuses a wrong one at start.
Without this proposal an operator of a `kritis` installation has to put a
TLS proxy in front of the gateway on their own.
