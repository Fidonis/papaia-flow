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
| `FLOW_LINK_APPROVE_AT_INSTALL` | on: under `kritis` no installation releases a link; four eyes are always on there, a second person releases (ADR 0122, ADR 0141, ADR 0205) |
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

Flow keeps no four-eyes setting of its own (E-18, ADR 0151, ADR 0205).
flow-control reads `approvals.four_eyes` from the platform catalog
(`FLOW_PLATFORM_CATALOG`) and records the value in force for flow-api. The
setting is the one switch for every approval of Flow: no approval needs two
persons whatever it says.

| Profile | Platform catalog | Approval by the person who asked |
|---|---|---|
| `kritis` | any | refused, also for `flow-admin`: a second person decides |
| `standard` | `approvals.four_eyes: on`, or no valid state yet | refused as under `kritis` |
| `standard` | `approvals.four_eyes: off` (the default) | allowed; the chain and the platform row flag `selbstfreigabe: true` |
| `standard` | none (stand-alone) | as with `off` |

"The person who asked" is, per approval:

| Approval | Person | Refusal while on |
|---|---|---|
| Release of a version (every slot, also `data_owner`, `dpo`, `works_council`, `service_account`, and the confirmation of a promotion) | the submitter and every author; one person in several slots | `FLOW-REVIEW-SELF` (reviewer slot), `FLOW-ACCESS-OWN-WORK`, `FLOW-RELEASE-SAME-PERSON` |
| Release of a link of an add-on, resumption of a suspended link | the person who asked, the person who suspended | `FLOW-LINK-SAME-PERSON` |
| Provider registration | the registering person | `FLOW-PROVIDER-SAME-PERSON` |
| Publisher key of bundles | the proposer | `FLOW-PUBLISHER-SAME-PERSON` |
| Connection version (slots `admin`, `data_owner`) | the creator; one person in both slots | `FLOW-CONNECTION-SAME-PERSON` |
| Lookup table, settings of a workflow | the proposer | `FLOW-LOOKUP-SAME-PERSON`, `FLOW-SETTINGS-SAME-PERSON` |
| Notification channel | the proposer | `FLOW-NOTIFY-CHANNEL-SAME-PERSON` |
| Break-glass access to payloads | the activating person | `FLOW-API-EMERGENCY-REFUSED` (`second_person`) |
| Approval step of a run (`approval@1`) | the starter, the initiator and the person the run acts as, also through a deputy | `FLOW-APPROVAL-SELF` |

Neither the data class of a version or a link function nor an unsigned
bundle keeps a second person while the setting is off. Roles, designations,
the right to assign a service account, fresh sign-ins, time limits and
reasons are checked as before. An unsigned bundle and a release that names
a service account still need a release before the first activation.

Run approvals (`approval@1`) follow the setting like every other approval
(ADR 0077, ADR 0205): while it is off the starter finds the task in the
task list and is told about it; while it is on the task is not offered to
the starter. A setting that cannot be read counts as on. Delegations keep
their rule: a person never stands in for themselves.
