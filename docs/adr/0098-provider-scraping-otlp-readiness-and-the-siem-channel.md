---
adr: 0098
title: Scrape the shipped providers, keep OTLP ready without a collector, send the SIEM export through flow-egress
status: Accepted
date: 2026-11-18
deciders:
  - WilhelmSebastian
tags:
  - m4
  - operations
  - observability
  - security
  - deploy
supersedes: null
superseded_by: null
---

# ADR 0098: Scrape the shipped providers, keep OTLP ready without a collector, send the SIEM export through flow-egress

## Context

ADR 0081 and ADR 0082 left three gaps in the add-on bundle:

1. **Providers are not scraped.** A provider has exactly one network (B-04),
   so a metrics network of its own (`flow-m-<process>`) would be a second
   one. Their counters (`flow_provider_actions_total`,
   `flow_provider_events_total`) exist but nobody reads them.
2. **Spans have no target.** Every process can export OTLP/HTTP when
   `FLOW_OTEL_EXPORTER_OTLP_ENDPOINT` is set, but the bundle has no
   collector and the internal networks reach none. The exporter also used
   the proxy settings of the environment, so a provider's `HTTPS_PROXY`
   would have sent its spans to flow-egress.
3. **The SIEM export has no way out.** flow-control has no route out of its
   internal networks (ADR 0055). ADR 0082 left open whether a link
   container or a platform log transport should carry it.

B-04 also asks that flow-control has no route into a provider's egress
target. The spec lists OpenTelemetry under Apache-2.0 as allowed (part 4,
4.7), so licence alone does not rule out a collector image.

## Decision

1. **flow-prometheus joins the one network of each shipped provider**
   (`flow-p-files`, `flow-p-schedule`) instead of giving the provider a
   second network.
   - The provider hosts serve `/metrics` on port 9464 with a token of their
     own from flow-pki-init, as every Flow process does (ADR 0081).
   - The provider answers the scrape itself, so its jobs:
     - follow no redirect, so the scraper cannot be sent to another target
       with a token;
     - keep `honor_labels` off;
     - are bounded: 2000 samples, 10 labels, 200 characters per value,
       1 MB per body.
   - flow-prometheus listens on its own loopback only, so the provider
     cannot call it.
   - It carries `de.fidonis.flow.role: metrics`, and flow-doctor accepts that
     role as a peer on a provider network.
   - flow-egress is still not scraped. It has no single network to share,
     and its connection counts per provider come from the Flow side.
2. **No OTLP collector in the bundle.** Flow does not ship a collector image.
   It wires its side so that one can be attached:
   - Every process and shipped provider passes `FLOW_OTEL_EXPORTER_OTLP_ENDPOINT`
     (`PAPAIA_FLOW_OTLP_ENDPOINT`, empty means off).
   - `FLOW_OTEL_EXPORTER_OTLP_CERTIFICATE` (`PAPAIA_FLOW_OTLP_CA`) names the
     trust anchor, a file under `/certs`. An intermediate CA is accepted, as
     for the SIEM. TLS 1.2 is the minimum.
   - The exporter ignores proxy and CA settings of the environment
     (`trust_env` off) and follows no redirect. So spans never take a
     provider's way out.
   - The attachment points are the per-process metrics networks
     `flow-m-<process>` and the provider networks: a collector of the core
     joins them as flow-prometheus does. CORE-P02 item 3 says what the core
     has to bring.
   - The reasons:
     - A collector of Flow's own would need its own route out to the
       operator's backend, either through flow-egress or a new link.
     - It would be a second image to keep pinned and checked.
     - It would duplicate the collector that CORE-P02 places in the core.
       `flow-prometheus` is already such a stopgap and is to go once the
       core takes scrape fragments.
     - OP-29 asks for export off by default, so the bundle loses nothing
       until an operator has a backend.
