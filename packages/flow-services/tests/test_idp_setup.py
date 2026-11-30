"""``flow-idp setup`` against an in-memory admin API (ADR 0057, ADR 0129)."""

from __future__ import annotations

import copy
import json
import re
import uuid
from pathlib import Path
from typing import Any

import pytest
from cryptography.hazmat.primitives.asymmetric import ec

from papaia_flow_contract.context import ContextAssertions
from papaia_flow_services import names as flow_names
from papaia_flow_services.exchange import TOKEN_EXCHANGE
from papaia_flow_services.idp_setup import ConfigError, Desired, Planner, load, setup

REALM = "r"
B = f"/admin/realms/{REALM}"
FOREIGN_POLICY = {
    "name": "studio-only",
    "enabled": True,
    "conditions": [
        {"condition": "grant-type", "configuration": {"grant_types": [TOKEN_EXCHANGE]}},
        {
            "condition": "client-attributes",
            "configuration": {"attributes": '[{"key":"papaia.owner","value":"studio"}]'},
        },
    ],
    "profiles": ["foreign"],
}


class FakeKeycloak:
    """The admin API paths the setup and the doctor use, nothing more."""

    def __init__(self) -> None:
        self.clients: list[dict[str, Any]] = [
            {"id": "rm", "clientId": "realm-management"},
            {"id": "cli", "clientId": "flow-dev-cli", "publicClient": True},
            # As left by a realm import or an earlier setup: flow exists with a
            # client secret and token exchange (audience and exchanger at once).
            {
                "id": "f",
                "clientId": "flow",
                "clientAuthenticatorType": "client-secret",
                "fullScopeAllowed": True,
                "attributes": {"keep": "me", "standard.token.exchange.enabled": "true"},
            },  # fmt: skip
        ]
        self.scopes: list[dict[str, Any]] = [
            {"id": "s-profile", "name": "profile"},
            {"id": "s-offline", "name": "offline_access"},
        ]
        self.assigned: dict[tuple[str, str], list[str]] = {}
        self.roles: list[dict[str, Any]] = [{"id": "r-admin", "name": "flow-admin"}]
        self.users: dict[str, str] = {}  # client id -> service account user id
        self.mappings: dict[str, list[dict[str, Any]]] = {}
        self.client_mappings: dict[str, list[dict[str, Any]]] = {}
        self.profiles: list[dict[str, Any]] = [{"name": "foreign", "executors": []}]
        self.policies: list[dict[str, Any]] = [copy.deepcopy(FOREIGN_POLICY)]
        self.writes = 0
        self.features = {"TOKEN_EXCHANGE": False, "TOKEN_EXCHANGE_STANDARD_V2": True}

    def _client(self, cid: str) -> dict[str, Any]:
        return next(c for c in self.clients if c["id"] == cid)

    def by_name(self, client_id: str) -> dict[str, Any]:
        return next(c for c in self.clients if c["clientId"] == client_id)

    def scope(self, name: str) -> dict[str, Any]:
        return next(s for s in self.scopes if s["name"] == name)

    def scope_names(self, client_id: str, kind: str) -> set[str]:
        ids = self.assigned.get((self.by_name(client_id)["id"], kind), [])
        return {s["name"] for s in self.scopes if s["id"] in ids}

    def _account(self, client: dict[str, Any]) -> None:
        if client.get("serviceAccountsEnabled") and client["id"] not in self.users:
            uid = "u-" + client["id"]
            self.users[client["id"]] = uid
            self.mappings[uid] = []

    def get(self, path: str) -> Any:  # noqa: PLR0911, PLR0912 - one answer per path
        if path == "/admin/serverinfo":
            return {"features": [{"name": k, "enabled": v} for k, v in self.features.items()]}
        if path == f"{B}/clients":
            return copy.deepcopy(self.clients)
        if path == f"{B}/client-scopes":
            return copy.deepcopy(self.scopes)
        if path == f"{B}/roles":
            return copy.deepcopy(self.roles)
        if m := re.fullmatch(f"{B}/roles/([^/]+)", path):
            return next(r for r in self.roles if r["name"] == m[1])
        if m := re.fullmatch(f"{B}/clients/([^/]+)/(optional|default)-client-scopes", path):
            ids = self.assigned.get((m[1], m[2]), [])
            return [s for s in self.scopes if s["id"] in ids]
        if m := re.fullmatch(f"{B}/clients/([^/]+)/service-account-user", path):
            return {"id": self.users[m[1]]}
        if m := re.fullmatch(f"{B}/users/([^/]+)/role-mappings/realm(/composite)?", path):
            return copy.deepcopy(self.mappings[m[1]])
        if m := re.fullmatch(f"{B}/users/([^/]+)/role-mappings/clients/rm(/composite)?", path):
            return copy.deepcopy(self.client_mappings.get(m[1], []))
        if m := re.fullmatch(f"{B}/clients/([^/]+)/scope-mappings/clients/rm", path):
            return copy.deepcopy(self.client_mappings.get("scope-" + m[1], []))
        if m := re.fullmatch(f"{B}/clients/rm/roles/([^/]+)", path):
            return {"id": "rm-" + m[1], "name": m[1]}
        if path == f"{B}/client-policies/profiles":
            return {"profiles": copy.deepcopy(self.profiles)}
        if path == f"{B}/client-policies/policies":
            return {"policies": copy.deepcopy(self.policies)}
        raise KeyError(path)

    def post(self, path: str, body: Any) -> None:
        self.writes += 1
        if path == f"{B}/clients":
            client = {"id": str(uuid.uuid4()), **copy.deepcopy(body)}
            self.clients.append(client)
            self._account(client)
        elif path == f"{B}/client-scopes":
            self.scopes.append({"id": str(uuid.uuid4()), **copy.deepcopy(body)})
        elif m := re.fullmatch(f"{B}/client-scopes/([^/]+)/protocol-mappers/models", path):
            scope = next(s for s in self.scopes if s["id"] == m[1])
            scope.setdefault("protocolMappers", []).append(copy.deepcopy(body))
        elif path == f"{B}/roles":
            self.roles.append({"id": str(uuid.uuid4()), **body})
        elif m := re.fullmatch(f"{B}/users/([^/]+)/role-mappings/realm", path):
            self.mappings[m[1]].extend(copy.deepcopy(body))
        elif m := re.fullmatch(f"{B}/clients/([^/]+)/scope-mappings/clients/rm", path):
            self.client_mappings.setdefault("scope-" + m[1], []).extend(copy.deepcopy(body))
        elif m := re.fullmatch(f"{B}/users/([^/]+)/role-mappings/clients/rm", path):
            self.client_mappings.setdefault(m[1], []).extend(copy.deepcopy(body))
        else:
            raise KeyError(path)

    def delete(self, path: str, body: Any = None) -> None:
        self.writes += 1
        if m := re.fullmatch(f"{B}/client-scopes/([^/]+)/protocol-mappers/models/([^/]+)", path):
            scope = next(s for s in self.scopes if s["id"] == m[1])
            scope["protocolMappers"] = [x for x in scope["protocolMappers"] if x.get("id") != m[2]]
            return
        if m := re.fullmatch(f"{B}/client-scopes/([^/]+)", path):
            self.scopes = [s for s in self.scopes if s["id"] != m[1]]
            for ids in self.assigned.values():
                while m[1] in ids:
                    ids.remove(m[1])
            return
        m = re.fullmatch(f"{B}/clients/([^/]+)/(optional|default)-client-scopes/([^/]+)", path)
        if m is None:
            raise KeyError(path)
        self.assigned[(m[1], m[2])].remove(m[3])

    def put(self, path: str, body: Any) -> None:
        self.writes += 1
        if m := re.fullmatch(f"{B}/clients/([^/]+)/(optional|default)-client-scopes/([^/]+)", path):
            self.assigned.setdefault((m[1], m[2]), []).append(m[3])
        elif m := re.fullmatch(f"{B}/clients/([^/]+)", path):
            # Keycloak merges: a field left out (or null) keeps its value; an
            # attribute left out keeps its value, one sent empty or null is removed.
            client = self._client(m[1])
            body = copy.deepcopy(body)
            attributes = body.pop("attributes", None)
            client.update({k: v for k, v in body.items() if v is not None})
            if attributes is not None:
                held = client.setdefault("attributes", {})
                for key, value in attributes.items():
                    if value is None or value == "":
                        held.pop(key, None)
                    else:
                        held[key] = value
            self._account(client)
        elif path == f"{B}/client-policies/profiles":
            self.profiles = copy.deepcopy(body["profiles"])
        elif path == f"{B}/client-policies/policies":
            self.policies = copy.deepcopy(body["policies"])
        else:
            raise KeyError(path)


