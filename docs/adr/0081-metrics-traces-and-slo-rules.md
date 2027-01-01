---
adr: 0081
title: Metrics, traces and SLO rules of Flow
status: Accepted
date: 2026-11-18
deciders:
  - WilhelmSebastian
tags:
  - operations
  - observability
  - deploy
supersedes: null
superseded_by: null
---

# ADR 0081: Metrics, traces and SLO rules of Flow

## Context

The operations requirements set out what Flow has to show:

- OP-27: `/metrics` with a minimum list.
- OP-87: one schema for the metrics of all providers.
- OP-93: `flow_freeze_seconds`.
- OP-29: OpenTelemetry export, off by default; the `traceparent` reaches the
  provider. B-20 accepts one trace from the trigger to the provider action.
- OP-76: the SLO table as Prometheus rules with runbook links. B-24 accepts
  only alerts that link to an existing runbook.
- Metrics carry no personal data and no payload of a run (SE-61, DS-03).

Flow is an add-on of the papaia platform and uses platform services as
integrated services (ADR 0074). What the platform offers today:

- One Prometheus (`litellm-prometheus`, `prom/prometheus:v3.16.0`) for the
  model gateway. It reads a bearer token from a file, keeps 15 days,
  publishes no port and carries the label `de.fidonis.role: metrics`.
- No general observability seam: no scrape fragments for add-ons, no shared
  rule directory, no alert routing, no OpenTelemetry collector.
- Other modules serve the Prometheus text format themselves (Assist with a
  label guard) and send OTLP/HTTP in JSON (Studio).

The Flow processes live on internal networks (ADR 0036, 0055). A provider
has exactly one network (B-04), and flow-control never joins a shared
network.

## Decision

1. **Text format and OTLP without new dependencies.**
   - `papaia_flow_contract.metrics` writes the Prometheus text format:
     counters, gauges, histograms and collectors that run at scrape time.
   - Label names come from a closed list. Values that look like a UUID or a
     pseudonym are refused (`LabelRefusedError`), so a person id cannot
     become a series by mistake.
   - `papaia_flow_contract.tracing` implements the W3C trace context and an
     OTLP/HTTP JSON span exporter, as Studio does for logs:
     - HTTPS only, with a bounded queue.
     - Attribute keys come from a closed list; an error records its class
       only.
     - The exporter is on only when `FLOW_OTEL_EXPORTER_OTLP_ENDPOINT` is
       set (OP-29).
2. **One metrics listener per process.**
   - Each process (flow-control, flow-api, flow-ingress, worker, poller,
     flow-egress, provider host) serves `/metrics` on a port of its own when
     `FLOW_METRICS_PORT` is set.
   - It does so only with `FLOW_METRICS_TOKEN_FILE` (at least 32 bytes); the
     process refuses to start without it.
   - Requests compare the bearer token in constant time.
   - Every process measures freezes on the monotonic clock
     (`flow_freeze_seconds`, `flow_freezes_total`).
3. **Installation metrics from the database in flow-control.**
   - At each scrape, flow-control reads the OP-27 list:
     - runs by state, run duration, queue depth and age;
     - trigger and schedule delay;
     - backlog, subscriptions, dead letter and lost events;
     - database size and replay delay, restore hold;
     - export backlog and lag per sink, block protocol backlog.
   - The run tables are read through `papaia_flow_engine.ops`, so `flow_exec`
     stays private to the engine (AR-03).
   - Histograms observe each run once, by a watermark on the run id or the
     end time. After a restart they start at the newest run.
   - Review rates per workflow appear only from 5 runs (P-34).
4. **One provider metric schema.**
   - The toolkit counts `flow_provider_actions_total{action,outcome}` and
     `flow_provider_events_total{outcome}` for every provider (OP-87).
   - Ingress and egress count per provider on the Flow side:
     - offered events by outcome;
     - connections by verdict, never the target.
5. **The trace of a run.**
   - A run stores the `traceparent` of its start (engine migration; the
     database checks the format):
     - The API takes the span of the request.
     - A trigger run continues the CloudEvents attribute `traceparent` of its
       event, or starts a trace of its own.
   - Every claim carries the trace of its run. The worker opens the span of
     the step in it and sends that span as the `traceparent` header to the
     provider. The provider continues the trace in its action span.
6. **A Flow-owned Prometheus with the platform's settings.**
   - The dev stack and the add-on bundle run `flow-prometheus`, with the same
     image pin, retention and token-file scheme as the platform's Prometheus.
   - The isolation rule of Flow forbids joining the platform's network, so
     Flow cannot use the platform's instance.
   - Each scraped process shares one internal network `flow-m-<process>` with
     flow-prometheus and with nothing else.
   - flow-pki-init writes one token per process: the process holds its own
     token, flow-prometheus holds all of them.
   - The web port of flow-prometheus listens on 127.0.0.1 inside the
     container; operators use `promtool query` through `docker compose exec`.
   - The configuration and the rules live once, in
     `deploy/papaia-addon/integration/papaia-flow/prometheus/`. The dev stack
     mounts the same files.
7. **SLO rules and runbooks.**
   - `flow-slo.rules.yml` turns the SLO table into recording rules and
     alerts:
     - intake without 5xx, as a burn rate;
     - trigger start within 2 s;
     - schedule within 5 s;
     - queue age within 30 s;
     - no lost event;
     - audit export within 60 s.
   - The same file holds alerts for the limits:
     - review age 4 h (GW-27) and review rate (GW-68);
     - replication lag (GW-46) and database quota (GW-42);
     - waiting runs (GW-12) and dead letter (OP-33);
     - restore hold, freezes and block protocol backlog (OP-95).
   - Every alert links to a section of `docs/operations/runbooks.md`.
   - Static tests check three things: the links resolve, every metric a rule
     uses is served by the code, and promtool accepts the rules and passes
     their unit tests.

## Consequences

- No new dependency.
- Two images to keep in step with the platform: the PostgreSQL and the
  Prometheus pin.
- **Providers and flow-egress are not scraped in the bundle.** A metrics
  network for a provider would give it a second network (B-04). The Flow
  side covers part of their view:
  - ingress counts offered events per provider;
  - egress counts connections per provider;
  - workers count steps per type.
  The provider counters exist and are served when a provider host runs with
  `FLOW_METRICS_PORT`.
- Traces leave the containers only when an OTLP collector is reachable over
  HTTPS. The bundle has none, and the internal networks give the processes
  no route to one. The export stays off until the platform offers a
  collector (see the upstream proposal `core-p02-observability-seam.md`).
- Alerts fire in flow-prometheus but reach no person. The platform has no
  alert routing; the same upstream proposal covers it.
- Not covered yet:
  - The back channel of providers (`reach: back_channel`) and subflow runs
    do not carry the trace.
  - The lead time of approvals (OP-115) is not a metric yet.
  - The runbooks are in English only.
- The SLO targets are rules, not measurements. None of the thresholds has
  been measured against a running installation.

## Addendum 1 (2027-01-01): a trace of its own with a collector

With an OTLP endpoint a run has a trace of its own, and only that one leaves Flow
(ADR 0237). HTTP requests are no spans any more, and the spans and their fields
follow the trace contract. Without an endpoint decision 5 holds as it is, and so
do the metrics.
