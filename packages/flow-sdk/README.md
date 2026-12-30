# papaia Flow provider SDK

Building blocks for a provider of the contract `v1alpha` (AR-35). The handbook
for provider authors is [docs/providers/handbook.md](../../docs/providers/handbook.md).

| Module | What |
|---|---|
| `provider`, `schema` | Decorator API; manifest schemas from type annotations |
| `app` | Provider side of the contract (`/v1`) |
| `runs` | The run a call belongs to, for a provider that declares it (ADR 0230) |
| `client` | Flow side client: sessions, subscriptions, delivery, back channel, artifacts |
| `stream`, `buffer`, `event_ids`, `compaction` | Stream bridge, GW-56 buffers, AR-64 ids, filters |
| `backchannel` | Action calls fetched from flow-ingress |
| `artifacts` | Rows as JSON-lines artifact pages (ADR 0080) |
| `runtime` | The provider process: mTLS, signing, secret redemption |
| `init` | `flow-provider-init`: a provider repository from the template (ADR 0079) |
| `conformance`, `flow_stub`, `badprovider` | `flow-provider-test` (AR-60) |

MIT, like the rest of the repository (decision A1).