def _jwks(directory: Path, name: str) -> str:
    key = ec.generate_private_key(ec.SECP256R1())
    (directory / f"{name}-jwks.json").write_text(
        json.dumps(ContextAssertions(key, f"{name}-1", "", "").jwks())
    )
    return f"{name}-jwks.json"


CONFIG = """
realm = "r"
engine_client_jwks = "{engine}"
resources = ["provider-sql"]
default_scope_clients = ["flow-dev-cli"]
decision_clients = ["flow-dev-cli"]

[[identities]]
client_id = "svc-flow-a"
jwks = "{a}"

[[identities]]
client_id = "svc-flow-b"
description = "Reports"
jwks = "{b}"
"""


def _load(tmp_path: Path, extra: str = "", *keys: str) -> Desired:
    names = {n: _jwks(tmp_path, n) for n in ("engine", "a", "b", *keys)}
    (tmp_path / "idp.toml").write_text(extra + CONFIG.format(**names))
    return load(tmp_path / "idp.toml", tmp_path)


@pytest.fixture
def desired(tmp_path: Path) -> Desired:
    return _load(tmp_path)


def _ok(kc: FakeKeycloak, desired: Desired) -> list[str]:
    lines: list[str] = []
    assert setup(kc, desired, dry_run=False, out=lines.append) == 0, lines
    return lines


def test_dry_run_lists_changes_and_writes_nothing(desired: Desired) -> None:
    kc = FakeKeycloak()
    lines: list[str] = []
    assert setup(kc, desired, dry_run=True, out=lines.append) == 3  # noqa: PLR2004
    assert kc.writes == 0
    text = "\n".join(lines)
    assert re.search(r"would update client flow: .*bearerOnly: null -> true", text)
    assert 'standard.token.exchange.enabled: "true" -> "false"' in text
    assert "would create client flow-engine" in text
    assert "would create client svc-flow-a" in text
    # No client policy and no client profile of Flow any more (MN-03, PLT-16).
    assert "client policy" not in text
    assert "client profile" not in text


def test_flow_is_bearer_only_and_the_engine_exchanges(desired: Desired) -> None:
    """RE-01: ``flow`` is the audience only, ``flow-engine`` the only exchanger."""
    kc = FakeKeycloak()
    _ok(kc, desired)
    flow = kc.by_name("flow")
    assert flow["bearerOnly"] is True
    assert flow["attributes"]["standard.token.exchange.enabled"] == "false"
    assert flow["fullScopeAllowed"] is False
    assert flow["standardFlowEnabled"] is False
    assert flow["serviceAccountsEnabled"] is False
    assert flow["attributes"]["keep"] == "me"  # unmanaged attributes stay
    engine = kc.by_name("flow-engine")
    assert engine["clientAuthenticatorType"] == "client-jwt"
    assert engine["attributes"]["standard.token.exchange.enabled"] == "true"
    assert engine["fullScopeAllowed"] is False
    assert engine["publicClient"] is False
    assert engine["bearerOnly"] is False
    assert "offline_access" in kc.scope_names("flow-engine", "optional")
    assert "provider-sql" in kc.scope_names("flow-engine", "optional")
    # The console and the CLI exist only when the installation names them.
    assert {c["clientId"] for c in kc.clients}.isdisjoint({"flow-console", "flow-cli"})


def test_no_client_with_token_exchange_is_an_audience(tmp_path: Path) -> None:
    """MN-07 at the realm: a token exchanged for ``flow`` names no exchanging
    client in ``aud``, and ``flow`` cannot exchange; so nothing of Flow can
    exchange it again (ISB-P01, RE-57)."""
    desired = _load(tmp_path, 'console_client_jwks = "{console}"\ncli = true\n'.format(
        console=_jwks(tmp_path, "console")))  # fmt: skip
    kc = FakeKeycloak()
    _ok(kc, desired)
    audiences = {
        (m.get("config") or {}).get("included.custom.audience")
        for s in kc.scopes
        for m in s.get("protocolMappers", [])
        if m.get("protocolMapper") == "oidc-audience-mapper"
    }
    exchangers = {
        c["clientId"]
        for c in kc.clients
        if (c.get("attributes") or {}).get("standard.token.exchange.enabled") == "true"
    }
    assert exchangers == {"flow-engine", "flow-console"}
    assert audiences == {"flow", "provider-sql"}
    assert not audiences & exchangers
    names = {s["name"] for s in kc.scopes}
    assert {"aud-flow", "provider-sql"} <= names
    assert not {"flow", "aud-flow-engine", "aud-flow-console", "aud-flow-cli"} & names


