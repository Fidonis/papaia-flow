# Setting up the IdP realm

Notes for the operator of a standalone installation (ADR 0012, ADR 0056,
ADR 0057, ADR 0129). Flow needs a Keycloak realm with Standard Token
Exchange V2, its clients and one `private_key_jwt` client per service
identity. `flow-idp setup` creates and keeps that state; `flow-doctor
--realm` checks it. In a realm the platform's realm sync manages (a Flow
client carries `papaia.managed=true`), the sync owns Flow's clients and the
tool refuses to run (exit 2).

## Clients and scopes

| Client | Kind | Token exchange | Audience |
|---|---|---|---|
| `flow` | bearer-only | no | `flow`, the API; scope `aud-flow` |
| `flow-engine` | confidential, `private_key_jwt`, optional `offline_access` | yes, own tokens only | never |
| `flow-console` (with `console_client_jwks`) | confidential, `private_key_jwt`, code flow with PKCE S256 | yes, own tokens only | never |
| `flow-cli` (with `cli = true`) | public, device flow | no | never |

No client that exchanges is an audience, so a token another module
exchanged for `flow` cannot be exchanged again by Flow (MN-07). The scope
of Flow's audience is `aud-flow`; the scope `flow` without prefix is gone.
The console and the CLI ask for `aud-flow` as an optional scope, never as a
default scope. The resource scopes (named like their resource until steps
ask for `aud-<audience>` through the kit) are optional at `flow-engine` and
the service identities; a client of Flow is never a resource (a resource
named `flow-*`, `svc-flow-*` or `papaia-flow-*`, which includes the service
identities and the directory client, is refused with exit 2).

The tool creates no client policy and no client profile. It removes the
retired policy and profile `flow-downscope` (the downscoping executor broke
the exchange with `scope=aud-<a>`) and the retired scope `flow`. It never
changes a client that is not Flow's: `default_scope_clients`,
`decision_clients` and the `client_id` of `[[identities]]` and `[directory]`
accept Flow clients only (`flow-*`, `svc-flow-*`, `papaia-flow-*`; the four
client names are not service identities), and unknown keys are refused.
Reported (exit 1), not changed:

- a client with a Flow name that another module owns (`papaia.owner` is set
  and not `flow`): its settings, key, scopes and roles stay;

- a foreign client that holds `flow:approval.decide` (remove it by hand); a
  client of Flow that holds it without being in `decision_clients` loses it;
- a foreign client that still holds the retired scope `flow`, for example a
  client an earlier version listed in `exchange_clients`. Deleting the scope
  would remove it from that client, so it stays until the client is moved
  to `aud-flow`; the next run then removes it;
- a resource client that exists without `papaia.owner=flow` and differs from
  a bearer-only resource, for example a client of another module. Resource
  clients the tool creates carry `papaia.owner=flow` and are kept in shape;
- a resource scope that exists without the audience mapper and without
  `papaia.owner=flow`: adding the mapper would give every client holding it
  a further audience. The scope stays as it is and is assigned to no client
  of Flow; audience scopes the tool creates carry `papaia.owner=flow`.

On an upgrade the tool removes a key an earlier setup gave `flow`
(`jwks.string`, `jwks.url`); `flow` is bearer-only, so a client secret
Keycloak still stores for it cannot be used. `flow-doctor --realm` reports a
key on `flow`.

Every change the tool applies is recorded by the IdP's admin events (enable
them in the realm); the tool itself writes no audit row.

## Server settings

Done once in the Keycloak server configuration, not by the tool:

- feature `token-exchange-standard:v2` on;
- legacy feature `token-exchange` (V1) off.

## Keys

The key of `flow-engine` is written by `flow-pki keys` (file
`idp-client.pem`, public part `idp-client-jwks.json`). Each service identity
gets its own key, kept on the host of `flow-control`:

```sh
flow-pki idp-identity svc-flow-reports --out /etc/flow/idp-identities
```

`flow-control` reads the directory from `FLOW_IDP_IDENTITY_KEYS`. Only the
public `<identity>-jwks.json` files leave that host.

A workflow's `run_as.identity` names one of these identities. Workflows
accept only names of the form `svc-flow-<purpose>`, one per purpose; runs
started by events of add-ons use `svc-flow-events`. A schedule or event
workflow without such an identity is refused, and a start without a named
identity creates no run (ADR 0133).

In the platform an account exists only because a manifest declares it.
flow-api and flow-control read Flow's manifest from `FLOW_MANIFEST` (the
add-on always binds `deploy/papaia-addon/papaia-app.yaml` read-only to
`/etc/flow/papaia-app.yaml`, whatever its `PAPAIA_MODE`) and accept as `run_as.identity` only an account
of `exposes[].service_accounts`; any other is 403
`FLOW-SERVICE-ACCOUNT-UNDECLARED` and gets no token. Declare the accounts an
installation needs there; `svc-flow-notify` is Flow's own and no workflow
runs as it. When the IdP refuses an account's grant (locked, disabled or
deleted), its runs halt with `identity_revoked` and the persons who may
assign the account are told (ADR 0169).

