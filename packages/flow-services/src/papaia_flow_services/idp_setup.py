"""``flow-idp setup``: bring the IdP realm of a standalone Flow into the state
Flow needs (ADR 0012, ADR 0056, ADR 0057, ADR 0129); idempotent.

The installation describes the desired state in a TOML file::

    realm = "flow"
    engine_client_jwks = "idp-client-jwks.json"  # public key of flow-engine
    console_client_jwks = "console-jwks.json"    # optional: flow-console
    cli = true                                   # optional: flow-cli
    resources = ["provider-sql"]                 # OIDC resources (audiences)
    default_scope_clients = []                   # Flow clients that ask for
                                                 # the resource scopes by default
    decision_clients = []                        # Flow clients that may ask for
                                                 # flow:approval.decide (SE-48)
    person_roles = true                          # optional: the realm is Flow's
                                                 # own; create the catalog roles
    [[identities]]
    client_id = "svc-flow-reports"
    description = "Service identity of the report workflows"
    jwks = "identities/svc-flow-reports-jwks.json"

Clients (RE-01, ISB-P01): ``flow`` is the bearer-only audience of the API and
cannot exchange; ``flow-engine`` exchanges with ``private_key_jwt`` and may
ask for ``offline_access``; ``flow-console`` signs persons in and exchanges
its own tokens only; ``flow-cli`` is public and uses the device flow. None of
the last three is ever an audience, so no token another module exchanged for
``flow`` can be exchanged again by Flow (MN-07). The scope of Flow's own
audience is ``aud-flow`` (PLT-12, FLO-35).

JWKS paths are relative to ``--keys-dir``; they hold public keys only (a
private member ``d`` is refused). The tool works over the admin API, never
over a realm import, so the built-in client scopes stay as they are, and it
only touches what Flow owns: its clients, one bearer-only client and one
audience scope per resource, one ``private_key_jwt`` client with its own key
per service identity (ADR 0057), the marker role and its scopes, and the
client scopes ``person-id`` (``person_id``) and ``flow-groups`` (the full
group paths as ``kc_groups``, FLOW-097) of the clients that sign persons in. It creates
no client policy and no client profile; the retired ``flow-downscope`` and
the retired scope ``flow`` are removed (MN-03). A foreign client is never
changed: a setting that would change one is refused (every client the
configuration names, service identities and the directory client included,
has a name of Flow); a client another module owns (``papaia.owner`` other
than ``flow``) although its name has Flow's form, a foreign client holding the
decision scope or the retired scope ``flow``, and a resource client or
resource scope Flow did not create (no ``papaia.owner=flow``), are reported
(exit 1), not changed (FLO-34). A client of Flow that holds the decision scope
without being named for it loses it (SE-48 b). ``flow`` keeps no key of an
earlier setup; bearer-only, it cannot use a client secret Keycloak still
stores for it.

In a realm the platform manages (a Flow client carries ``papaia.managed``),
the platform's realm sync owns Flow's clients; the tool refuses to run there
and changes nothing (FL-21).

``--dry-run`` prints the changes and changes nothing; without it the changes
are applied and the realm is checked with the checks of ``flow-doctor
--realm``. Exit codes: 0 in the desired state and no doctor error, 1 doctor
errors or notes, 2 usage or configuration error or a managed realm, 3
changes pending (``--dry-run``).

``--console-url`` names the origin of the console (``FLOW_CONSOLE_URL``):
``flow-console`` then gets exactly the redirect ``<origin>/auth/callback``,
the web origin, the post-logout address ``<origin>/`` and the back-channel
logout ``<origin>/auth/backchannel-logout`` (ADR 0147), so the console signs
in after an installation without a step by hand. Without it the addresses of
the client are left as they are. ``flow-engine`` then takes the grant of a
delegation at ``<origin>/auth/delegation/callback`` (ADR 0172) and the silent
sign-in of a test run at ``<origin>/auth/test-run/callback`` (ADR 0179), both
with the code flow and PKCE ``S256``; without the address it signs nobody in.

``person_roles = true`` (only where Flow owns the realm: the bundled
identity provider of the standalone edition) creates the four catalog roles
``flow-member``, ``flow-author``, ``flow-reviewer`` and ``flow-admin`` of the
naming register (FLO-35), puts them into the scope of ``flow-console``,
``flow-engine`` and ``flow-cli`` (the clients have no full scope, so without
it no token of a person names a role) and, with ``--first-admin NAME``, gives
``flow-admin`` to the first administrator named at the installation. A role
that is there stays; a second run changes nothing. Persons and their role are
managed with ``flow-idp persons`` (:mod:`papaia_flow_services.idp_persons`).

The admin token is read from a file (never from the command line).
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import tomllib
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol
from urllib.parse import urlencode, urlsplit

from papaia_flow_contract.context import jwk_thumbprint
from papaia_flow_services import names
from papaia_flow_services.realm_doctor import (
    AUDIENCE_MAPPER,
    MARKER_ROLE,
    ROLE_CLIENTS,
    check_person_roles,
    check_realm,
)
from papaia_flow_services.trial_sign_in import CALLBACK_PATH as TRIAL_CALLBACK

# Retired: the downscoping policy broke the exchange with scope=aud-<a> (MN-03).
RETIRED_POLICY = "flow-downscope"
MANAGED = "papaia.managed"
# The module that created a client (attribute of the platform's realm sync).
OWNER = "papaia.owner"
OFFLINE_SCOPE = "offline_access"
# The provider's own scope that adds the audience its administration API
# asks for (``<frontend URL>/admin/realms/<realm>``). Keycloak 26.8 refuses a
# token without it with 401, whatever roles it carries; an older provider
# defines no such scope and checks no such audience. It grants no right.
ADMIN_API_SCOPE = "kc-admin-api"
# The callback of the grant page at the holder (ADR 0139); the one of the
# silent sign-in of a test run (TRIAL_CALLBACK) is served by flow-api (ADR 0179).
GRANT_CALLBACK = "/auth/delegation/callback"


class Api(Protocol):
    def get(self, path: str) -> Any: ...
    def post(self, path: str, body: Any) -> None: ...
    def put(self, path: str, body: Any) -> None: ...
    # A removal of role mappings names the roles in its body.
    def delete(self, path: str, body: Any = None) -> None: ...


@dataclass(frozen=True)
class Identity:
    client_id: str
    description: str
    jwks: dict[str, Any]


@dataclass(frozen=True)
class Desired:
    realm: str
    engine_jwks: dict[str, Any]
    resources: tuple[str, ...]
    default_scope_clients: tuple[str, ...]
    identities: tuple[Identity, ...]
    # Flow clients that may ask for the decision scope of approval tasks
    # (SE-48 b, ADR 0077).
    decision_clients: tuple[str, ...] = ()
    # Client of the directory reconciliation (ADR 0061): reads users only.
    directory: Identity | None = None
    # The console (private_key_jwt) and the command line, when installed.
    console_jwks: dict[str, Any] | None = None
    cli: bool = False
    # Origin of the console (ADR 0147); None leaves the addresses of the client alone.
    console_url: str | None = None
    # The realm is Flow's own: the catalog roles exist and the clients of
    # Flow carry them (FLO-17, FLO-35); the first administrator holds flow-admin.
    person_roles: bool = False
    first_admin: str | None = None


class ConfigError(ValueError):
    pass


def _public_jwks(path: Path) -> dict[str, Any]:
    try:
        jwks = json.loads(path.read_text("utf-8"))
    except (OSError, ValueError) as exc:
        raise ConfigError(f"{path}: {exc}") from exc
    keys = jwks.get("keys") if isinstance(jwks, dict) else None
    if not isinstance(keys, list) or not keys:
        raise ConfigError(f"{path}: no keys")
    for jwk in keys:
        if not isinstance(jwk, dict) or "d" in jwk or jwk.get("kty") != "EC" or "kid" not in jwk:
            raise ConfigError(f"{path}: expected public EC keys with kid")
    return {"keys": keys}


# Settings of earlier versions, refused with the reason (ADR 0129).
_RETIRED = {
    "flow_client_jwks": "renamed to engine_client_jwks: the key belongs to flow-engine,"
    " flow is bearer-only",
    "flow_client": "the clients of Flow have fixed names (naming register)",
    "exchange_clients": "other modules reach Flow through the platform's pairings;"
    " the setup changes no foreign client",
}
_KNOWN = {"realm", "engine_client_jwks", "console_client_jwks", "cli", "resources",
          "default_scope_clients", "identities", "directory", "decision_clients",
          "person_roles"}  # fmt: skip
# A user name of the realm: the character set and length the bundled
# identity provider keeps (lower case).
USER_NAME = re.compile(r"[a-z][a-z0-9._-]{0,62}")


def _flow_clients(config: Path, raw: dict[str, Any], key: str) -> tuple[str, ...]:
    value = raw.get(key, [])
    if not isinstance(value, list) or not all(isinstance(c, str) for c in value):
        raise ConfigError(f"{config}: {key} must be a list of client ids")
    foreign = [c for c in value if not names.is_flow_client(c) or c == names.API]
    if foreign:
        raise ConfigError(f"{config}: {key}: {foreign} is not a Flow client (FLO-34)")
    return tuple(value)


def _resources(config: Path, raw: dict[str, Any]) -> tuple[str, ...]:
    """OIDC resources: never a client of Flow, never Flow's own audience. A
    resource is bearer-only; a service identity or the directory client signs
    in with a key, so one client id cannot be both (the setup would never
    settle)."""
    resources = tuple(str(r) for r in raw.get("resources", []))
    for resource in resources:
        try:
            names.check_audience(resource)
        except ValueError as exc:
            raise ConfigError(f"{config}: resources: {exc}") from exc
    if names.API in resources:
        raise ConfigError(f"{config}: resources: {names.API} is Flow's own audience")
    for resource in resources:
        if names.is_flow_client(resource):
            raise ConfigError(
                f"{config}: resources: {resource} is a client name of Flow, never a resource"
            )
    return resources


_IDENTITY_KEYS = {"client_id", "description", "jwks"}
_DIRECTORY_KEYS = {"client_id", "jwks"}


def _own_client_id(config: Path, table: str, value: Any) -> str:
    """The client id of a service identity or of the directory client: a name
    of Flow, never one of the four clients (FLO-34-A3)."""
    if not isinstance(value, str) or not value:
        raise ConfigError(f"{config}: {table}: client_id must be a client id")
    if value in names.CLIENTS:
        raise ConfigError(f"{config}: {table}: {value} is a name of the Flow clients")
    if not names.is_flow_client(value):
        raise ConfigError(f"{config}: {table}: {value} is not a Flow client (FLO-34)")
    return value


def _table(config: Path, table: str, item: Any, allowed: set[str]) -> dict[str, Any]:
    if not isinstance(item, dict):
        raise ConfigError(f"{config}: {table} must be a table")
    unknown = sorted(set(item) - allowed)
    if unknown:
        raise ConfigError(f"{config}: {table}: unknown keys {unknown}")
    return item


_ORIGIN_MAX = 255


def _console_origin(value: str) -> str:
    """An https origin: scheme, host and port, nothing else."""
    try:
        parts = urlsplit(value)
        port = parts.port
    except ValueError as exc:
        raise ConfigError(f"console url {value!r}: not an https origin") from exc
    host = parts.hostname or ""
    if (
        len(value) > _ORIGIN_MAX
        or parts.scheme != "https"
        or not host
        or "*" in value
        or parts.username is not None
        or parts.path not in ("", "/")
        or parts.query
        or parts.fragment
        or "#" in value
        or not all(c.isalnum() or c in ".-[]:" for c in host)
    ):
        raise ConfigError(f"console url {value!r}: not an https origin")
    if port == 0:
        raise ConfigError(f"console url {value!r}: not an https origin")
    return f"https://{parts.netloc}"


def _person_roles(config: Path, raw: dict[str, Any], first_admin: str | None) -> bool:
    """``person_roles`` of the configuration; a first administrator needs it."""
    person_roles = raw.get("person_roles", False)
    if not isinstance(person_roles, bool):
        raise ConfigError(f"{config}: person_roles must be true or false")
    if first_admin is not None and not person_roles:
        raise ConfigError(f"{config}: a first administrator needs person_roles = true")
    if first_admin is not None and not USER_NAME.fullmatch(first_admin):
        raise ConfigError(f"first administrator {first_admin!r}: not a user name of the realm")
    return person_roles


def load(
    config: Path,
    keys_dir: Path,
    *,
    console_url: str | None = None,
    first_admin: str | None = None,
) -> Desired:
    try:
        raw = tomllib.loads(config.read_text("utf-8"))
    except (OSError, tomllib.TOMLDecodeError) as exc:
        raise ConfigError(f"{config}: {exc}") from exc
    for key, reason in _RETIRED.items():
        if key in raw:
            raise ConfigError(f"{config}: {key}: {reason}")
    unknown = sorted(set(raw) - _KNOWN)
    if unknown:
        raise ConfigError(f"{config}: unknown keys {unknown}")
    if not isinstance(raw.get("realm"), str) or "engine_client_jwks" not in raw:
        raise ConfigError(f"{config}: realm and engine_client_jwks are required")
    if not isinstance(raw.get("cli", False), bool):
        raise ConfigError(f"{config}: cli must be true or false")
    person_roles = _person_roles(config, raw, first_admin)
    identities = []
    listed = raw.get("identities", [])
    if not isinstance(listed, list):
        raise ConfigError(f"{config}: identities must be a list of tables")
    for entry in listed:
        item = _table(config, "identities", entry, _IDENTITY_KEYS)
        if not {"client_id", "jwks"} <= set(item):
            raise ConfigError(f"{config}: each identity needs client_id and jwks")
        identities.append(
            Identity(
                _own_client_id(config, "identities", item["client_id"]),
                str(item.get("description", "Flow service identity")),
                _public_jwks(keys_dir / str(item["jwks"])),
            )
        )
    directory = None
    if "directory" in raw:
        item = _table(config, "directory", raw["directory"], _DIRECTORY_KEYS)
        if "jwks" not in item:
            raise ConfigError(f"{config}: directory needs jwks")
        directory = Identity(
            _own_client_id(config, "directory", item.get("client_id", "flow-directory")),
            "Directory reconciliation of Flow (reads users and groups)",
            _public_jwks(keys_dir / str(item["jwks"])),
        )
    console = raw.get("console_client_jwks")
    if console_url is not None and console is None:
        raise ConfigError(f"{config}: a console url needs console_client_jwks")
    desired = Desired(
        realm=raw["realm"],
        engine_jwks=_public_jwks(keys_dir / str(raw["engine_client_jwks"])),
        resources=_resources(config, raw),
        default_scope_clients=_flow_clients(config, raw, "default_scope_clients"),
        identities=tuple(identities),
        directory=directory,
        decision_clients=_flow_clients(config, raw, "decision_clients"),
        console_jwks=_public_jwks(keys_dir / str(console)) if console is not None else None,
        cli=bool(raw.get("cli", False)),
        console_url=_console_origin(console_url) if console_url is not None else None,
        person_roles=person_roles,
        first_admin=first_admin,
    )
    _check_distinct(desired)
    return desired


def _thumbs(jwks: dict[str, Any]) -> set[str]:
    return {jwk_thumbprint(k) for k in jwks["keys"]}


def _check_distinct(desired: Desired) -> None:
    """One credential per client (ADR 0057): no key appears twice."""
    seen: dict[str, str] = {}
    others = [*desired.identities, *([desired.directory] if desired.directory else [])]
    owners = [(names.ENGINE, desired.engine_jwks)]
    if desired.console_jwks is not None:
        owners.append((names.CONSOLE, desired.console_jwks))
    owners += [(i.client_id, i.jwks) for i in others]
    if any(i.client_id in names.CLIENTS for i in others):
        raise ConfigError("a service identity cannot use a name of the Flow clients")
    client_names = [name for name, _ in owners]
    if len(set(client_names)) != len(client_names):
        raise ConfigError("a client appears twice")
    for name, keys in owners:
        for thumb in _thumbs(keys):
            if thumb in seen:
                raise ConfigError(f"clients {seen[thumb]} and {name} share a key (ADR 0057)")
            seen[thumb] = name


# --- desired representations ----------------------------------------------


def _jwt_attributes(jwks: dict[str, Any]) -> dict[str, str]:
    return {
        "use.jwks.url": "false",
        "use.jwks.string": "true",
        "jwks.string": json.dumps(jwks, sort_keys=True),
        "token.endpoint.auth.signing.alg": "ES256",
    }


_NO_FLOWS = {
    "implicitFlowEnabled": False,
    "directAccessGrantsEnabled": False,
    "serviceAccountsEnabled": False,
    "fullScopeAllowed": False,
}


def _api_rep() -> dict[str, Any]:
    """``flow``: only the audience of the API; no flow, no exchange, no key.
    An attribute set to ``None`` is removed: the key of an earlier setup."""
    return {
        "clientId": names.API,
        "enabled": True,
        "bearerOnly": True,
        "publicClient": False,
        "standardFlowEnabled": False,
        **_NO_FLOWS,
        "attributes": {
            "standard.token.exchange.enabled": "false",
            "use.jwks.string": "false",
            "jwks.string": None,
            "use.jwks.url": "false",
            "jwks.url": None,
        },
    }


def _without_removed(attributes: dict[str, Any]) -> dict[str, Any]:
    """Attributes of a new client: one to be removed is not sent."""
    return {k: v for k, v in attributes.items() if v is not None}


def _removed_as_empty(attributes: dict[str, Any]) -> dict[str, Any]:
    """Attributes of an update: Keycloak merges them, keeps one left out and
    removes one sent as an empty string, so a removal is sent as ``""``."""
    return {k: "" if v is None else v for k, v in attributes.items()}


def _engine_rep(desired: Desired) -> dict[str, Any]:
    """``flow-engine``: the only client of Flow that exchanges for the steps.
    With the address of the installation it also takes the grant of a
    delegation and the silent sign-in of a test run: code flow with PKCE at
    exactly ``<origin>/auth/delegation/callback`` (ADR 0139, ADR 0172) and
    ``<origin>/auth/test-run/callback`` (ADR 0179); without it, it signs
    nobody in."""
    rep: dict[str, Any] = {
        "clientId": names.ENGINE,
        "enabled": True,
        "bearerOnly": False,
        "publicClient": False,
        "clientAuthenticatorType": "client-jwt",
        "standardFlowEnabled": False,
        **_NO_FLOWS,
        "attributes": {
            **_jwt_attributes(desired.engine_jwks),
            "standard.token.exchange.enabled": "true",
        },
    }
    if desired.console_url is not None:
        rep["standardFlowEnabled"] = True
        rep["redirectUris"] = [
            desired.console_url + GRANT_CALLBACK,
            desired.console_url + TRIAL_CALLBACK,
        ]
        rep["attributes"] |= {"pkce.code.challenge.method": "S256"}
    return rep


def _console_rep(jwks: dict[str, Any], url: str | None = None) -> dict[str, Any]:
    """``flow-console``: code flow with PKCE, own tokens only (RE-97); with
    ``url`` exactly the addresses of the console at that origin (ADR 0147)."""
    rep: dict[str, Any] = {
        "clientId": names.CONSOLE,
        "enabled": True,
        "bearerOnly": False,
        "publicClient": False,
        "clientAuthenticatorType": "client-jwt",
        "standardFlowEnabled": True,
        **_NO_FLOWS,
        "attributes": {
            **_jwt_attributes(jwks),
            "standard.token.exchange.enabled": "true",
            "pkce.code.challenge.method": "S256",
        },
    }
    if url is not None:
        rep["redirectUris"] = [url + "/auth/callback"]
        rep["webOrigins"] = [url]
        rep["frontchannelLogout"] = False
        rep["attributes"] |= {
            "post.logout.redirect.uris": url + "/",
            "backchannel.logout.url": url + "/auth/backchannel-logout",
            "backchannel.logout.session.required": "true",
        }
    return rep


def _cli_rep() -> dict[str, Any]:
    """``flow-cli``: public, device flow (RFC 8628), no exchange (FLO-16)."""
    return {
        "clientId": names.CLI,
        "enabled": True,
        "bearerOnly": False,
        "publicClient": True,
        "standardFlowEnabled": False,
        **_NO_FLOWS,
        "attributes": {
            "oauth2.device.authorization.grant.enabled": "true",
            "standard.token.exchange.enabled": "false",
        },
    }


def _resource_rep(resource: str) -> dict[str, Any]:
    return {
        "clientId": resource,
        "enabled": True,
        "bearerOnly": True,
        "publicClient": False,
        "standardFlowEnabled": False,
        "directAccessGrantsEnabled": False,
        "serviceAccountsEnabled": False,
        "fullScopeAllowed": False,
        "attributes": {OWNER: names.API},
    }


def _identity_rep(identity: Identity) -> dict[str, Any]:
    return {
        "clientId": identity.client_id,
        "name": identity.description,
        "enabled": True,
        "publicClient": False,
        "clientAuthenticatorType": "client-jwt",
        "standardFlowEnabled": False,
        "implicitFlowEnabled": False,
        "directAccessGrantsEnabled": False,
        "serviceAccountsEnabled": True,
        "fullScopeAllowed": False,
        "attributes": _jwt_attributes(identity.jwks),
    }


def _scope_name(audience: str) -> str:
    """The scope of an audience: ``aud-flow`` for Flow's own; a resource keeps
    the scope of its name until steps ask through the kit (PLT-12)."""
    return names.API_SCOPE if audience == names.API else names.check_audience(audience)


def _audience_scope(audience: str) -> dict[str, Any]:
    return {
        "name": _scope_name(audience),
        "protocol": "openid-connect",
        "attributes": {
            "include.in.token.scope": "true",
            "display.on.consent.screen": "false",
            OWNER: names.API,
        },
        "protocolMappers": [_audience_mapper(audience)],
    }


def _audience_mapper(audience: str) -> dict[str, Any]:
    return {
        "name": f"audience {audience}",
        "protocol": "openid-connect",
        "protocolMapper": AUDIENCE_MAPPER,
        "config": {
            "included.custom.audience": audience,
            "access.token.claim": "true",
            "id.token.claim": "false",
        },
    }


# --- plan -------------------------------------------------------------------


@dataclass
class Change:
    what: str
    apply: Callable[[], None] = field(repr=False)


def _show(key: str, value: Any) -> str:
    if key == "jwks.string" and isinstance(value, str):
        try:
            keys = json.loads(value).get("keys", [])
            return "keys " + ",".join(
                sorted(f"{k.get('kid')}@{jwk_thumbprint(k)[:8]}" for k in keys)
            )
        except (ValueError, AttributeError, KeyError):
            return "(unreadable)"
    return json.dumps(value)


def _attr_equal(key: str, have: Any, want: Any) -> bool:
    if want is None:  # to be removed; Keycloak drops an empty value
        return have is None or have == ""
    if key == "jwks.string" and isinstance(have, str):
        try:
            return bool(json.loads(have) == json.loads(want))
        except ValueError:
            return False
    return bool(have == want)


# The IdP keeps these as sets; the order of its answer says nothing.
_SETS = ("redirectUris", "webOrigins", "postLogoutRedirectUris")


def _client_diff(current: dict[str, Any], want: dict[str, Any]) -> list[str]:
    diffs = []
    for key, value in want.items():
        if key == "attributes":
            have_attrs = current.get("attributes", {})
            for name, attr in value.items():
                if not _attr_equal(name, have_attrs.get(name), attr):
                    old = _show(name, have_attrs.get(name))
                    diffs.append(f"{name}: {old} -> {_show(name, attr)}")
        elif key in _SETS and sorted(current.get(key) or []) == sorted(value):
            continue
        elif current.get(key) != value:
            diffs.append(f"{key}: {_show(key, current.get(key))} -> {_show(key, value)}")
    return diffs


# ADR 0069: the claim person_id carries the Keycloak user id, which nobody can
# change; separation of duties relies on it.
PERSON_SCOPE = "person-id"
PERSON_MAPPER: dict[str, Any] = {
    "name": "person_id",
    "protocol": "openid-connect",
    "protocolMapper": "oidc-usermodel-property-mapper",
    "config": {
        "user.attribute": "id",
        "claim.name": "person_id",
        "jsonType.label": "String",
        "access.token.claim": "true",
        "id.token.claim": "true",
        "userinfo.token.claim": "true",
    },
}


def _person_scope() -> dict[str, Any]:
    return {
        "name": PERSON_SCOPE,
        "protocol": "openid-connect",
        "attributes": {"include.in.token.scope": "false", "display.on.consent.screen": "false"},
        "protocolMappers": [PERSON_MAPPER],
    }


# The groups of a person with the full path (``/flow-check``, never
# ``flow-check``): an approval names a group by its path, and a person sees a
# group task only when the signed token names that group (FLO-20, FLO-30).
# Access token only; the claim of the platform's realm (ADR 0109).
GROUPS_SCOPE = "flow-groups"
GROUPS_MAPPER: dict[str, Any] = {
    "name": "kc_groups",
    "protocol": "openid-connect",
    "protocolMapper": "oidc-group-membership-mapper",
    "config": {
        "claim.name": "kc_groups",
        "full.path": "true",
        "access.token.claim": "true",
        "id.token.claim": "false",
        "userinfo.token.claim": "false",
        "introspection.token.claim": "true",
    },
}


def _groups_scope() -> dict[str, Any]:
    return {
        "name": GROUPS_SCOPE,
        "protocol": "openid-connect",
        "attributes": {"include.in.token.scope": "false", "display.on.consent.screen": "false"},
        "protocolMappers": [GROUPS_MAPPER],
    }


DECIDE_SCOPE = "flow:approval.decide"


def _decide_scope() -> dict[str, Any]:
    """The scope a token needs to decide an approval task (SE-48 b). It only
    names the permission; it adds no audience and no claim."""
    return {
        "name": DECIDE_SCOPE,
        "protocol": "openid-connect",
        "description": "Decide approval tasks in Flow (never for chat or assistant clients)",
        "attributes": {"include.in.token.scope": "true", "display.on.consent.screen": "true"},
    }


class Planner:
    def __init__(self, api: Api, desired: Desired) -> None:
        self.api = api
        self.desired = desired
        self.base = f"/admin/realms/{desired.realm}"
        # Findings on objects the setup does not own; reported, never changed.
        self.notes: list[str] = []
        # Clients another module owns (``papaia.owner``), by client id.
        self.taken: dict[str, str] = {}

    def _note(self, text: str) -> None:
        if text not in self.notes:
            self.notes.append(text)

    def _owns(self, client_id: str) -> bool:
        """A client is Flow's by its name (naming register) unless another
        module owns it."""
        return names.is_flow_client(client_id) and client_id not in self.taken

    def _taken(self, client_id: str) -> bool:
        owner = self.taken.get(client_id)
        if owner is None:
            return False
        self._note(f"client {client_id} belongs to {owner} ({OWNER}); not changed (FLO-34-A3)")
        return True

    def managed(self) -> list[str]:
        """Flow clients the platform's realm sync manages (FL-21)."""
        return sorted(
            c["clientId"]
            for c in self.api.get(f"{self.base}/clients")
            if names.is_flow_client(str(c.get("clientId", "")))
            and (c.get("attributes") or {}).get(MANAGED) == "true"
        )

    def _client(self, client_id: str) -> dict[str, Any] | None:
        clients = self.api.get(f"{self.base}/clients")
        return next((c for c in clients if c.get("clientId") == client_id), None)

    def _scope(self, name: str) -> dict[str, Any] | None:
        scopes = self.api.get(f"{self.base}/client-scopes")
        return next((s for s in scopes if s.get("name") == name), None)

    def _ensure_client(self, want: dict[str, Any]) -> list[Change]:
        name = want["clientId"]
        if self._taken(name):
            return []
        current = self._client(name)
        if current is None:
            url = f"{self.base}/clients"
            body = {**want, "attributes": _without_removed(want.get("attributes", {}))}
            return [Change(f"create client {name}", lambda: self.api.post(url, body))]
        diffs = _client_diff(current, want)
        if not diffs:
            return []

        def update() -> None:
            now = self._client(name)
            assert now is not None  # noqa: S101 - planned against it
            attributes = {**now.get("attributes", {}), **want.get("attributes", {})}
            merged = {**now, **want, "attributes": _removed_as_empty(attributes)}
            self.api.put(f"{self.base}/clients/{now['id']}", merged)

        return [Change(f"update client {name}: " + "; ".join(diffs), update)]

    def _ensure_resource(self, resource: str) -> list[Change]:
        """A resource client Flow created carries ``papaia.owner=flow`` and is
        kept in shape; one of another owner is reported, never changed."""
        want = _resource_rep(resource)
        current = self._client(resource)
        if current is None or (current.get("attributes") or {}).get(OWNER) == names.API:
            return self._ensure_client(want)
        shape = {k: v for k, v in want.items() if k != "attributes"}
        diffs = _client_diff(current, shape)
        if diffs:
            self._note(
                f"client {resource} is not Flow's ({OWNER} is not {names.API}); not changed,"
                " differs from a bearer-only resource: " + "; ".join(diffs)
            )
        return []

    def _holders(self, scope: str) -> list[tuple[str, str]]:
        """(client id, kind) of every client that has ``scope`` assigned."""
        found = []
        for client in self.api.get(f"{self.base}/clients"):
            for kind in ("default", "optional"):
                assigned = self.api.get(f"{self.base}/clients/{client['id']}/{kind}-client-scopes")
                if any(s.get("name") == scope for s in assigned):
                    found.append((str(client["clientId"]), kind))
        return found

    def _ensure_scope(self, audience: str) -> list[Change] | None:
        """The audience scope; ``None`` for a resource scope another module
        owns: an audience mapper there would reach every client holding it
        (FLO-34-A1/A3), so it is reported, not changed. ``aud-flow`` is
        Flow's by the naming register."""
        name = _scope_name(audience)
        scope = self._scope(name)
        if scope is None:
            return [
                Change(
                    f"create client scope {name} with audience {audience}",
                    lambda: self.api.post(f"{self.base}/client-scopes", _audience_scope(audience)),
                )
            ]
        mappers = scope.get("protocolMappers", [])
        if any(
            m.get("protocolMapper") == AUDIENCE_MAPPER
            and m.get("config", {}).get("included.custom.audience") == audience
            for m in mappers
        ):
            return []
        if audience != names.API and _owner(scope) != names.API:
            self._note(
                f"client scope {name} is not Flow's ({OWNER} is not {names.API}); not changed,"
                f" it adds no audience {audience}; the resource gets no scope of Flow"
            )
            return None
        url = f"{self.base}/client-scopes/{scope['id']}/protocol-mappers/models"
        return [
            Change(
                f"add audience mapper {audience} to client scope {name}",
                lambda: self.api.post(url, _audience_mapper(audience)),
            )
        ]

    def _ensure_assigned(self, client_id: str, kind: str, scope: str) -> list[Change]:
        if self._taken(client_id):
            return []
        client = self._client(client_id)
        if client is not None:
            assigned = self.api.get(f"{self.base}/clients/{client['id']}/{kind}-client-scopes")
            if any(s.get("name") == scope for s in assigned):
                return []

        def assign() -> None:
            now = self._client(client_id)
            found = self._scope(scope)
            if now is None or found is None:
                raise ConfigError(f"client {client_id} or scope {scope} is missing")
            url = f"{self.base}/clients/{now['id']}/{kind}-client-scopes/{found['id']}"
            self.api.put(url, None)

        return [Change(f"add {kind} scope {scope} to client {client_id}", assign)]

    def _ensure_decision_scope(self) -> list[Change]:
        """SE-48 (b): the scope exists and only the decision clients may ask for
        it. A client of Flow not named loses it; a foreign client holding it
        is noted, not changed (FLO-34-A3)."""
        changes: list[Change] = []
        scope = self._scope(DECIDE_SCOPE)
        if scope is None:
            url = f"{self.base}/client-scopes"
            changes.append(
                Change(
                    f"create client scope {DECIDE_SCOPE}",
                    lambda: self.api.post(url, _decide_scope()),
                )
            )
        for client in self.desired.decision_clients:
            changes += self._ensure_assigned(client, "optional", DECIDE_SCOPE)
        if scope is None:
            return changes
        allowed = set(self.desired.decision_clients)
        for client_id, kind in self._holders(DECIDE_SCOPE):
            if client_id in allowed and kind == "optional":
                continue
            if self._owns(client_id):
                changes.append(self._unassign(client_id, kind, DECIDE_SCOPE))
            else:
                self._note(
                    f"client {client_id} holds {DECIDE_SCOPE} ({kind});"
                    " not changed, remove it by hand (SE-48 b)"
                )
        return changes

    def _unassign(self, client_id: str, kind: str, scope: str) -> Change:
        def drop() -> None:
            now = self._client(client_id)
            found = self._scope(scope)
            if now is None or found is None:
                raise ConfigError(f"client {client_id} or scope {scope} is missing")
            self.api.delete(f"{self.base}/clients/{now['id']}/{kind}-client-scopes/{found['id']}")

        return Change(f"remove {kind} scope {scope} from client {client_id} (SE-48 b)", drop)

    def _retire(self) -> list[Change]:
        """Remove what earlier versions of Flow's setup created and the platform
        rules out: the downscoping profile and policy (MN-03, PLT-16) and the
        audience scope ``flow`` without prefix (FLO-35-A2)."""
        changes: list[Change] = []
        policies = f"{self.base}/client-policies"
        for noun, key in (("policy", "policies"), ("profile", "profiles")):
            path = f"{policies}/{key}"
            if not any(p.get("name") == RETIRED_POLICY for p in self.api.get(path).get(key, [])):
                continue

            def drop(path: str = path, key: str = key) -> None:
                kept = [
                    p for p in self.api.get(path).get(key, []) if p.get("name") != RETIRED_POLICY
                ]
                self.api.put(path, {key: kept})

            changes.append(Change(f"remove client {noun} {RETIRED_POLICY}", drop))
        old = self._scope(names.API)
        if old is not None and _only_flow_audience(old):
            # Deleting a scope removes it from every client: while a foreign
            # client holds it (``exchange_clients`` of earlier versions), it
            # stays and the clients are named (FLO-34-A3).
            foreign = [
                f"{client_id} ({kind})"
                for client_id, kind in self._holders(names.API)
                if not self._owns(client_id)
            ]
            if foreign:
                self._note(
                    f"the retired client scope {names.API} is held by {', '.join(foreign)};"
                    f" not removed, move these clients to {names.API_SCOPE} and run again"
                    " (FLO-34-A3, FLO-35-A2)"
                )
                return changes
            url = f"{self.base}/client-scopes/{old['id']}"
            changes.append(
                Change(
                    f"remove the retired client scope {names.API} (now {names.API_SCOPE})",
                    lambda: self.api.delete(url),
                )
            )
        return changes

    def _ensure_marker_role(self) -> list[Change]:
        roles = self.api.get(f"{self.base}/roles")
        if any(r.get("name") == MARKER_ROLE for r in roles):
            return []
        body = {"name": MARKER_ROLE, "description": "Marks a Flow service identity (ADR 0056)"}
        return [Change(f"create realm role {MARKER_ROLE}",
                       lambda: self.api.post(f"{self.base}/roles", body))]  # fmt: skip

    def _ensure_person_roles(self) -> list[Change]:
        """The four catalog roles of the naming register (FLO-35); a role
        that is there stays as it is."""
        present = {r.get("name") for r in self.api.get(f"{self.base}/roles")}
        url = f"{self.base}/roles"

        def create(role: str) -> Callable[[], None]:
            body = {"name": role, "description": f"Person role of Flow ({role})"}
            return lambda: self.api.post(url, body)

        return [
            Change(f"create realm role {role}", create(role))
            for role in names.CATALOG_ROLES
            if role not in present
        ]

    def _ensure_role_scope(self, client_id: str) -> list[Change]:
        """The catalog roles in the scope of ``client_id``: the clients of
        Flow have no full scope, so a token names a role only through it."""
        if self._taken(client_id):
            return []
        client = self._client(client_id)
        if client is not None:
            path = f"{self.base}/clients/{client['id']}/scope-mappings/realm"
            scoped = {r.get("name") for r in self.api.get(path)}
            if all(role in scoped for role in names.CATALOG_ROLES):
                return []

        def scope() -> None:
            now = self._client(client_id)
            assert now is not None  # noqa: S101 - created before
            path = f"{self.base}/clients/{now['id']}/scope-mappings/realm"
            scoped = {r.get("name") for r in self.api.get(path)}
            missing = [r for r in names.CATALOG_ROLES if r not in scoped]
            roles = [self.api.get(f"{self.base}/roles/{r}") for r in missing]
            self.api.post(path, roles)

        roles = ", ".join(names.CATALOG_ROLES)
        return [Change(f"put the realm roles {roles} into the scope of client {client_id}", scope)]

    def _ensure_person_part(self, sign_in: list[str]) -> list[Change]:
        """Roles, their scope at Flow's clients and the first administrator's role."""
        changes = self._ensure_person_roles()
        for client in [names.ENGINE, *(c for c in sign_in if c in ROLE_CLIENTS)]:
            changes += self._ensure_role_scope(client)
        if self.desired.first_admin is not None:
            changes += self._ensure_first_admin(self.desired.first_admin)
        return changes

    def _ensure_first_admin(self, name: str) -> list[Change]:
        """``flow-admin`` for the first administrator named at the
        installation; a missing person is reported, never created here."""
        found = _user(self.api, self.base, name)
        if found is None:
            self._note(f"the first administrator {name} is missing; no role given")
            return []
        path = f"{self.base}/users/{found}/role-mappings/realm"
        held = [r for r in self.api.get(path) or [] if r.get("name") in names.CATALOG_ROLES]
        others = [r for r in held if r.get("name") != names.ADMIN_ROLE]
        changes: list[Change] = []
        if others:
            # Exactly one role of Flow: a role given by hand is replaced.
            dropped = ", ".join(sorted(str(r.get("name")) for r in others))
            changes.append(Change(
                f"take realm role {dropped} from the first administrator {name}",
                lambda: self.api.delete(path, others),
            ))  # fmt: skip
        if not any(r.get("name") == names.ADMIN_ROLE for r in held):

            def grant() -> None:
                role = self.api.get(f"{self.base}/roles/{names.ADMIN_ROLE}")
                self.api.post(path, [role])

            changes.append(Change(
                f"grant realm role {names.ADMIN_ROLE} to the first administrator {name}", grant
            ))  # fmt: skip
        return changes

    def _ensure_marker(self, client_id: str) -> list[Change]:
        if self._taken(client_id):
            return []
        client = self._client(client_id)
        if client is not None and client.get("serviceAccountsEnabled"):
            user = self.api.get(f"{self.base}/clients/{client['id']}/service-account-user")
            mapped = self.api.get(f"{self.base}/users/{user['id']}/role-mappings/realm")
            if any(r.get("name") == MARKER_ROLE for r in mapped):
                return []

        def mark() -> None:
            now = self._client(client_id)
            assert now is not None  # noqa: S101 - created before
            user = self.api.get(f"{self.base}/clients/{now['id']}/service-account-user")
            role = self.api.get(f"{self.base}/roles/{MARKER_ROLE}")
            self.api.post(f"{self.base}/users/{user['id']}/role-mappings/realm", [role])

        return [Change(f"grant role {MARKER_ROLE} to the service account of {client_id}", mark)]

    def _ensure_reader(self, client_id: str) -> list[Change]:
        """realm-management ``view-users`` for the service account of the
        directory client and in its scope (the client has no full scope),
        nothing else (ADR 0061)."""
        changes: list[Change] = []
        if self._taken(client_id):
            return changes
        client = self._client(client_id)
        mgmt = self._client("realm-management")
        ready = client is not None and mgmt is not None and client.get("serviceAccountsEnabled")
        for kind in ("role-mappings", "scope-mappings"):
            if ready:
                assert client is not None and mgmt is not None  # noqa: S101 - checked above
                mapped = self.api.get(self._reader_path(kind, client, mgmt["id"]))
                if any(r.get("name") == "view-users" for r in mapped):
                    continue

            def grant(kind: str = kind) -> None:
                now = self._client(client_id)
                realm_mgmt = self._client("realm-management")
                assert now is not None and realm_mgmt is not None  # noqa: S101 - created before
                role = self.api.get(f"{self.base}/clients/{realm_mgmt['id']}/roles/view-users")
                self.api.post(self._reader_path(kind, now, realm_mgmt["id"]), [role])

            noun = "service account" if kind == "role-mappings" else "scope"
            changes.append(
                Change(f"grant realm-management/view-users to the {noun} of {client_id}", grant)
            )
        return changes

    def _ensure_admin_audience(self, client_id: str) -> list[Change]:
        """The directory client reads users over the administration API; a
        provider that defines :data:`ADMIN_API_SCOPE` wants its audience in
        the token. The scope is the provider's own and is only assigned, as
        a default scope of this one client: the rights stay
        ``view-users`` (ADR 0061). A realm without it is left as it is."""
        if self._scope(ADMIN_API_SCOPE) is None:
            return []
        return self._ensure_assigned(client_id, "default", ADMIN_API_SCOPE)

    def _reader_path(self, kind: str, client: dict[str, Any], mgmt: str) -> str:
        if kind == "scope-mappings":
            return f"{self.base}/clients/{client['id']}/scope-mappings/clients/{mgmt}"
        user = self.api.get(f"{self.base}/clients/{client['id']}/service-account-user")
        return f"{self.base}/users/{user['id']}/role-mappings/clients/{mgmt}"

    def _ensure_named(self, path: str, key: str, noun: str, want: dict[str, Any]) -> list[Change]:
        listed = self.api.get(path).get(key, [])
        current = next((p for p in listed if p.get("name") == want["name"]), None)
        if current == want:
            return []

        def put() -> None:
            others = [p for p in self.api.get(path).get(key, []) if p.get("name") != want["name"]]
            self.api.put(path, {key: [*others, want]})

        verb = "create" if current is None else "update"
        return [Change(f"{verb} client {noun} {want['name']}", put)]

    def _ensure_person_scope(self) -> list[Change]:
        """Client scope ``person-id`` with the user id as ``person_id`` (ADR 0069)."""
        scope = self._scope(PERSON_SCOPE)
        if scope is None:
            return [
                Change(
                    f"create client scope {PERSON_SCOPE} with the Keycloak user id as person_id",
                    lambda: self.api.post(f"{self.base}/client-scopes", _person_scope()),
                )
            ]
        want = PERSON_MAPPER["config"]
        if any(
            m.get("protocolMapper") == PERSON_MAPPER["protocolMapper"]
            and (m.get("config") or {}).get("user.attribute") == want["user.attribute"]
            and (m.get("config") or {}).get("claim.name") == want["claim.name"]
            for m in scope.get("protocolMappers", [])
        ):
            return []
        url = f"{self.base}/client-scopes/{scope['id']}/protocol-mappers/models"
        return [
            Change(
                f"add the user id mapper person_id to client scope {PERSON_SCOPE}",
                lambda: self.api.post(url, PERSON_MAPPER),
            )
        ]

    def _ensure_groups_scope(self) -> list[Change]:
        """Client scope ``flow-groups`` with the full group paths as ``kc_groups``;
        a mapper of it that lost the full path is replaced."""
        scope = self._scope(GROUPS_SCOPE)
        if scope is None:
            return [
                Change(
                    f"create client scope {GROUPS_SCOPE} with the full group paths as kc_groups",
                    lambda: self.api.post(f"{self.base}/client-scopes", _groups_scope()),
                )
            ]
        url = f"{self.base}/client-scopes/{scope['id']}/protocol-mappers/models"
        claim = GROUPS_MAPPER["config"]["claim.name"]
        mappers = [
            m
            for m in scope.get("protocolMappers", [])
            if (m.get("config") or {}).get("claim.name") == claim
        ]
        if any(
            m.get("protocolMapper") == GROUPS_MAPPER["protocolMapper"]
            and m.get("config") == GROUPS_MAPPER["config"]
            for m in mappers
        ):
            return []

        def replace() -> None:
            for mapper in mappers:
                if mapper.get("id"):
                    self.api.delete(f"{url}/{mapper['id']}")
            self.api.post(url, GROUPS_MAPPER)

        return [
            Change(
                f"set the group mapper {claim} of client scope {GROUPS_SCOPE} to the full path",
                replace,
            )
        ]

    def plan(self) -> list[Change]:
        d = self.desired
        self.notes = []
        self.taken = {
            str(c["clientId"]): owner
            for c in self.api.get(f"{self.base}/clients")
            if names.is_flow_client(str(c.get("clientId", "")))
            and (owner := _owner(c)) is not None
            and owner != names.API
        }
        changes = self._ensure_person_scope()
        changes += self._ensure_groups_scope()
        changes += self._ensure_client(_api_rep())
        changes += self._ensure_client(_engine_rep(d))
        changes += self._ensure_assigned(names.ENGINE, "optional", OFFLINE_SCOPE)
        sign_in = list(d.default_scope_clients)
        if d.console_jwks is not None:
            changes += self._ensure_client(_console_rep(d.console_jwks, d.console_url))
            sign_in.append(names.CONSOLE)
        if d.cli:
            changes += self._ensure_client(_cli_rep())
            sign_in.append(names.CLI)
        for client in sign_in:
            changes += self._ensure_assigned(client, "default", PERSON_SCOPE)
            changes += self._ensure_assigned(client, "default", GROUPS_SCOPE)
        asking = [c for c in sign_in if c in (names.CONSOLE, names.CLI)]
        if asking:
            # FL-12: the console and the CLI ask for the audience of Flow; it is
            # an optional scope, never a default scope (RE-97).
            changes += self._ensure_scope(names.API) or []
        for client in asking:
            changes += self._ensure_assigned(client, "optional", names.API_SCOPE)
        usable = []
        for resource in d.resources:
            scope = _scope_name(resource)
            changes += self._ensure_resource(resource)
            scope_changes = self._ensure_scope(resource)
            if scope_changes is None:
                continue
            usable.append(scope)
            changes += scope_changes
            changes += self._ensure_assigned(names.ENGINE, "optional", scope)
            for client in d.default_scope_clients:
                changes += self._ensure_assigned(client, "default", scope)
        changes += self._ensure_decision_scope()
        changes += self._ensure_marker_role()
        if d.person_roles:
            changes += self._ensure_person_part(sign_in)
        for identity in d.identities:
            changes += self._ensure_client(_identity_rep(identity))
            for scope in usable:
                changes += self._ensure_assigned(identity.client_id, "optional", scope)
            changes += self._ensure_marker(identity.client_id)
        if d.directory is not None:
            changes += self._ensure_client(_identity_rep(d.directory))
            changes += self._ensure_reader(d.directory.client_id)
            changes += self._ensure_admin_audience(d.directory.client_id)
        changes += self._retire()
        return changes