def test_console_and_cli_ask_for_aud_flow_as_optional_scope(tmp_path: Path) -> None:
    desired = _load(tmp_path, 'console_client_jwks = "{console}"\ncli = true\n'.format(
        console=_jwks(tmp_path, "console")))  # fmt: skip
    kc = FakeKeycloak()
    _ok(kc, desired)
    console = kc.by_name("flow-console")
    assert console["clientAuthenticatorType"] == "client-jwt"
    assert console["attributes"]["pkce.code.challenge.method"] == "S256"
    assert console["standardFlowEnabled"] is True
    assert console["directAccessGrantsEnabled"] is False
    assert console["implicitFlowEnabled"] is False
    assert kc.scope_names("flow-console", "optional") == {"aud-flow"}
    assert "aud-flow" not in kc.scope_names("flow-console", "default")
    cli = kc.by_name("flow-cli")
    assert cli["publicClient"] is True
    assert cli["standardFlowEnabled"] is False
    assert cli["directAccessGrantsEnabled"] is False
    assert cli["attributes"]["oauth2.device.authorization.grant.enabled"] == "true"
    assert cli["attributes"]["standard.token.exchange.enabled"] == "false"
    assert kc.scope_names("flow-cli", "optional") == {"aud-flow"}
    for client in ("flow-console", "flow-cli"):
        assert "offline_access" not in kc.scope_names(client, "optional")
        assert "aud-flow" not in kc.scope_names(client, "default")


CONSOLE_URL = "https://flow.example.com:8443"


def _console_desired(tmp_path: Path, url: str | None = CONSOLE_URL) -> Desired:
    names = {n: _jwks(tmp_path, n) for n in ("engine", "a", "b", "console")}
    extra = f'console_client_jwks = "{names["console"]}"\n'
    (tmp_path / "idp.toml").write_text(extra + CONFIG.format(**names))
    return load(tmp_path / "idp.toml", tmp_path, console_url=url)


def test_the_console_client_gets_the_addresses_of_the_installation(tmp_path: Path) -> None:
    """FLO-01-A1, A6: after the setup the console signs in without a manual step."""
    kc = FakeKeycloak()
    desired = _console_desired(tmp_path)
    _ok(kc, desired)
    console = kc.by_name("flow-console")
    assert console["redirectUris"] == [CONSOLE_URL + "/auth/callback"]
    assert console["webOrigins"] == [CONSOLE_URL]
    assert console["frontchannelLogout"] is False
    attributes = console["attributes"]
    assert attributes["post.logout.redirect.uris"] == CONSOLE_URL + "/"
    assert attributes["backchannel.logout.url"] == CONSOLE_URL + "/auth/backchannel-logout"
    assert attributes["backchannel.logout.session.required"] == "true"
    assert console["publicClient"] is False
    assert "secret" not in console
    # A second run changes nothing.
    writes = kc.writes
    _ok(kc, desired)
    assert kc.writes == writes


def test_a_changed_address_moves_the_console_client(tmp_path: Path) -> None:
    kc = FakeKeycloak()
    _ok(kc, _console_desired(tmp_path))
    _ok(kc, _console_desired(tmp_path, "https://flow.example.org"))
    console = kc.by_name("flow-console")
    assert console["redirectUris"] == ["https://flow.example.org/auth/callback"]
    assert console["webOrigins"] == ["https://flow.example.org"]


def test_without_an_address_the_redirects_are_left_alone(tmp_path: Path) -> None:
    kc = FakeKeycloak()
    _ok(kc, _console_desired(tmp_path))
    _ok(kc, _console_desired(tmp_path, None))
    assert kc.by_name("flow-console")["redirectUris"] == [CONSOLE_URL + "/auth/callback"]


@pytest.mark.parametrize(
    "url",
    [
        "http://flow.example.com",
        "https://flow.example.com/console",
        "https://flow.example.com/?a=1",
        "https://user@flow.example.com",
        "https://*.example.com",
        "flow.example.com",
        "https://",
        "https://flow.example.com#x",
    ],
)
def test_the_console_address_is_an_https_origin(tmp_path: Path, url: str) -> None:
    with pytest.raises(ConfigError, match="console"):
        _console_desired(tmp_path, url)


def test_an_address_needs_the_console_client(tmp_path: Path) -> None:
    names = {n: _jwks(tmp_path, n) for n in ("engine", "a", "b")}
    (tmp_path / "idp.toml").write_text(CONFIG.format(**names))
    with pytest.raises(ConfigError, match="console_client_jwks"):
        load(tmp_path / "idp.toml", tmp_path, console_url=CONSOLE_URL)


def test_setup_reaches_the_state_the_doctor_wants_and_is_idempotent(desired: Desired) -> None:
    kc = FakeKeycloak()
    _ok(kc, desired)
    # Each service identity has its own key and the marker role.
    keys = {
        c["clientId"]: json.loads(c["attributes"]["jwks.string"])["keys"][0]["x"]
        for c in kc.clients
        if c["clientId"] in {"flow-engine", "svc-flow-a", "svc-flow-b"}
    }
    assert len(set(keys.values())) == 3  # noqa: PLR2004
    for uid in kc.users.values():
        assert [r["name"] for r in kc.mappings[uid]] == ["flow-service-identity"]
    for identity in ("svc-flow-a", "svc-flow-b"):
        assert kc.scope_names(identity, "optional") == {"provider-sql"}
    writes = kc.writes
    again: list[str] = []
    assert setup(kc, desired, dry_run=True, out=again.append) == 0
    assert again == ["realm in the desired state"]
    assert setup(kc, desired, dry_run=False, out=again.append) == 0
    assert kc.writes == writes  # a second run changes nothing (FLO-34-A4)