3. **The SIEM export leaves through a channel of flow-egress.**
   - A new internal network `flow-siem-out` (`10.231.50.0/24`, gateway
     isolated) has exactly two members: flow-control and flow-egress
     (`10.231.50.10`).
   - flow-egress serves a *channel* `siem` there: a `CONNECT` listener bound
     to that address.
     - Its targets come only from flow-egress's own environment
       (`FLOW_EGRESS_SIEM_TARGET`), the same operator setting as
       `FLOW_SIEM_TARGET` (`PAPAIA_FLOW_SIEM_TARGET`).
     - It never takes targets from the file of approved connections that
       flow-control writes. A compromised flow-control can therefore reach
       the configured SIEM and nothing else.
     - Without a target there is no listener.
     - The subnet of a channel is blocked as a target, like the provider
       subnets, so no provider can tunnel into flow-control's network.
     - Resolution, pinning, logging and the verdict counter are those of
       the providers' proxy. The channel appears as `provider="siem"` in
       `flow_egress_connections_total`.
   - flow-control gets `FLOW_SIEM_PROXY=http://10.231.50.10:3128`:
     - Syslog over TLS opens a `CONNECT` tunnel and starts TLS inside it.
     - HTTPS uses the same tunnel through httpx.
     - TLS stays end to end and is checked against the target's own name.
       flow-egress sees ciphertext only.
     - mTLS (`FLOW_SIEM_CLIENT_CERT`, `FLOW_SIEM_CLIENT_KEY`), the CA and
       the HTTPS token stay files in the config directory
       (`/etc/flow/config/siem/`). Compose holds only their paths.
   - The position per sink (`flow_gov.siem_position`, migration
     `0009_siem_position`) is unchanged. A target that cannot be reached
     keeps its position, and `FlowAuditExportBehind` fires.
   - The directory copy `FLOW_SIEM_EXPORT` stays, because `verify` reads it.

## Consequences

- **Positive**:
  - Provider counters reach flow-prometheus without a second network for
    the provider. B-04 holds, and flow-doctor checks it.
  - The SIEM export works in the bundle without a new image, through the
    one audited exit. Every connection is logged and counted.
  - The OTLP side is complete: an operator or the core only adds a
    collector and sets two variables.
- **Negative**:
  - flow-prometheus is now a member of the provider networks. Its scrape
    client is the one piece a provider can talk to. Redirects are off and
    responses are bounded.
  - flow-egress, which faces the outside and the providers, now shares a
    network with flow-control. Every listener of flow-control there needs
    mTLS or a token, and providers cannot target that subnet through the
    proxy. This is the exposure ADR 0055 accepted for `flow-idp-link`.
  - The operator sets the SIEM target once, but two processes read it. The
    bundle passes the same variable to both, and a static test checks it.
  - Spans still do not leave in the bundle as shipped. That needs the core
    (CORE-P02 item 3) or a collector the operator attaches by hand.
- **Neutral**: syslog keeps the receipt gap of RFC 5425 (ADR 0082). The
  one-hour run of B-21 is still open.

## Alternatives considered

- **A metrics network per provider**: breaks B-04 (one network per provider).
- **Scrape providers through flow-egress**: the proxy would have to accept
  inbound requests towards providers, which turns the exit into an entry.
- **Ship an OpenTelemetry collector in the bundle**: rejected for this
  release, see decision 2. It can be added later as an optional profile, if
  the core does not take CORE-P02 item 3.
- **A socat link for the SIEM like `flow-idp-link`**: needs a container per
  target and an alias equal to the SIEM's host name. It has no allowlist,
  no DNS pinning and no connection log, and it cannot be switched off
  without a profile.
- **Let flow-control publish the SIEM target in the egress target file**:
  flow-control could then open any target for itself.

## References

- ADR 0021 (flow-egress), ADR 0055 (no route out of flow-control), ADR 0081,
  ADR 0082, ADR 0085
- `docs/upstream/core-p02-observability-seam.md`
- Spec: OP-27, OP-29, OP-73, OP-87, B-04, B-21

## Addendum 1 (2027-01-01): sign-in at the collector

`FLOW_OTEL_EXPORTER_OTLP_SECRET_FILE` names a file with the secret of Flow at
the collector, which flow-pki-init writes from `PAPAIA_FLOW_OTLP_SECRET`. An
endpoint with a user, a query or a fragment is not used (ADR 0237). An
endpoint, CA or secret file that is not usable switches the export off instead
of refusing the start. Since ADR 0240 only flow-control and the workers send
spans; providers get none of these settings. The worker reports the action of a
provider as the service `flow-provider`.