def _user(api: Api, base: str, name: str) -> str | None:
    """The id of the user ``name`` of the realm (exact match), or ``None``."""
    query = urlencode({"username": name, "exact": "true"})
    found = [u for u in api.get(f"{base}/users?{query}") or [] if u.get("username") == name]
    return str(found[0]["id"]) if found else None


def _owner(item: dict[str, Any]) -> str | None:
    """``papaia.owner`` of a client or scope (Keycloak may list a value)."""
    value = (item.get("attributes") or {}).get(OWNER)
    if isinstance(value, list):
        value = value[0] if value else None
    return None if value in (None, "") else str(value)


def _only_flow_audience(scope: dict[str, Any]) -> bool:
    """The scope ``flow`` an earlier setup created: one audience mapper to ``flow``."""
    mappers = scope.get("protocolMappers") or []
    return bool(mappers) and all(
        m.get("protocolMapper") == AUDIENCE_MAPPER
        and (m.get("config") or {}).get("included.custom.audience") == names.API
        for m in mappers
    )


def setup(api: Api, desired: Desired, *, dry_run: bool, out: Callable[[str], None]) -> int:
    planner = Planner(api, desired)
    managed = planner.managed()
    if managed:
        out(
            f"realm {desired.realm} is managed by the platform (clients {', '.join(managed)}"
            f" carry {MANAGED}); its realm sync owns Flow's clients, nothing changed (FL-21)"
        )
        return 2
    changes = planner.plan()
    for change in changes:
        out(("would " if dry_run else "") + change.what)
    for note in planner.notes:
        out("note: " + note)
    if dry_run:
        if not changes and not planner.notes:
            out("realm in the desired state")
        return 3 if changes else (1 if planner.notes else 0)
    for change in changes:
        change.apply()
    remaining = Planner(api, desired).plan()
    if remaining:  # pragma: no cover - the IdP did not keep a change
        for change in remaining:
            out("not applied: " + change.what)
        return 1
    out(f"realm {desired.realm} in the desired state ({len(changes)} changes)")
    errors = check_realm(api.get, desired.realm)
    if desired.person_roles:
        errors += check_person_roles(api.get, desired.realm, desired.first_admin)
    for error in errors:
        out("doctor: " + error)
    return 1 if errors or planner.notes else 0


