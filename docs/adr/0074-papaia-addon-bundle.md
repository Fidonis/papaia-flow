---
adr: 0074
title: papaia Flow as an integrated add-on of the papaia platform
status: Accepted
date: 2026-11-18
deciders:
  - WilhelmSebastian
tags:
  - deployment
  - integration
  - keycloak
  - addon
supersedes: null
superseded_by: null
---

# ADR 0074: papaia Flow as an integrated add-on of the papaia platform

## Context

The client decided (2026-11-18) that every papaia module is its own module.
papaia Studio is installed as an add-on of the core and is deeply integrated
with it, and Flow follows the same pattern. The knowledge map is part of
Manager and the core, not a module. Flow uses the platform's own services and
does not bring adapters for them:

- the core's Keycloak is the identity provider and token broker;
- the core's reverse proxy publishes the API;
- LibreChat uses Flow's MCP surface with the person's own token;
- the knowledge map finds workflows through `find_workflows`.

Until now Flow had only the dev stack, which runs its own Keycloak. The add-on
contract of the core (read only: `papaia/docs/architecture.md` § 6, Studio's
`deploy/papaia-addon/`, the catalogue checker
`papaia-addons/tools/components.py`) offers these mechanisms:

- one manifest, `papaia-app.yaml`;
- one network shared with the core (`networks.app_network`), to which core
  services are attached;
- `env_prompts` with `default_from_core`;
- `local_ca_env`;
- integration fragments for nginx and LibreChat;
- `install_notes`.

Later generations add `actions` (maintenance commands with fixed arguments)
and `knowledge:` (map entries). The generation number of `knowledge:` is not
decided: core branches disagree. Studio states `addon_api: 2` with an
`@UNDECIDED@` marker, and Flow does the same.

## Decision

### 1. Bundle

`deploy/papaia-addon/` follows Studio's layout:

- `papaia-app.yaml`;
- a hardened `docker-compose.yml`;
- `.env.example` with `GENERATE_*` secrets;
- `README.md` with the generated components table;
- `CHANGELOG.md`;
- `integration/` with the nginx reference, the LibreChat fragment and Flow's
  own configuration: environment files per stage, egress, realm setup and a
  works-council example.

The bundle passes the catalogue checker unchanged.

### 2. Integrated services, no adapters

| Platform service | How Flow uses it |
|---|---|
| Keycloak (core) | Issuer and keys for flow-api; private_key_jwt client `flow`, token exchange, downscoping policy and directory reader for flow-control. The realm state comes from `flow-idp setup` as action `idp-setup` (idempotent), and `doctor` checks it. `person_id` is the Keycloak user id (ADR 0069), so Flow keeps no mapping. |
| Reverse proxy (core) | Publishes `/api/` and `/mcp/` of flow-api; everything else returns 404. No port is published by the bundle. |
| LibreChat (core) | MCP surface `use` with OAuth, the person's own token; `build` is not offered in chat. |
| Knowledge map (core profile, Manager) | One delegating entry `papaia-flow.workflows`; `find_workflows` answers live with the asking person's rights (ADR 0070). No workflow is listed in the map. |
| Studio | Same purpose categories and works-council route (ADR 0073). The policy file has the shape of Studio's preset block. |
| Backup (core) | The core backs up the project's volumes; `flow-pki` is listed because the audit chain cannot be verified without it. |

### 3. Separation is kept inside the platform

The add-on keeps every network boundary of the dev stack (ADR 0036, 0038,
0044, 0053, 0055). The static tests compare the two stacks.

Only flow-api and a link container `flow-idp-link` join the shared network.
flow-control holds the database and the signing keys, so it never joins it.
It reaches Keycloak only through the link, on an internal network, under the
alias `keycloak`. TLS passes through the link, and flow-control verifies
Keycloak's certificate itself.

Every container runs read-only, with `cap_drop: [ALL]`, `no-new-privileges`,
a memory limit and rotated logs. Only PostgreSQL and the key setup keep the
capabilities they need to hand directories to their users.

### 4. Proof

`make addon-smoke` starts the bundle as shipped:

- it runs next to a throw-away Keycloak with TLS under the name `keycloak`;
- it seeds `.env.example` as the installer does: every question of the
  manifest (`env_prompts`) is answered from the core's values, the default of
  the question, a throw-away secret of the run or
  `deploy/papaia-addon/tests/smoke-answers.txt`; a question none of these
  answers fails the test with its name (`scripts/smoke_answers.py`);
- it runs `idp-setup` twice: 9 changes, then 0;
- it runs `doctor`;
- it checks that flow-control reads the directory through the link and is
  not on the shared network;
- it checks that egress is enforced for each provider.

The CI workflow runs it on every pull request and every push to a milestone
branch, the nightly workflow every night; the scheduled run of the default
branch starts the nightly workflow on every `releases/x.y.z` branch
(`scripts/dispatch_nightly.py`).

## Consequences

- **Positive:**
  - Flow is installed, upgraded and backed up like Studio.
  - Identity, proxy, chat and map are the platform's own, not copies.
  - The hardening is tested, not only described.
- **Negative:**
  - The actions need a realm administration token in the add-on's config
    directory. The operator deletes it afterwards, as Studio's notes ask for
    its secrets.
  - Without `actions` in the core, the README gives the `docker compose run`
    commands.
  - flow-ingress may restart once on first start while flow-control
    provisions its database role. The smoke test showed one restart; restart
    policy covers it.
- **Open (proposals, not changes to other repositories):**
  - The core decides the generation numbers of `actions` and `knowledge:`.
  - Studio and Flow both carry their own copy of the purpose vocabulary
    (SUITE-P02).

## References

- ADR 0036, 0038, 0044, 0053, 0055, 0057, 0061, 0069, 0070, 0073
- papaia core `docs/architecture.md` § 6.1–6.2 (read only)
- papaia Studio `deploy/papaia-addon/` (read only)
- papaia-addons `tools/components.py` (read only)
