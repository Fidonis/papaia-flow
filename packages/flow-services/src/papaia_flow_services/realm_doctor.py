"""``flow-doctor realm``: is the IdP set up as ADR 0012, ADR 0056 and ADR 0129 require?

Reads the realm over the Keycloak admin API (read only) and reports errors:

* T-17, SE-04: the legacy token exchange (``TOKEN_EXCHANGE``, V1) is on, or
  Standard Token Exchange V2 is off;
* T-17, SE-04: a Flow client (``flow-engine`` or a service identity, i.e. a
  client whose service account has the marker role) holds the
  realm-management role ``impersonation``, directly or through a composite;
* ISB-P01, RE-01: client ``flow`` is not bearer-only or has token exchange
  (it is only the audience of the API); client ``flow-engine`` does not
  authenticate with ``private_key_jwt``, has ``fullScopeAllowed`` or no
  standard token exchange;
* ISB-P01, RE-57, MN-07: a client scope or a client adds ``flow-engine``,
  ``flow-console`` or ``flow-cli`` as audience, or a scope ``aud-<one of
  them>`` exists: no client that exchanges or signs in is an audience;
* PLT-16, MN-03: an enabled client policy has no condition that limits it
  to named clients or scopes (``client-roles``, ``client-scopes``,
  ``client-attributes``), so it reaches the clients of every module; or a
  client profile uses ``downscope-assertion-grant-enforcer`` (it breaks
  the exchange with ``scope=aud-<a>``; the former ``flow-downscope``);
* T-14, SE-03: the service account of a Flow client holds an administration
  or break-glass role, or a service identity has ``fullScopeAllowed``;
* ADR 0057: a service identity does not authenticate with
  ``private_key_jwt`` or has no registered key, or two Flow clients share a
  credential (the same public key under any ``kid``, or the same key URL);
* ADR 0061: the directory client ``flow-directory`` (if present) does not
  use ``private_key_jwt``, holds more than the read roles of users and
  groups, is marked as a service identity, or shares a credential; or the
  realm defines the provider's scope ``kc-admin-api`` and the directory
  client lacks it as a default scope (the administration API then refuses
  its token with 401 and the directory never fills).
* SE-48 b: the client ``flow-console`` (if present) may not ask for the
  scope ``flow:approval.decide``, or the realm has no such client scope: the
  console could then decide no approval, which nothing else shows before a
  person decides.
* ADR 0069, SE-12 b: no mapper puts the Keycloak user id into the claim
  ``person_id``, or a mapper fills it from anything else. A user attribute
  or the user name can be changed, and a person who can change the own
  ``person_id`` can approve the own release.

Where Flow owns the realm (standalone, bundled identity provider)
:func:`check_person_roles` adds (FLO-17, FLO-35): each of the four catalog
roles ``flow-member``, ``flow-author``, ``flow-reviewer`` and ``flow-admin``
exists, the clients that sign persons in carry them in their scope, and the
first administrator named at the installation holds ``flow-admin``. A
missing role is named.

The admin token is read from a file (never from the command line).
"""

from __future__ import annotations

import json
from collections.abc import Callable
from typing import Any
from urllib.parse import urlencode

from papaia_flow_contract.context import jwk_thumbprint
from papaia_flow_services import names
from papaia_flow_services.exchange import FORBIDDEN_ROLES

Get = Callable[[str], Any]
MARKER_ROLE = "flow-service-identity"
DECISION_SCOPE = "flow:approval.decide"
DOWNSCOPE = "downscope-assertion-grant-enforcer"
# Conditions that limit a client policy to named clients or scopes (PLT-16-A1);
# grant-type, any-client or client-access-type name no set of clients.
LIMITING_CONDITIONS = frozenset({"client-roles", "client-scopes", "client-attributes"})


PERSON_CLAIM = "person_id"
# ADR 0069: the claim carries the Keycloak user id, which nobody can change.
PERSON_MAPPER = "oidc-usermodel-property-mapper"
PERSON_PROPERTY = "id"