def test_setup_creates_no_client_policy_and_removes_the_retired_one(desired: Desired) -> None:
    """MN-03, PLT-16: the downscoping policy is gone; other policies stay."""
    kc = FakeKeycloak()
    kc.profiles.append(
        {
            "name": "flow-downscope",
            "executors": [{"executor": "downscope-assertion-grant-enforcer"}],
        }
    )
    kc.policies.append(
        {
            "name": "flow-downscope",
            "enabled": True,
            "conditions": [
                {"condition": "grant-type", "configuration": {"grant_types": [TOKEN_EXCHANGE]}}
            ],
            "profiles": ["flow-downscope"],
        }
    )
    lines = _ok(kc, desired)
    assert "remove client policy flow-downscope" in lines
    assert "remove client profile flow-downscope" in lines
    assert kc.profiles == [{"name": "foreign", "executors": []}]
    assert kc.policies == [FOREIGN_POLICY]
    fresh = FakeKeycloak()
    _ok(fresh, desired)
    assert fresh.profiles == [{"name": "foreign", "executors": []}]
    assert fresh.policies == [FOREIGN_POLICY]


def test_the_retired_scope_flow_is_removed(desired: Desired) -> None:
    """FLO-35-A2: one scope name for the audience of Flow, ``aud-flow``."""
    kc = FakeKeycloak()
    kc.scopes.append(
        {
            "id": "s-old",
            "name": "flow",
            "protocolMappers": [
                {
                    "protocolMapper": "oidc-audience-mapper",
                    "config": {"included.custom.audience": "flow"},
                }
            ],
        }
    )
    lines = _ok(kc, desired)
    assert "remove the retired client scope flow (now aud-flow)" in lines
    assert "flow" not in {s["name"] for s in kc.scopes}
    # A foreign scope that happens to be called flow is not Flow's: it stays.
    other = FakeKeycloak()
    other.scopes.append({"id": "s-x", "name": "flow", "protocolMappers": []})
    _ok(other, desired)
    assert "flow" in {s["name"] for s in other.scopes}


def _is_flows(client: dict[str, Any]) -> bool:
    """Flow's clients by name unless another module owns them, and the
    resource servers Flow created (owner flow); the rule of the setup."""
    owner = (client.get("attributes") or {}).get("papaia.owner")
    if owner is not None:
        return bool(owner == "flow")
    return flow_names.is_flow_client(client["clientId"])


def _foreign(kc: FakeKeycloak) -> dict[str, Any]:
    flow_ids = {c["id"] for c in kc.clients if _is_flows(c)}
    return {
        "clients": [c for c in kc.clients if c["id"] not in flow_ids],
        "assigned": {k: sorted(v) for k, v in kc.assigned.items() if k[0] not in flow_ids},
        "policies": kc.policies,
        "profiles": kc.profiles,
    }


def test_setup_changes_no_foreign_client(tmp_path: Path) -> None:
    """FLO-34-A3: only objects of Flow change. A foreign client that holds the
    decision scope by hand is reported, not changed (SE-48 b)."""
    desired = _load(tmp_path, 'console_client_jwks = "{console}"\ncli = true\n'.format(
        console=_jwks(tmp_path, "console")))  # fmt: skip
    foreign: list[dict[str, Any]] = [
        {"id": "chat", "clientId": "librechat", "publicClient": True},
        {
            "id": "gw",
            "clientId": "papaia-studio-gateway",
            "attributes": {"standard.token.exchange.enabled": "true"},
        },
        {"id": "pl", "clientId": "mcp-paperless", "bearerOnly": True},
    ]
    kc = FakeKeycloak()
    kc.clients += copy.deepcopy(foreign)
    kc.assigned[("gw", "default")] = ["s-profile"]
    _ok(kc, desired)
    decide = kc.scope("flow:approval.decide")
    kc.assigned.setdefault(("chat", "optional"), []).append(decide["id"])
    before = copy.deepcopy(_foreign(kc))
    lines: list[str] = []
    assert setup(kc, desired, dry_run=False, out=lines.append) == 1
    note = "note: client librechat holds flow:approval.decide (optional); not changed"
    assert any(line.startswith(note) for line in lines), lines
    assert _foreign(kc) == before
    # From a fresh realm: the same foreign objects before and after.
    fresh = FakeKeycloak()
    fresh.clients += copy.deepcopy(foreign)
    fresh.assigned[("gw", "default")] = ["s-profile"]
    start = copy.deepcopy(_foreign(fresh))
    _ok(fresh, desired)
    assert _foreign(fresh) == start


def test_setup_refuses_a_realm_the_platform_manages(desired: Desired) -> None:
    """FL-21: in the stack the core's realm sync owns Flow's clients; the setup
    of Flow does not run there (FLO-34-A6)."""
    kc = FakeKeycloak()
    kc.by_name("flow")["attributes"]["papaia.managed"] = "true"
    lines: list[str] = []
    assert setup(kc, desired, dry_run=False, out=lines.append) == 2  # noqa: PLR2004
    assert kc.writes == 0
    assert any("managed by the platform" in line for line in lines)


def test_directory_client_reads_users_only_and_is_no_service_identity(tmp_path: Path) -> None:
    names = {n: _jwks(tmp_path, n) for n in ("engine", "a", "b", "dir")}
    config = CONFIG.format(**names) + f'\n[directory]\njwks = "{names["dir"]}"\n'
    (tmp_path / "idp.toml").write_text(config)
    desired = load(tmp_path / "idp.toml", tmp_path)
    kc = FakeKeycloak()
    _ok(kc, desired)
    client = kc.by_name("flow-directory")
    uid = kc.users[client["id"]]
    assert [r["name"] for r in kc.client_mappings[uid]] == ["view-users"]
    assert [r["name"] for r in kc.client_mappings["scope-" + client["id"]]] == ["view-users"]
    assert kc.mappings[uid] == []  # no marker role: not usable as run identity
    writes = kc.writes
    _ok(kc, desired)
    assert kc.writes == writes
    # The directory client shares no key with another client.
    shared = CONFIG.format(**names) + f'\n[directory]\njwks = "{names["a"]}"\n'
    (tmp_path / "idp.toml").write_text(shared)
    with pytest.raises(ConfigError, match="share a key"):
        load(tmp_path / "idp.toml", tmp_path)


def _directory_desired(tmp_path: Path) -> Desired:
    names = {n: _jwks(tmp_path, n) for n in ("engine", "a", "b", "dir")}
    config = CONFIG.format(**names) + f'\n[directory]\njwks = "{names["dir"]}"\n'
    (tmp_path / "idp.toml").write_text(config)
    return load(tmp_path / "idp.toml", tmp_path)