class HttpApi:  # pragma: no cover - needs an IdP
    def __init__(self, idp: str, token: str) -> None:
        import httpx  # noqa: PLC0415 - only the setup needs it

        self.client = httpx.Client(
            base_url=idp, headers={"Authorization": f"Bearer {token}"}, timeout=30
        )

    def get(self, path: str) -> Any:
        answer = self.client.get(path)
        answer.raise_for_status()
        return answer.json()

    def post(self, path: str, body: Any) -> None:
        self.client.post(path, json=body).raise_for_status()

    def put(self, path: str, body: Any) -> None:
        if body is None:
            self.client.put(path).raise_for_status()
        else:
            self.client.put(path, json=body).raise_for_status()

    def delete(self, path: str, body: Any = None) -> None:
        if body is None:
            self.client.delete(path).raise_for_status()
        else:
            self.client.request("DELETE", path, json=body).raise_for_status()


def _connection(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--idp", required=True, help="base URL of the IdP")
    parser.add_argument("--admin-token-file", type=Path, required=True)


def _persons(ns: argparse.Namespace) -> int:  # pragma: no cover - needs an IdP
    from papaia_flow_services import idp_persons  # noqa: PLC0415 - only this command

    try:
        if not _REALM_NAME.fullmatch(ns.realm):
            raise ValueError("realm: not a realm name")
        if ns.first_admin is not None:
            idp_persons.check_user(ns.first_admin)
        if ns.action != "list":
            idp_persons.check_user(ns.user)
        if ns.action in ("add", "set") and ns.role is not None:
            idp_persons.check_role(ns.role)
    except ValueError as exc:
        print(f"flow-idp persons: {exc}", file=sys.stderr)  # noqa: T201
        return idp_persons.EX_USAGE
    token = ns.admin_token_file.read_text("utf-8").strip()
    persons = idp_persons.Persons(HttpApi(ns.idp, token), ns.realm, first_admin=ns.first_admin)
    try:
        return idp_persons.command(
            ns.action, persons, user=getattr(ns, "user", None), role=getattr(ns, "role", None),
            out=print,
        )  # fmt: skip
    except idp_persons.PersonError as exc:
        print(f"flow-idp persons: {exc}", file=sys.stderr)  # noqa: T201
        return idp_persons.EX_REFUSED


def _check_roles(ns: argparse.Namespace) -> int:  # pragma: no cover - needs an IdP
    if not _REALM_NAME.fullmatch(ns.realm) or not USER_NAME.fullmatch(ns.first_admin):
        print("flow-idp check-roles: realm or first administrator is not a name", file=sys.stderr)  # noqa: T201
        return 2
    token = ns.admin_token_file.read_text("utf-8").strip()
    errors = check_person_roles(HttpApi(ns.idp, token).get, ns.realm, ns.first_admin)
    for error in errors:
        print(f"ERROR realm {ns.realm}: {error}")  # noqa: T201
    if not errors:
        print(f"OK    realm {ns.realm}: roles {', '.join(names.CATALOG_ROLES)};"  # noqa: T201
              f" {ns.first_admin} holds {names.ADMIN_ROLE}")  # fmt: skip
    return 1 if errors else 0


_REALM_NAME = re.compile(r"[a-z][a-z0-9-]{0,35}")


def main(argv: list[str] | None = None) -> int:  # pragma: no cover - thin CLI
    parser = argparse.ArgumentParser(prog="flow-idp", description=__doc__.split("\n", 1)[0])
    sub = parser.add_subparsers(dest="command", required=True)
    p_setup = sub.add_parser("setup")
    p_setup.add_argument("--config", type=Path, required=True)
    p_setup.add_argument("--keys-dir", type=Path, required=True)
    _connection(p_setup)
    p_setup.add_argument("--dry-run", action="store_true")
    p_setup.add_argument("--console-url", help="origin of the console (FLOW_CONSOLE_URL)")
    p_setup.add_argument("--first-admin", help="user name of the first administrator")
    p_persons = sub.add_parser("persons", help="persons and their role (realm owned by Flow)")
    p_persons.add_argument("--realm", required=True)
    _connection(p_persons)
    p_persons.add_argument("--first-admin", help="user name of the first administrator")
    actions = p_persons.add_subparsers(dest="action", required=True)
    for action, role in (("add", "required"), ("set", "optional"), ("remove", None)):
        p_action = actions.add_parser(action)
        p_action.add_argument("--user", required=True)
        if role is not None:
            p_action.add_argument(
                "--role", required=role == "required", choices=names.CATALOG_ROLES
            )
    actions.add_parser("list")
    p_roles = sub.add_parser("check-roles", help="the person roles of a realm owned by Flow")
    p_roles.add_argument("--realm", required=True)
    _connection(p_roles)
    p_roles.add_argument("--first-admin", required=True)
    ns = parser.parse_args(argv)
    if ns.command == "persons":
        return _persons(ns)
    if ns.command == "check-roles":
        return _check_roles(ns)
    try:
        desired = load(
            ns.config, ns.keys_dir, console_url=ns.console_url, first_admin=ns.first_admin
        )
    except ConfigError as exc:
        print(f"flow-idp: {exc}", file=sys.stderr)  # noqa: T201
        return 2
    token = ns.admin_token_file.read_text("utf-8").strip()
    return setup(HttpApi(ns.idp, token), desired, dry_run=ns.dry_run, out=print)


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