def _person_id(clients: list[dict[str, Any]], scopes: list[dict[str, Any]]) -> list[str]:
    """Every mapper of ``person_id`` takes the Keycloak user id; at least one exists."""
    owners = [("client", c["clientId"], c) for c in clients]
    owners += [("client scope", s["name"], s) for s in scopes]
    errors, found = [], False
    for kind, name, owner in owners:
        for m in owner.get("protocolMappers") or []:
            config = m.get("config") or {}
            if config.get("claim.name") != PERSON_CLAIM:
                continue
            source = m.get("protocolMapper")
            if source == PERSON_MAPPER and config.get("user.attribute") == PERSON_PROPERTY:
                found = True
                continue
            errors.append(
                f"{kind} {name} fills {PERSON_CLAIM} from {source}"
                f" ({config.get('user.attribute')}); only the Keycloak user id"
                " (ADR 0069, SE-12 b)"
            )
    if not found and not errors:
        errors.append(f"no mapper puts the Keycloak user id into {PERSON_CLAIM} (ADR 0069)")
    return errors


def _features(get: Get) -> list[str]:
    enabled = {f["name"]: f["enabled"] for f in get("/admin/serverinfo").get("features", [])}
    errors = []
    if enabled.get("TOKEN_EXCHANGE"):
        errors.append("legacy token exchange (TOKEN_EXCHANGE, V1) is enabled (SE-04, T-17)")
    if not enabled.get("TOKEN_EXCHANGE_STANDARD_V2"):
        errors.append("Standard Token Exchange V2 is disabled (SE-52)")
    return errors


AUDIENCE_MAPPER = "oidc-audience-mapper"
_AUDIENCE_KEYS = ("included.custom.audience", "included.client.audience")


def _never_audiences(clients: list[dict[str, Any]], scopes: list[dict[str, Any]]) -> list[str]:
    """ISB-P01, RE-57: no client of Flow that exchanges or signs in is an audience."""
    owners = [("client", c["clientId"], c) for c in clients]
    owners += [("client scope", s["name"], s) for s in scopes]
    errors = []
    for kind, name, owner in owners:
        found = {
            str((m.get("config") or {}).get(key))
            for m in owner.get("protocolMappers") or []
            if m.get("protocolMapper") == AUDIENCE_MAPPER
            for key in _AUDIENCE_KEYS
        } & names.NEVER_AUDIENCE
        if kind == "client scope" and name in names.NEVER_AUDIENCE_SCOPES:
            found.add(names.NEVER_AUDIENCE_SCOPES[name])
        errors += [
            f"{kind} {name} makes {audience} an audience (ISB-P01, RE-57)"
            for audience in sorted(found)
        ]
    return errors


def _policies(get: Get, base: str) -> list[str]:
    """PLT-16-A1: every policy is limited to named clients or scopes; MN-03:
    no downscoping executor."""
    errors = []
    for profile in get(f"{base}/client-policies/profiles").get("profiles", []):
        if any(e.get("executor") == DOWNSCOPE for e in profile.get("executors", [])):
            errors.append(
                f"client profile {profile.get('name')} uses {DOWNSCOPE}, which breaks"
                " the exchange with scope=aud-<a> (MN-03)"
            )
    for policy in get(f"{base}/client-policies/policies").get("policies", []):
        kinds = {c.get("condition") for c in policy.get("conditions", [])}
        if policy.get("enabled") and not kinds & LIMITING_CONDITIONS:
            errors.append(
                f"client policy {policy.get('name')} is not limited to named clients or scopes"
                f" (conditions {sorted(str(k) for k in kinds)}) and reaches every client (PLT-16)"
            )
    return errors


def _api_client(client: dict[str, Any]) -> list[str]:
    exchange = (client.get("attributes") or {}).get("standard.token.exchange.enabled")
    if client.get("bearerOnly") is not True or exchange == "true":
        return [f"client {names.API} must be bearer-only without token exchange (ISB-P01, RE-01)"]
    attrs = client.get("attributes") or {}
    if attrs.get("jwks.string") or attrs.get("jwks.url"):
        return [f"client {names.API} holds a key; it is bearer-only and needs none (ADR 0129)"]
    return []


def _engine_client(client: dict[str, Any]) -> list[str]:
    errors = []
    if client.get("clientAuthenticatorType") != "client-jwt":
        errors.append(f"client {names.ENGINE} does not use private_key_jwt (SE-52)")
    if client.get("fullScopeAllowed", True):
        errors.append(f"client {names.ENGINE} has fullScopeAllowed (SE-03, T-14)")
    if (client.get("attributes") or {}).get("standard.token.exchange.enabled") != "true":
        errors.append(f"client {names.ENGINE} has no standard token exchange (SE-52)")
    return errors