def test_directory_client_carries_the_audience_of_the_administration_api(
    tmp_path: Path,
) -> None:
    """The administration API of the provider refuses a token without its
    audience (401). The realm's own scope kc-admin-api adds only that
    audience; the directory client gets it as a default scope, no other
    client gets it, and the rights stay realm-management/view-users."""
    desired = _directory_desired(tmp_path)
    kc = FakeKeycloak()
    kc.scopes.append({"id": "s-admin-api", "name": "kc-admin-api"})
    lines = _ok(kc, desired)
    assert "add default scope kc-admin-api to client flow-directory" in lines
    assert "kc-admin-api" in kc.scope_names("flow-directory", "default")
    holders = {
        c["clientId"]
        for c in kc.clients
        for kind in ("default", "optional")
        if "s-admin-api" in kc.assigned.get((c["id"], kind), [])
    }
    assert holders == {"flow-directory"}
    client = kc.by_name("flow-directory")
    assert client["fullScopeAllowed"] is False
    uid = kc.users[client["id"]]
    assert [r["name"] for r in kc.client_mappings[uid]] == ["view-users"]
    assert kc.mappings[uid] == []
    writes = kc.writes
    _ok(kc, desired)
    assert kc.writes == writes


def test_a_realm_without_the_admin_api_scope_is_left_as_it_is(tmp_path: Path) -> None:
    """A provider that defines no kc-admin-api scope checks no such audience:
    the setup asks for nothing it cannot create and creates no scope."""
    desired = _directory_desired(tmp_path)
    kc = FakeKeycloak()
    lines = _ok(kc, desired)
    assert not any("kc-admin-api" in line for line in lines)
    assert "kc-admin-api" not in {s["name"] for s in kc.scopes}


class RealmDefaultKeycloak(FakeKeycloak):
    """Keycloak 26.8 as a realm made by it may be set up (FLOW-105, finding 11
    of the acceptance): ``kc-admin-api`` is also a realm default scope, so a
    new client holds it from its creation, and a scope assigned twice stays
    assigned once (the provider answers 204, verified against 26.8.2).
    Every write is recorded by method and path."""

    def __init__(self) -> None:
        super().__init__()
        self.scopes.append({"id": "s-admin-api", "name": "kc-admin-api"})
        self.realm_defaults = ["s-admin-api"]
        self.written: list[tuple[str, str]] = []

    def post(self, path: str, body: Any) -> None:
        self.written.append(("POST", path))
        super().post(path, body)
        if path == f"{B}/clients":
            created = self.clients[-1]
            self.assigned.setdefault((created["id"], "default"), []).extend(self.realm_defaults)

    def put(self, path: str, body: Any) -> None:
        self.written.append(("PUT", path))
        m = re.fullmatch(f"{B}/clients/([^/]+)/(optional|default)-client-scopes/([^/]+)", path)
        if m and m[3] in self.assigned.get((m[1], m[2]), []):
            self.writes += 1
            return
        super().put(path, body)

    def delete(self, path: str, body: Any = None) -> None:
        self.written.append(("DELETE", path))
        super().delete(path, body)


def test_the_admin_audience_step_is_idempotent_when_the_realm_defaults_the_scope(
    tmp_path: Path,
) -> None:
    """The throw-away realm of SA-12 (way b) defines kc-admin-api, here also as
    a realm default scope: the first run gives flow-directory the scope once
    and exits 0; a second run with the same configuration plans no change,
    writes nothing and exits 0."""
    desired = _directory_desired(tmp_path)
    kc = RealmDefaultKeycloak()
    _ok(kc, desired)
    directory = kc.by_name("flow-directory")
    assert kc.assigned[(directory["id"], "default")].count("s-admin-api") == 1
    writes = kc.writes
    lines = _ok(kc, desired)
    assert kc.writes == writes
    assert lines[-1].endswith("in the desired state (0 changes)")
    assert not any("kc-admin-api" in line for line in lines)
    dry: list[str] = []
    assert setup(kc, desired, dry_run=True, out=dry.append) == 0
    assert dry == ["realm in the desired state"]


def test_the_admin_audience_step_assigns_a_scope_the_client_lacks_by_name(
    tmp_path: Path,
) -> None:
    """A directory client made before the realm defined the scope as a default
    (an earlier setup) gets it once, by its name; no other client gets it."""
    desired = _directory_desired(tmp_path)
    kc = RealmDefaultKeycloak()
    kc.realm_defaults = []
    _ok(kc, desired)
    kc.realm_defaults = ["s-admin-api"]
    writes = kc.writes
    _ok(kc, desired)
    assert kc.writes == writes
    holders = {
        c["clientId"]
        for c in kc.clients
        for kind in ("default", "optional")
        if "s-admin-api" in kc.assigned.get((c["id"], kind), [])
    }
    assert holders == {"flow-directory"}


def test_the_setup_never_writes_the_user_profile_or_a_setting_of_the_realm(
    tmp_path: Path,
) -> None:
    """FLOW-105: real persons keep the required profile of the realm. The
    setup writes clients, scopes, roles and their mappings only, never
    ``/users/profile``, the realm itself or its required actions."""
    desired = _directory_desired(tmp_path)
    kc = RealmDefaultKeycloak()
    _ok(kc, desired)
    _ok(kc, desired)
    assert kc.written
    for method, path in kc.written:
        assert path.startswith(f"{B}/"), (method, path)
        assert "/users/profile" not in path
        assert "required-actions" not in path
        assert not path.startswith(f"{B}/users/") or "/role-mappings/" in path, (method, path)


def test_rotated_identity_key_is_a_change(desired: Desired, tmp_path: Path) -> None:
    kc = FakeKeycloak()
    setup(kc, desired, dry_run=False, out=lambda _: None)
    (tmp_path / "a-jwks.json").unlink()
    _jwks(tmp_path, "a")
    rotated = load(tmp_path / "idp.toml", tmp_path)
    (change,) = [c.what for c in Planner(kc, rotated).plan()]
    found = re.fullmatch(
        r"update client svc-flow-a: jwks\.string: keys (\S+) -> keys (\S+)", change
    )
    assert found is not None
    assert found[1] != found[2]


def test_doctor_errors_fail_the_setup(desired: Desired) -> None:
    kc = FakeKeycloak()
    kc.features["TOKEN_EXCHANGE"] = True  # a server setting the tool cannot change
    lines: list[str] = []
    assert setup(kc, desired, dry_run=False, out=lines.append) == 1
    assert any(line.startswith("doctor: legacy token exchange") for line in lines)


