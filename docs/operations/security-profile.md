# Security profile

`FLOW_SECURITY_PROFILE` is `standard` (default) or `kritis` (ADR 0110). The
add-on takes it from the platform-wide `PAPAIA_SECURITY_PROFILE`
(`${PAPAIA_SECURITY_PROFILE:-standard}`; core proposal CORE-P04). Any other
value refuses the start, whatever the profile, so a typing error never falls
back to `standard`.

`standard` changes nothing. Under `kritis` every Flow process (`flow-control`,
`flow-api`, `flow-ingress`, `flow-worker`, `flow-poller`, `flow-egress`,
`flow-provider-host`) refuses to start while one of the following holds, and
names every finding at once:

| Setting | Refused under `kritis` |
|---|---|
| `FLOW_CONNECT_ALLOW_PLAINTEXT` | on (anything but empty, `0`, `false`, `no`, `off`) |
| `FLOW_CONNECT_URL` | set and not `https` |
| `FLOW_CONNECT_CLIENT_CERT`, `FLOW_CONNECT_CLIENT_KEY` | missing while the registry URL is `https` (mutual TLS required) |
| `FLOW_OIDC_ISSUER`, `FLOW_OIDC_JWKS_URL`, `FLOW_OIDC_DISCOVERY_URL`, `FLOW_IDP_TOKEN_URL`, `FLOW_IDP_ADMIN_BASE` | set and not `https` |
| `FLOW_CONTROL_URL`, `FLOW_INGRESS_URL`, `FLOW_CALLBACK_BASE`, `FLOW_API_URL` | set and not `https` |
| `FLOW_LLM_GATEWAY_URL`, `FLOW_MCP_URL`, `FLOW_OTEL_EXPORTER_OTLP_ENDPOINT` | set and not `https` |
| `FLOW_MAIL_ALLOW_PLAINTEXT`, `FLOW_MQTT_ALLOW_PLAINTEXT` | on |
| `FLOW_CONTEXT_MODE` | set to anything but `enforce` (`log`, `off`) |
| `FLOW_LLM_ACCEPT_STANDIN` | on |
| `FLOW_WORKER_STANDINS` | not empty |
| `FLOW_PROVIDER` | a stand-in provider (`sql-standin`) |
| `FLOW_DSN` | `sslmode=disable`, `allow` or `prefer` |
| `FLOW_CONSOLE_URL`, `FLOW_PUBLIC_URL` | set and not `https` (addresses persons receive in a message) |
| `FLOW_LINK_BRIDGES`, `FLOW_LINK_SERVERS` | an address that is not `https` |
| `FLOW_LINK_APPROVE_AT_INSTALL` | on: under `kritis` no installation releases a link; four eyes are always on there, a second person releases (ADR 0122, ADR 0141) |
| `FLOW_NOTIFY_MAIL_MAX_CLASS` | above `internal`: the text of such a message leaves by mail as a pointer only |
| `FLOW_NOTIFY_WEBHOOK_MAX_CLASS` | above `internal`: the title of such a message leaves by webhook as the name of the workflow only |
| `FLOW_HTTP_INTERNAL_TARGETS` | an internal target of a notification channel that is not `https`, or one without the CA of the platform in `FLOW_HTTP_INTERNAL_CA` (ADR 0120); flow-control also refuses to take an `http` target as a proposal |
| `FLOW_EXPORT_KEY` | flow-control without a signing key of bundles apart from `FLOW_GOVERNANCE_KEY` |
| `FLOW_API_RATE_PER_S` | flow-api without a rate limit |

The model gateway is reached over TLS with these settings (ADR 0111):

| Setting | Meaning |
|---|---|
| `FLOW_LLM_GATEWAY_CA_FILE` | CA bundle the gateway's certificate is checked against (for example the platform's local CA); default: system trust store |
| `FLOW_LLM_GATEWAY_CLIENT_CERT`, `FLOW_LLM_GATEWAY_CLIENT_KEY` | client certificate and key for a gateway that asks for mutual TLS; both or neither |

A model with tools (`llm.tools@1`, ADR 0192) calls a tool that writes,
sends or deletes only after a person approved that call.
`FLOW_MODEL_TOOLS_WRITE` set to `off` on flow-control and flow-api lets it
read only: the release check refuses such a tool
(`FLOW-REL-MODEL-TOOL-WRITES`). Unset or `on` keeps the approval as the gate.

`FLOW_EVALUATION_GATE` set to `on` on flow-control and flow-api refuses a
release in which an evaluation case of the workflow fails that passed on
the active version (`FLOW-REL-EVALUATION-WORSE`, ADR 0191). Unset or `off`
shows the comparison on the versions page only.

Under `kritis` the worker speaks TLS 1.3 only to the gateway. A TLS setting
for an `http` gateway, a certificate without its key or an unreadable file
refuses the start and names the variable. The core proposal CORE-P05 has the
core serve the gateway this way under `kritis`.

The `sql` provider also refuses the connection modes `tls: disable` and
`tls: require` (no certificate check) under `kritis`; only `verify-full` is
accepted.

The defaults of the add-on pass `kritis` unchanged
(`deploy/tests/test_wiring_addon.py::test_the_addon_defaults_pass_the_profile_kritis`).

## Four eyes

Flow keeps no four-eyes setting of its own (E-18, ADR 0151). flow-control
reads `approvals.four_eyes` from the platform catalog
(`FLOW_PLATFORM_CATALOG`) and records the value in force for flow-api.

| Profile | Platform catalog | Review of the own version |
|---|---|---|
| `kritis` | any | refused: `FLOW-REVIEW-SELF` (403), the task is missing, also for `flow-admin` |
| `standard` | `approvals.four_eyes: on`, or no valid state yet | refused as under `kritis` |
| `standard` | `approvals.four_eyes: off` (the default) | the author with `flow-reviewer` or `flow-admin` decides the reviewer slot; the chain and the platform row flag `selbstfreigabe: true` |
| `standard` | none (stand-alone) | as with `off` |

A version that writes or sends data from the class `confidential` up, and a
draft of a bundle without a trusted signature, always need a second person
(`FLOW-ACCESS-OWN-WORK` while the setting is off). The designated slots
(`data_owner`, `dpo`, `works_council`) are never filled by an author. Run
approvals never follow the setting: the starter, the initiator and the
person a run acts as never decide them (`FLOW-APPROVAL-SELF`, ADR 0077).
