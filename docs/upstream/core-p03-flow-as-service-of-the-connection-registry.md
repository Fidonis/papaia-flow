# CORE-P03: Flow as a service of the connection registry

| | |
|---|---|
| Target | `papaia` (core) at `717dc5b` with the profile `connections` of papaia ADR 0012 (proposed) |
| Status | draft, not filed |
| Names | written against `717dc5b`; since core 1.10.0 the registry is `papaia-connect` (profile and service `connect`, `CONNECT_SERVICE_CLIENTS`, attachable as `connect` from generation 9, papaia ADR 0021) and Flow's variables are `PAPAIA_FLOW_CONNECT_*`; the text below keeps the names of `717dc5b` |
| IDs | SE-25, T-23; Flow ADR 0108 |
| Dependencies | papaia ADR 0012 accepted; CORE-P01 (`person_id` is the Keycloak user id) |
| Patch | no |

## Problem

- Flow can read the values of a connection from the connection registry of
  the core (Flow ADR 0108). It asks with a client-credentials token of the
  client `flow-control` and the service name `flow`.
- The realm template of the core declares no client `flow-control` with a
  service account. The registry's `CONNECTIONS_SERVICE_CLIENTS` is empty in
  the core, so the registry refuses every call of Flow.
- The registry is on `papaia-net` (`http://connections:8080`); the add-on
  contract has no entry that lets Flow's `flow-control` attach to it.

## Proposal

1. **Client.** When the add-on `papaia-flow` and the profile `connections` are
   both installed, the core creates a confidential client `flow-control` with
   a service account, client-credentials grant only, no other flow, no realm
   or client roles, and no `person-id` scope (ADR 0069: a service token never
   carries `person_id`). Its secret goes into the add-on's `.env` as
   `PAPAIA_FLOW_CONNECTIONS_CLIENT_SECRET`, generated once.
2. **Service entry.** The same installation adds `flow-control=flow` to
   `CONNECTIONS_SERVICE_CLIENTS`.
3. **Network.** flow-control never joins a shared network (Flow ADR 0055);
   it reaches Keycloak through a link container of the add-on. A second link
   container to `connections:8080` needs the registry attachable from the
   add-on (`networks.attach: [connections]`), and attaching to a profile that
   is not installed must be a no-op in the core. The core sets
   `PAPAIA_FLOW_CONNECTIONS_URL` to the address of that link when the
   profile is installed.
4. **Nothing without the profile.** Without `connections` none of the above
   happens and Flow keeps its built-in store only.

## Acceptance criteria (tests)

- With both installed, a client-credentials token of `flow-control` is
  accepted by `POST /api/v1/use` as service `flow`; a person token is not.
- A token of `flow-control` carries no `person_id`.
- Without the profile `connections`, the realm has no client `flow-control`
  and the Flow add-on `.env` has an empty `PAPAIA_FLOW_CONNECTIONS_URL`.

## Security impact

The registry trusts the service to name the person. Flow names only a person
who created the connection version in force or approved it as data owner
(Flow ADR 0108). The client secret of `flow-control` opens every account whose
owner allowed the service `flow`; it is kept like the other secrets of the
add-on and rotated with them.