def test_shared_keys_are_refused_before_any_change(tmp_path: Path) -> None:
    engine = _jwks(tmp_path, "engine")
    (tmp_path / "idp.toml").write_text(
        CONFIG.format(engine=engine, a=engine, b=_jwks(tmp_path, "b"))
    )
    with pytest.raises(ConfigError, match="share a key"):
        load(tmp_path / "idp.toml", tmp_path)


@pytest.mark.parametrize("resource", ["svc-flow-a", "flow-directory", "flow-reports"])
def test_a_resource_named_like_a_client_of_flow_is_refused(tmp_path: Path, resource: str) -> None:
    """A resource is bearer-only; an identity or the directory client signs in
    with a key. One client cannot be both, so the setup would never settle."""
    (tmp_path / "idp.toml").write_text(
        'realm = "r"\n'
        f'engine_client_jwks = "{_jwks(tmp_path, "engine")}"\n'
        f'resources = ["{resource}"]\n'
        f'[[identities]]\nclient_id = "svc-flow-a"\njwks = "{_jwks(tmp_path, "a")}"\n'
        f'[directory]\njwks = "{_jwks(tmp_path, "d")}"\n'
    )
    with pytest.raises(ConfigError, match=f"resources: {resource}"):
        load(tmp_path / "idp.toml", tmp_path)


def test_private_keys_and_unknown_settings_are_refused(tmp_path: Path) -> None:
    key = ec.generate_private_key(ec.SECP256R1())
    jwk = ContextAssertions(key, "k", "", "").jwks()
    jwk["keys"][0]["d"] = "secret"
    (tmp_path / "engine-jwks.json").write_text(json.dumps(jwk))
    (tmp_path / "idp.toml").write_text('realm = "r"\nengine_client_jwks = "engine-jwks.json"\n')
    with pytest.raises(ConfigError, match="public EC keys"):
        load(tmp_path / "idp.toml", tmp_path)
    _jwks(tmp_path, "engine")
    (tmp_path / "idp.toml").write_text(
        'realm = "r"\nengine_client_jwks = "engine-jwks.json"\nx = 1\n'
    )
    with pytest.raises(ConfigError, match="unknown keys"):
        load(tmp_path / "idp.toml", tmp_path)


@pytest.mark.parametrize(
    ("line", "message"),
    [
        # The key belongs to flow-engine now; flow is bearer-only.
        ('flow_client_jwks = "engine-jwks.json"', "engine_client_jwks"),
        ('flow_client = "flow"', "fixed name"),
        # Other modules reach Flow through the platform's pairings, never
        # through scopes this setup puts on their clients.
        ('exchange_clients = ["papaia-studio-gateway"]', "pairings"),
        ('decision_clients = ["librechat"]', "not a Flow client"),
        ('default_scope_clients = ["papaia-me"]', "not a Flow client"),
        ("cli = 1", "cli"),
    ],
)
def test_settings_that_would_change_foreign_clients_are_refused(
    tmp_path: Path, line: str, message: str
) -> None:
    _jwks(tmp_path, "engine")
    body = f'realm = "r"\nengine_client_jwks = "engine-jwks.json"\n{line}\n'
    if line.startswith("flow_client_jwks"):
        body = f'realm = "r"\n{line}\n'
    (tmp_path / "idp.toml").write_text(body)
    with pytest.raises(ConfigError, match=message):
        load(tmp_path / "idp.toml", tmp_path)


def test_setup_maps_the_keycloak_user_id_to_person_id(desired: Desired) -> None:
    """ADR 0069: the claim carries the user id; the person clients get it."""
    kc = FakeKeycloak()
    lines = _ok(kc, desired)
    assert "create client scope person-id with the Keycloak user id as person_id" in lines
    (mapper,) = kc.scope("person-id")["protocolMappers"]
    assert mapper["protocolMapper"] == "oidc-usermodel-property-mapper"
    assert mapper["config"]["user.attribute"] == "id"
    assert mapper["config"]["claim.name"] == "person_id"
    assert "person-id" in kc.scope_names("flow-dev-cli", "default")


def test_setup_puts_the_full_group_paths_into_kc_groups_for_the_person_clients(
    desired: Desired,
) -> None:
    """The groups of a person come with the token (way b) and a group task
    reaches a person only when the token names its group with the full path
    (FLO-20, FLO-30): the person clients get the claim kc_groups, in the
    access token only."""
    kc = FakeKeycloak()
    lines = _ok(kc, desired)
    assert "create client scope flow-groups with the full group paths as kc_groups" in lines
    scope = kc.scope("flow-groups")
    assert scope["attributes"]["include.in.token.scope"] == "false"
    (mapper,) = scope["protocolMappers"]
    assert mapper["protocolMapper"] == "oidc-group-membership-mapper"
    assert mapper["config"] == {
        "claim.name": "kc_groups",
        "full.path": "true",
        "access.token.claim": "true",
        "id.token.claim": "false",
        "userinfo.token.claim": "false",
        "introspection.token.claim": "true",
    }
    assert "flow-groups" in kc.scope_names("flow-dev-cli", "default")
    # Neither the engine nor a service identity carries the groups of a person.
    assert "flow-groups" not in kc.scope_names("flow-engine", "default")
    assert "flow-groups" not in kc.scope_names("svc-flow-a", "default")


def test_a_group_mapper_without_the_full_path_is_replaced(desired: Desired) -> None:
    """``flow-check`` does not name ``/flow-check``: the mapper of the scope
    Flow owns gets the full path back; nothing else of the realm changes."""
    kc = FakeKeycloak()
    _ok(kc, desired)
    scope = kc.scope("flow-groups")
    (mapper,) = scope["protocolMappers"]
    mapper["id"] = "m-short"
    mapper["config"]["full.path"] = "false"
    lines: list[str] = []
    assert setup(kc, desired, dry_run=False, out=lines.append) == 0
    assert "set the group mapper kc_groups of client scope flow-groups to the full path" in lines
    (mapper,) = kc.scope("flow-groups")["protocolMappers"]
    assert mapper["config"]["full.path"] == "true"


