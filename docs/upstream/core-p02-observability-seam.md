# CORE-P02: Observability seam for add-ons

| | |
|---|---|
| Target | `papaia` (core) at `717dc5b` |
| Status | draft, not filed |
| IDs | Review panel roadmap item 11; Flow ADR 0081, ADR 0082, ADR 0098, ADR 0099; OP-27, OP-29, OP-73, OP-76 |
| Dependencies | None |
| Patch | follows when the core maintainers agree on the design |

## Problem

- The core runs one Prometheus, `litellm-prometheus`, in the compose file of
  the model gateway. Its configuration `prometheus.yml` next to that file is
  fixed to the model gateway. An add-on cannot contribute a scrape job or a
  rule file.
- Nothing in the core routes an alert to a person: there is no Alertmanager
  and no mail or chat route.
- There is no OpenTelemetry collector. Studio sends OTLP/HTTP logs to an
  endpoint the operator brings; Flow sends spans the same way. Neither has a
  target inside the platform.
- There is no shared log transport. Studio and Flow each write RFC 5424 over
  TLS on their own. An add-on whose control process has no route out (Flow,
  ADR 0055) needs its own exit for an outside SIEM.
- So Flow runs a Prometheus of its own (`flow-prometheus`, same pin and
  settings as the core's), and its SIEM export leaves through a channel of
  its own egress proxy (ADR 0098). Its spans have no target in the bundle.

## Proposal

1. **Scrape and rule fragments from add-on manifests.** An add-on declares
   `observability.metrics` in `papaia-app.yaml`:
   - the scrape jobs (service, port, token file);
   - the path of a rule file.

   The core renders the jobs and rules into its Prometheus. The core's
   Prometheus joins only the metrics networks the add-on names: one per
   process, with nothing else on them. It reads the token files from a
   volume the add-on fills.
2. **Alert routing.** An Alertmanager in the core with one route per
   add-on, configured in the core's `.env`: mail through the core's SMTP
   settings, or a webhook. Rules keep their `runbook_url` annotation.
3. **OTLP collector.** An OpenTelemetry collector in the core:
   - It accepts OTLP/HTTP over TLS on an internal network per add-on.
   - It exports to the operator's backend.
   - It is off unless the operator configures that export, matching OP-29.
4. **Log transport.** A small relay on an internal network per add-on that
   accepts RFC 5424 over TLS (RFC 5425) and forwards to the operator's SIEM.
   Add-ons then need no outbound route of their own. The relay keeps no
   copy.

## What Flow has ready (ADR 0098, ADR 0099)

The Flow side of each item is wired, so the core only has to attach:

| Item | Flow side, in the add-on bundle | What the core has to bring |
|---|---|---|
| 1 Scrape | one internal network per process (`flow-m-control`, `flow-m-api`, `flow-m-ingress`, `flow-m-worker`, `flow-m-poller`) and the provider networks (`flow-p-files`, `flow-p-schedule`); `/metrics` on port 9464; one token per target in the `prometheus` directory of the volume `flow-pki` (`metrics-<process>.token`, `metrics-provider-<id>.token`); jobs and bounds in `integration/papaia-flow/prometheus/prometheus.yml`, rules in `flow-slo.rules.yml` | a manifest key for scrape jobs and a rule file; joining add-on networks by name (today compose names them `papaia-flow_flow-m-*`; fixed names would follow with the key); a read-only mount of the token directory; scrape jobs of a provider without redirects and with sample and size limits |
| 2 Alerts | every alert has `severity`, `summary` and `runbook_url` | Alertmanager and one route per add-on |
| 3 OTLP | every process but the providers reads `FLOW_OTEL_EXPORTER_OTLP_ENDPOINT` (`PAPAIA_FLOW_OTLP_ENDPOINT`, empty = off) and `FLOW_OTEL_EXPORTER_OTLP_CERTIFICATE` (`PAPAIA_FLOW_OTLP_CA`, a file under `/certs` = `$PAPAIA_CONFIG_DIR/certs`); OTLP/HTTP JSON to `<endpoint>/v1/traces`, TLS 1.2 or later, no proxy, no redirect | a collector that accepts OTLP/HTTP over TLS on the networks of flow-control and flow-worker (one name for all, e.g. `otel-collector:4318`), a certificate from a CA in `$PAPAIA_CONFIG_DIR/certs`, export to the operator's backend, off by default |
| 4 Logs | `FLOW_SIEM_TARGET` takes `tcp+tls://` and `https://`; today it goes out through the channel `siem` of flow-egress over `flow-siem-out` | a relay on an internal network that flow-control may join; then `PAPAIA_FLOW_SIEM_TARGET` points to the relay and the channel stays unused |

The federated governance events (`papaia.governance.event/v1`) are not part
of this proposal: they go to the Manager through the volume
`${PAPAIA_PROJECT}-papaia-flow-federation` (MANAGER-P01, ADR 0099).

## Effect on Flow

With 1 and 2, Flow drops `flow-prometheus` and ships only its scrape jobs
and `flow-slo.rules.yml`. With 3, `PAPAIA_FLOW_OTLP_ENDPOINT` points to the
collector and spans leave the bundle; without it they stay off. With 4,
`FLOW_SIEM_TARGET` points to the relay, and flow-control's channel through
flow-egress (ADR 0098) can go.