def _account_roles(
    get: Get, base: str, client: dict[str, Any], mgmt: str
) -> tuple[set[str], set[str]]:
    user = get(f"{base}/clients/{client['id']}/service-account-user")
    realm = {r["name"] for r in get(f"{base}/users/{user['id']}/role-mappings/realm/composite")}
    managed = {
        r["name"] for r in get(f"{base}/users/{user['id']}/role-mappings/clients/{mgmt}/composite")
    }
    return realm, managed


def _credentials(client: dict[str, Any]) -> set[str]:
    """Fingerprints of the ``private_key_jwt`` credential of a client."""
    attrs = client.get("attributes", {})
    found: set[str] = set()
    if attrs.get("use.jwks.url") == "true" and attrs.get("jwks.url"):
        found.add("url:" + str(attrs["jwks.url"]))
    if attrs.get("use.jwks.string") == "true" and attrs.get("jwks.string"):
        try:
            keys = json.loads(str(attrs["jwks.string"])).get("keys", [])
        except (ValueError, AttributeError):
            keys = []
        for jwk in keys:
            if isinstance(jwk, dict) and jwk.get("kty") == "EC":
                found.add("key:" + jwk_thumbprint(jwk))
    return found


def _shared(owners: dict[str, list[str]]) -> list[str]:
    groups = {tuple(sorted(set(names))) for names in owners.values() if len(set(names)) > 1}
    return [f"clients {', '.join(g)} share a credential (ADR 0057)" for g in sorted(groups)]


DIRECTORY_CLIENT = "flow-directory"
# The provider's scope with the audience of its administration API (Keycloak 26.8).
ADMIN_API_SCOPE = "kc-admin-api"
# The only realm-management roles of the directory client (ADR 0061).
DIRECTORY_ROLES = frozenset({"view-users", "query-users", "query-groups"})


def check_decision_scope(get: Get, realm: str) -> list[str]:
    """SE-48 b: the console asks the identity provider for the scope of a
    decision. Without the scope in the realm, or while the console may not
    ask for it, every approval is refused only when a person decides. Not a
    part of :func:`check_realm`: a realm set up without a console that
    decides is whole, it just decides nothing there."""
    base = f"/admin/realms/{realm}"
    console = next((c for c in get(f"{base}/clients") if c["clientId"] == names.CONSOLE), None)
    if console is None:
        return []
    cannot = "approvals cannot be decided in the console"
    scopes = get(f"{base}/client-scopes") or []
    if all(s.get("name") != DECISION_SCOPE for s in scopes):
        return [f"{cannot}: the realm has no client scope {DECISION_SCOPE} (SE-48)"]
    held = {
        s.get("name")
        for kind in ("optional", "default")
        for s in get(f"{base}/clients/{console['id']}/{kind}-client-scopes") or []
    }
    if DECISION_SCOPE not in held:
        return [
            f"{cannot}: client {names.CONSOLE} may not ask for the scope"
            f" {DECISION_SCOPE} (SE-48); assign it as an optional client scope"
        ]
    return []


def check_realm(get: Get, realm: str) -> list[str]:
    """Errors of ``realm``; ``get`` returns the parsed JSON of an admin API path."""
    base = f"/admin/realms/{realm}"
    errors = _features(get)
    clients = get(f"{base}/clients")
    mgmt = next((c["id"] for c in clients if c["clientId"] == "realm-management"), None)
    by_name = {c["clientId"]: c for c in clients}
    missing = [f"client {n} is missing" for n in (names.API, names.ENGINE) if n not in by_name]
    if missing:
        return [*errors, *missing]
    engine = by_name[names.ENGINE]
    errors += _api_client(by_name[names.API]) + _engine_client(engine)
    errors.extend(_policies(get, base))
    scopes = get(f"{base}/client-scopes") or []
    errors.extend(_never_audiences(clients, scopes))
    errors.extend(_person_id(clients, scopes))
    owners: dict[str, list[str]] = {c: [names.ENGINE] for c in _credentials(engine)}
    for client in clients:
        if not client.get("serviceAccountsEnabled") or mgmt is None:
            continue
        name = client["clientId"]
        realm_roles, managed = _account_roles(get, base, client, mgmt)
        if name == DIRECTORY_CLIENT:
            errors.extend(_directory_client(client, realm_roles, managed, owners))
            errors.extend(_directory_audience(get, base, client, scopes))
            continue
        if name != names.ENGINE and MARKER_ROLE not in realm_roles:
            continue
        if "impersonation" in managed:
            errors.append(f"client {name} holds the impersonation role (SE-04, T-17)")
        managed.discard("impersonation")  # reported above
        forbidden = sorted(
            (realm_roles & FORBIDDEN_ROLES) | {f"realm-management/{r}" for r in managed}
        )
        if forbidden:
            errors.append(f"client {name} holds administration roles {forbidden} (SE-03, T-14)")
        if name != names.ENGINE and client.get("fullScopeAllowed", True):
            errors.append(f"service identity {name} has fullScopeAllowed (SE-03, T-14)")
        if name != names.ENGINE:
            errors.extend(_identity_credential(client, owners))
    return errors + _shared(owners)