def test_foreign_person_id_mapper_is_reported_not_removed(desired: Desired) -> None:
    """The tool only touches what it manages; the doctor names the editable source."""
    kc = FakeKeycloak()
    kc.clients.append(
        {
            "id": "chat",
            "clientId": "librechat",
            "protocolMappers": [
                {
                    "name": "person_id",
                    "protocolMapper": "oidc-usermodel-attribute-mapper",
                    "config": {"user.attribute": "person_id", "claim.name": "person_id"},
                }
            ],
        }
    )
    lines: list[str] = []
    assert setup(kc, desired, dry_run=False, out=lines.append) == 1
    assert any("fills person_id from oidc-usermodel-attribute-mapper" in x for x in lines)
    assert "protocolMappers" in kc.by_name("librechat")


def test_only_the_decision_clients_can_ask_for_the_decision_scope(desired: Desired) -> None:
    # SE-48 (b): the scope is optional at the named Flow clients only.
    kc = FakeKeycloak()
    _ok(kc, desired)
    scope = kc.scope("flow:approval.decide")
    assert scope["attributes"]["include.in.token.scope"] == "true"
    assert "flow:approval.decide" in kc.scope_names("flow-dev-cli", "optional")
    assert "flow:approval.decide" not in kc.scope_names("flow-dev-cli", "default")
    holders = [k for k, ids in kc.assigned.items() if scope["id"] in ids]
    assert holders == [("cli", "optional")]


OLD_FLOW_SCOPE = {
    "id": "s-old",
    "name": "flow",
    "protocolMappers": [
        {"protocolMapper": "oidc-audience-mapper", "config": {"included.custom.audience": "flow"}}
    ],
}


def test_the_retired_scope_flow_stays_while_a_foreign_client_holds_it(desired: Desired) -> None:
    """FLO-34-A3 on the upgrade path: an earlier setup gave ``flow`` to other
    modules (``exchange_clients``). Deleting the scope would change their
    default scopes; it stays and the clients to move to ``aud-flow`` are named."""
    kc = FakeKeycloak()
    kc.clients.append({"id": "gw", "clientId": "papaia-studio-gateway"})
    kc.scopes.append(copy.deepcopy(OLD_FLOW_SCOPE))
    kc.assigned[("gw", "default")] = ["s-profile", "s-old"]
    kc.assigned[("cli", "default")] = ["s-old"]  # a client of Flow does not block it
    before = copy.deepcopy(_foreign(kc))
    lines: list[str] = []
    assert setup(kc, desired, dry_run=False, out=lines.append) == 1
    assert "flow" in {s["name"] for s in kc.scopes}
    assert kc.scope_names("papaia-studio-gateway", "default") == {"profile", "flow"}
    assert _foreign(kc) == before
    assert not any(line.startswith("remove the retired client scope") for line in lines)
    note = (
        "note: the retired client scope flow is held by papaia-studio-gateway (default);"
        " not removed, move these clients to aud-flow"
    )
    assert any(line.startswith(note) for line in lines), lines
    # Once the foreign client is moved, the next run removes the scope.
    kc.assigned[("gw", "default")] = ["s-profile"]
    lines = _ok(kc, desired)
    assert "remove the retired client scope flow (now aud-flow)" in lines


def test_a_flow_client_not_named_loses_the_decision_scope(desired: Desired) -> None:
    """SE-48 (b): a client of Flow the installation does not name for decisions
    loses the scope; only a foreign holder is merely reported (FLO-34-A3)."""
    kc = FakeKeycloak()
    _ok(kc, desired)
    decide = kc.scope("flow:approval.decide")["id"]
    sa = kc.by_name("svc-flow-a")["id"]
    kc.assigned.setdefault((sa, "optional"), []).append(decide)
    kc.assigned.setdefault(("cli", "default"), []).append(decide)
    lines = _ok(kc, desired)
    assert "remove optional scope flow:approval.decide from client svc-flow-a (SE-48 b)" in lines
    assert "remove default scope flow:approval.decide from client flow-dev-cli (SE-48 b)" in lines
    holders = [k for k, ids in kc.assigned.items() if decide in ids]
    assert holders == [("cli", "optional")]


def test_a_resource_client_flow_did_not_create_is_not_changed(tmp_path: Path) -> None:
    """FLO-34-A3: a resource the installation names may be another module's
    client (``mcp-paperless``); only a resource client Flow created
    (``papaia.owner=flow``) is updated."""
    names = {n: _jwks(tmp_path, n) for n in ("engine", "a", "b")}
    config = CONFIG.format(**names).replace(
        'resources = ["provider-sql"]', 'resources = ["provider-sql", "mcp-paperless"]'
    )
    (tmp_path / "idp.toml").write_text(config)
    desired = load(tmp_path / "idp.toml", tmp_path)
    kc = FakeKeycloak()
    paperless = {
        "id": "pl",
        "clientId": "mcp-paperless",
        "bearerOnly": False,
        "publicClient": False,
        "attributes": {"papaia.owner": "paperless"},
    }
    kc.clients.append(copy.deepcopy(paperless))
    lines: list[str] = []
    assert setup(kc, desired, dry_run=False, out=lines.append) == 1
    assert kc.by_name("mcp-paperless") == paperless
    note = "note: client mcp-paperless is not Flow's (papaia.owner is not flow); not changed"
    assert any(line.startswith(note) for line in lines), lines
    created = kc.by_name("provider-sql")
    assert created["attributes"]["papaia.owner"] == "flow"
    assert created["bearerOnly"] is True
    # A resource client Flow created is brought back into shape.
    created["bearerOnly"] = False
    lines = []
    assert setup(kc, desired, dry_run=False, out=lines.append) == 1
    assert any(line.startswith("update client provider-sql: bearerOnly") for line in lines)
    assert kc.by_name("provider-sql")["bearerOnly"] is True
    assert kc.by_name("mcp-paperless") == paperless