The identity provider gives the same answer (`invalid_client`) when the
account's client assertion fails, for example after a key rotation whose new
key is not in the client's JWKS, or with a wrong JWKS. Flow cannot tell this
apart from a locked account: the runs of the account halt for good with
`identity_revoked` and the notice speaks of a locked account. Before you
rotate the key of a service account, put the new key into its JWKS next to
the old one; after a mistake, fix the key and start the halted runs again
(they cannot be released).

## Desired state

```toml
realm = "flow"
engine_client_jwks = "idp-client-jwks.json"
# console_client_jwks = "console-jwks.json"   (creates flow-console)
# cli = true                                  (creates flow-cli)
resources = ["provider-sql"]

[[identities]]
client_id = "svc-flow-reports"
description = "Service identity of the report workflows"
jwks = "identities/svc-flow-reports-jwks.json"
```

Paths are relative to `--keys-dir`. A configuration in which two clients
share a key is refused, and so are the settings of earlier versions
`flow_client_jwks` (now `engine_client_jwks`), `flow_client` and
`exchange_clients` (other modules reach Flow through the platform's
pairings).

## Person directory (ADR 0061)

With `FLOW_DIRECTORY_SOURCE` set, flow-control reads the users of the realm
with its own client. Create its key with
`flow-pki idp-identity flow-directory --out keys/directory` and add:

```toml
[directory]
jwks = "directory/flow-directory-jwks.json"
# client_id = "flow-directory"   (default)
```

The tool gives this client `realm-management/view-users` as service-account
role and in its scope, nothing else; `flow-doctor --realm` reports any other
role, the marker role and full scope. Where the realm defines the
provider's scope `kc-admin-api` (Keycloak 26.8), the tool also assigns it to
this client as a default scope: the administration API refuses a token
without the audience that scope adds (`<frontend URL>/admin/realms/<realm>`)
with 401, whatever roles it carries. The scope grants no right; the doctor
reports a directory client without it. A failed reconciliation logs the
HTTP status and `FLOW_IDP_ADMIN_BASE`, never a token; `flow-doctor
--directory` in flow-control says whether the directory holds an active
person. While the provider does not know the client (401 `invalid_client`)
and no person was ever recorded, flow-control says so once instead of in
every round; every other failure stays a warning in each round. In the
platform the client is set up by hand, see "Person directory" in
deploy/papaia-addon/README.md. flow-control settings:

| Setting | Meaning |
|---|---|
| `FLOW_DIRECTORY_SOURCE` | `idp` (groups from the realm) or `scim` (groups from the SCIM endpoint); unset: no directory |
| `FLOW_DIRECTORY_SYNC_S` | reconciliation interval, 30 to 900 s (P-11), default 300 |
| `FLOW_DIRECTORY_IDP_KEYS` | directory holding the private key of `flow-directory` |
| `FLOW_DIRECTORY_CLIENT_ID` | client id, default `flow-directory` |
| `FLOW_DIRECTORY_REPORT` | file for the state of the last round (`filled`, `no_account`, `failing`), read by `flow-doctor --bundle`; unset: log only |
| `FLOW_IDP_ADMIN_BASE` | `https://idp.example/admin/realms/<realm>` |
| `FLOW_SCIM_PORT` | port of the internal SCIM endpoint (source `scim`), default 8446 |
| `FLOW_SCIM_KEYS` | file of SCIM bearer keys, one `<kid> <sha256 hex of the key>` per line |

Rotate a SCIM key by adding the new line, switching the IdP connector and
removing the old line; flow-control reads the file again when it changes.

## Run

```sh
flow-idp setup --config idp.toml --keys-dir keys/ \
  --idp https://idp.example --admin-token-file token --dry-run   # review
flow-idp setup --config idp.toml --keys-dir keys/ \
  --idp https://idp.example --admin-token-file token             # apply
```

| Exit | Meaning |
|---|---|
| 0 | realm in the desired state, no doctor error |
| 1 | a doctor error or a note remains (for example a server setting) |
| 2 | configuration error or a realm the platform manages, nothing changed |
| 3 | `--dry-run`: changes pending |

The admin token needs `manage-clients`, `manage-realm` and `view-users` in
the realm; use a short-lived token and do not keep it. The tool deletes
only the retired objects named above: remove dropped identities and
resources in the IdP by hand.

## Rotation of an identity key

Move the old key file away, run `flow-pki idp-identity` again, restart
`flow-control` and run `flow-idp setup`. The dry run shows the new `kid`.
Steps of that identity fail with `token` between the restart and the setup
run; plan the rotation in a quiet minute.
