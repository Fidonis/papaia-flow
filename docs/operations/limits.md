# Limits

## Rate limit of the API

Every call of the API and of the tool endpoint is charged to one bucket per
person or service identity (ADR 0117).

| Setting | Meaning |
|---|---|
| `FLOW_API_RATE_PER_S` | calls per second; empty: no limit |
| `FLOW_API_RATE_BURST` | size of the bucket (default 20) |
| `FLOW_API_RATE_ROLES` | other limits per role, `<role>=<per second>:<burst>,...`; the most generous role of the caller applies |

The add-on sets 20 calls per second with a burst of 40
(`PAPAIA_FLOW_API_RATE_*`). Under the security profile `kritis` flow-api
refuses to start without a limit. A refused call answers `429`
`FLOW-API-RATE-LIMITED` with `Retry-After`; decisions on approvals and
releases, kill switches and break-glass are never limited. Buckets idle for
a day are deleted; a person's erasure deletes theirs.

## Quotas of runs

```sh
flow quota list
flow quota set workflow:invoice-check --runs-per-hour 200 --concurrent-per-starter 5
flow quota set folder:/finance --runs-per-day 5000
flow quota set workflow:invoice-check --clear
```

A quota counts starts by persons and service identities, retries and
resumed runs. Starts by triggers have the rate of their subscription. A
refused start answers `429` with `FLOW-QUOTA-RUNS-EXCEEDED` or
`FLOW-QUOTA-CONCURRENT-EXCEEDED`.

`flow_api_rate_limited_total{operation}` and
`flow_quota_refused_total{code}` feed the alerts `FlowApiRateLimited` and
`FlowQuotaRefusals` (runbooks.md).

## Trying a workflow without effects

```sh
flow workflow dry-run invoice-check --samples samples.json
flow workflow dry-run --file invoice-check.yaml --regression invoice-check.regression.yaml
flow workflow step-test invoice-check classify --samples samples.json
```

A dry run replays samples or a regression file and answers the trace; a
step with an effect is rendered, never executed.