@pytest.mark.parametrize(
    ("extra", "message"),
    [
        # A service identity or the directory client never names a client of
        # another module: the setup would replace its key (FLO-34-A3).
        ('[[identities]]\nclient_id = "papaia-studio"\njwks = "{x}"\n', "not a Flow client"),
        ('[[identities]]\nclient_id = "librechat"\njwks = "{x}"\n', "not a Flow client"),
        ('[[identities]]\nclient_id = "flow"\njwks = "{x}"\n', "name of the Flow clients"),
        ('[[identities]]\nclient_id = "flow-engine"\njwks = "{x}"\n', "name of the Flow clients"),
        ('[directory]\nclient_id = "papaia-manager"\njwks = "{x}"\n', "not a Flow client"),
        ('[directory]\nclient_id = "flow"\njwks = "{x}"\n', "name of the Flow clients"),
        ('[[identities]]\nclient_id = 7\njwks = "{x}"\n', "client_id"),
        # Unknown keys are refused, not ignored.
        ('[[identities]]\nclient_id = "svc-flow-c"\njwks = "{x}"\nscopes = []\n', "unknown keys"),
        ('[directory]\njwks = "{x}"\nroles = ["manage-users"]\n', "unknown keys"),
    ],
)
def test_identities_and_the_directory_name_only_flow_clients(
    tmp_path: Path, extra: str, message: str
) -> None:
    names = {n: _jwks(tmp_path, n) for n in ("engine", "a", "b", "x")}
    (tmp_path / "idp.toml").write_text(CONFIG.format(**names) + extra.format(x=names["x"]))
    with pytest.raises(ConfigError, match=message):
        load(tmp_path / "idp.toml", tmp_path)


def test_a_client_another_module_owns_is_not_changed(desired: Desired) -> None:
    """FLO-34-A3: a name of Flow's form does not make a client Flow's when
    another module owns it (``papaia.owner``); it is reported, never changed."""
    kc = FakeKeycloak()
    taken = {
        "id": "x",
        "clientId": "svc-flow-a",
        "publicClient": True,
        "standardFlowEnabled": True,
        "attributes": {"papaia.owner": "studio", "jwks.string": "{}"},
    }
    kc.clients.append(copy.deepcopy(taken))
    kc.clients.append({"id": "y", "clientId": "flow-dev-y", "attributes": {"papaia.owner": "me"}})
    lines = _ok_or_notes(kc, desired)
    decide = kc.scope("flow:approval.decide")["id"]
    kc.assigned[("y", "optional")] = [decide]
    lines = _ok_or_notes(kc, desired)
    assert kc.by_name("svc-flow-a") == taken
    assert not kc.assigned.get(("x", "optional"))
    assert "x" not in kc.users
    assert kc.assigned[("y", "optional")] == [decide]
    for note in (
        "note: client svc-flow-a belongs to studio (papaia.owner); not changed",
        "note: client flow-dev-y holds flow:approval.decide (optional); not changed",
    ):
        assert any(line.startswith(note) for line in lines), lines
    assert not any("svc-flow-a" in line and not line.startswith("note:") for line in lines)


def _ok_or_notes(kc: FakeKeycloak, desired: Desired) -> list[str]:
    lines: list[str] = []
    assert setup(kc, desired, dry_run=False, out=lines.append) == 1, lines
    return lines


def test_a_resource_scope_flow_did_not_create_is_not_changed(desired: Desired) -> None:
    """FLO-34-A1/A3: an audience mapper on another module's scope would give
    every client holding it a further audience; such a scope is reported."""
    kc = FakeKeycloak()
    kc.scopes.append({"id": "s-ps", "name": "provider-sql", "protocolMappers": []})
    before = copy.deepcopy(kc.scope("provider-sql"))
    lines = _ok_or_notes(kc, desired)
    assert kc.scope("provider-sql") == before
    note = "note: client scope provider-sql is not Flow's (papaia.owner is not flow); not changed"
    assert any(line.startswith(note) for line in lines), lines
    assert "provider-sql" not in kc.scope_names("flow-engine", "optional")
    assert "provider-sql" not in kc.scope_names("svc-flow-a", "optional")
    # A scope Flow created carries the owner and is kept in shape.
    fresh = FakeKeycloak()
    _ok(fresh, desired)
    assert fresh.scope("provider-sql")["attributes"]["papaia.owner"] == "flow"
    fresh.scope("provider-sql")["protocolMappers"] = []
    lines = _ok(fresh, desired)
    assert "add audience mapper provider-sql to client scope provider-sql" in lines


def test_the_upgrade_drops_the_old_key_of_flow(desired: Desired) -> None:
    """ADR 0129: ``flow`` is bearer-only and keeps no key of an earlier setup."""
    kc = FakeKeycloak()
    flow = kc.by_name("flow")
    flow["clientAuthenticatorType"] = "client-jwt"
    flow["attributes"].update(
        {
            "use.jwks.string": "true",
            "jwks.string": json.dumps({"keys": [{"kty": "EC", "kid": "old"}]}),
            "use.jwks.url": "true",
            "jwks.url": "https://keys.example/flow",
        }
    )
    lines = _ok(kc, desired)
    attributes = kc.by_name("flow")["attributes"]
    assert "jwks.string" not in attributes
    assert "jwks.url" not in attributes
    assert attributes["use.jwks.string"] == "false"
    assert attributes["use.jwks.url"] == "false"
    assert attributes["keep"] == "me"
    assert any(line.startswith("update client flow:") and "jwks.string" in line for line in lines)
    # The key is gone for good: a second run plans nothing (FLO-34-A4, PLT-16-A3).
    again: list[str] = []
    assert setup(kc, desired, dry_run=True, out=again.append) == 0
    assert again == ["realm in the desired state"]


def test_the_engine_client_takes_the_grant_callback_of_the_installation(tmp_path: Path) -> None:
    """FLO-29, PLT-58 (ADR 0139): the grant page signs the person in at
    flow-engine with the code flow and PKCE; exactly its callback is allowed.
    The silent sign-in of a test run comes back at its own callback (FLO-44-A1,
    ADR 0179), so the standalone realm needs no address by hand either."""
    kc = FakeKeycloak()
    desired = _console_desired(tmp_path)
    _ok(kc, desired)
    engine = kc.by_name("flow-engine")
    assert engine["standardFlowEnabled"] is True
    assert engine["redirectUris"] == [
        CONSOLE_URL + "/auth/delegation/callback",
        CONSOLE_URL + "/auth/test-run/callback",
    ]
    assert engine["attributes"]["pkce.code.challenge.method"] == "S256"
    assert engine["publicClient"] is False
    assert engine["implicitFlowEnabled"] is False
    assert engine["directAccessGrantsEnabled"] is False
    assert engine["serviceAccountsEnabled"] is False
    assert "offline_access" in kc.scope_names("flow-engine", "optional")
    writes = kc.writes
    _ok(kc, desired)
    assert kc.writes == writes


def test_without_an_address_the_engine_signs_nobody_in(desired: Desired) -> None:
    kc = FakeKeycloak()
    _ok(kc, desired)
    engine = kc.by_name("flow-engine")
    assert engine["standardFlowEnabled"] is False
    assert not engine.get("redirectUris")