def _directory_client(
    client: dict[str, Any],
    realm_roles: set[str],
    managed: set[str],
    owners: dict[str, list[str]],
) -> list[str]:
    name = client["clientId"]
    errors = []
    if MARKER_ROLE in realm_roles or realm_roles & FORBIDDEN_ROLES:
        errors.append(f"client {name} must not be a service identity or admin (ADR 0061)")
    extra = sorted(managed - DIRECTORY_ROLES)
    if extra:
        errors.append(f"client {name} holds more than reading users {extra} (ADR 0061)")
    if client.get("fullScopeAllowed", True):
        errors.append(f"client {name} has fullScopeAllowed (ADR 0061)")
    return errors + _identity_credential(client, owners)


def _directory_audience(
    get: Get, base: str, client: dict[str, Any], scopes: list[dict[str, Any]]
) -> list[str]:
    if not any(s.get("name") == ADMIN_API_SCOPE for s in scopes):
        return []
    assigned = get(f"{base}/clients/{client['id']}/default-client-scopes") or []
    if any(s.get("name") == ADMIN_API_SCOPE for s in assigned):
        return []
    return [
        f"client {client['clientId']} lacks the default scope {ADMIN_API_SCOPE}: the"
        " administration API refuses its token (401) and the directory stays empty (ADR 0061)"
    ]


def _identity_credential(client: dict[str, Any], owners: dict[str, list[str]]) -> list[str]:
    name = client["clientId"]
    if client.get("clientAuthenticatorType") != "client-jwt":
        return [f"client {name} does not use private_key_jwt (ADR 0057)"]
    found = _credentials(client)
    if not found:
        return [f"client {name} has no registered key (ADR 0057)"]
    for credential in found:
        owners.setdefault(credential, []).append(name)
    return []


# The clients of Flow that sign persons in or act for them; each carries the
# catalog roles in its scope, so a token of the person names the role.
ROLE_CLIENTS = (names.CONSOLE, names.ENGINE, names.CLI)


def check_person_roles(get: Get, realm: str, first_admin: str | None) -> list[str]:
    """Errors of the person roles of a realm Flow owns (FLO-17, FLO-35): the
    four catalog roles exist, the clients of Flow that are present carry them
    in their scope, and ``first_admin`` (when named) holds ``flow-admin``."""
    base = f"/admin/realms/{realm}"
    present = {r.get("name") for r in get(f"{base}/roles") or []}
    errors = [
        f"realm role {role} is missing (FLO-35)" for role in names.CATALOG_ROLES
        if role not in present
    ]  # fmt: skip
    for client in get(f"{base}/clients") or []:
        if client.get("clientId") not in ROLE_CLIENTS:
            continue
        scoped = {r.get("name") for r in get(f"{base}/clients/{client['id']}/scope-mappings/realm")}
        lacking = [r for r in names.CATALOG_ROLES if r in present and r not in scoped]
        if lacking:
            errors.append(
                f"client {client['clientId']} does not carry the roles {', '.join(lacking)}"
                " in its scope; no token of a person names them"
            )
    if first_admin is None:
        return errors
    query = urlencode({"username": first_admin, "exact": "true"})
    found = [u for u in get(f"{base}/users?{query}") or [] if u.get("username") == first_admin]
    if not found:
        return [*errors, f"the first administrator {first_admin} is missing"]
    held = {r.get("name") for r in get(f"{base}/users/{found[0]['id']}/role-mappings/realm")}
    if names.ADMIN_ROLE not in held:
        errors.append(f"the first administrator {first_admin} does not hold {names.ADMIN_ROLE}")
    return errors


def http_get(idp: str, token: str) -> Get:  # pragma: no cover - needs an IdP
    import httpx  # noqa: PLC0415 - only the realm check needs it

    client = httpx.Client(base_url=idp, headers={"Authorization": f"Bearer {token}"}, timeout=30)

    def get(path: str) -> Any:
        answer = client.get(path)
        answer.raise_for_status()
        return answer.json()

    return get
