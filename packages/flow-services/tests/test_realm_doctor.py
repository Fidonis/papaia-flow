"""flow-doctor realm checks against a fake admin API (T-14, T-17; ISB-P01, PLT-16; ADR 0056)."""

from __future__ import annotations

import copy
import json
from typing import Any

import pytest
from cryptography.hazmat.primitives.asymmetric import ec

from papaia_flow_contract.context import ContextAssertions
from papaia_flow_services.exchange import TOKEN_EXCHANGE
from papaia_flow_services.realm_doctor import check_decision_scope, check_realm

BASE = "/admin/realms/r"


def _jwks(kid: str, key: ec.EllipticCurvePrivateKey | None = None) -> str:
    key = key or ec.generate_private_key(ec.SECP256R1())
    return json.dumps(ContextAssertions(key, kid, "", "").jwks())


FLOW_JWKS = _jwks("flow-engine-1")
SA_JWKS = _jwks("svc-flow-demo-1")


PERSON_MAPPER = {
    "name": "person_id",
    "protocolMapper": "oidc-usermodel-property-mapper",
    "config": {"user.attribute": "id", "claim.name": "person_id"},
}


def good() -> dict[str, Any]:
    return {
        "/admin/serverinfo": {
            "features": [
                {"name": "TOKEN_EXCHANGE", "enabled": False},
                {"name": "TOKEN_EXCHANGE_STANDARD_V2", "enabled": True},
            ]
        },
        f"{BASE}/clients": [
            {"id": "rm", "clientId": "realm-management"},
            # ISB-P01, RE-01: the API is only an audience, the engine exchanges.
            {"id": "f", "clientId": "flow", "bearerOnly": True, "attributes": {}},
            {
                "id": "e",
                "clientId": "flow-engine",
                "clientAuthenticatorType": "client-jwt",
                "fullScopeAllowed": False,
                "attributes": {
                    "standard.token.exchange.enabled": "true",
                    "use.jwks.string": "true",
                    "jwks.string": FLOW_JWKS,
                },
            },
            {
                "id": "sa",
                "clientId": "svc-flow-demo",
                "serviceAccountsEnabled": True,
                "fullScopeAllowed": False,
                "clientAuthenticatorType": "client-jwt",
                "attributes": {"use.jwks.string": "true", "jwks.string": SA_JWKS},
            },
            {"id": "x", "clientId": "unrelated", "serviceAccountsEnabled": True},
        ],
        # Policies of other owners with a condition on named clients stay (PLT-16).
        f"{BASE}/client-policies/profiles": {
            "profiles": [{"name": "p", "executors": [{"executor": "reject-request"}]}]
        },
        f"{BASE}/client-policies/policies": {
            "policies": [
                {
                    "name": "p",
                    "enabled": True,
                    "conditions": [
                        {
                            "condition": "grant-type",
                            "configuration": {"grant_types": [TOKEN_EXCHANGE]},
                        },
                        {
                            "condition": "client-attributes",
                            "configuration": {
                                "attributes": '[{"key":"papaia.owner","value":"studio"}]'
                            },
                        },
                    ],
                    "profiles": ["p"],
                }
            ]
        },
        f"{BASE}/clients/sa/service-account-user": {"id": "u-sa"},
        f"{BASE}/clients/x/service-account-user": {"id": "u-x"},
        f"{BASE}/users/u-sa/role-mappings/realm/composite": [{"name": "flow-service-identity"}],
        f"{BASE}/users/u-x/role-mappings/realm/composite": [{"name": "admin"}],
        f"{BASE}/users/u-sa/role-mappings/clients/rm/composite": [],
        f"{BASE}/users/u-x/role-mappings/clients/rm/composite": [{"name": "impersonation"}],
        f"{BASE}/client-scopes": [
            {"id": "s-profile", "name": "profile", "protocolMappers": []},
            {"id": "s-person", "name": "person-id", "protocolMappers": [PERSON_MAPPER]},
        ],
    }


def run(api: dict[str, Any]) -> list[str]:
    def get(path: str) -> Any:
        return api[path]

    return check_realm(get, "r") + check_decision_scope(get, "r")


def test_dev_realm_shape_passes_and_unrelated_clients_are_ignored() -> None:
    assert run(good()) == []


def _client(api: dict[str, Any], client_id: str) -> dict[str, Any]:
    found: dict[str, Any] = next(c for c in api[f"{BASE}/clients"] if c["clientId"] == client_id)
    return found


def _legacy(api: dict[str, Any]) -> None:
    api["/admin/serverinfo"]["features"][0]["enabled"] = True


def _no_v2(api: dict[str, Any]) -> None:
    api["/admin/serverinfo"]["features"][1]["enabled"] = False


def _secret(api: dict[str, Any]) -> None:
    _client(api, "flow-engine")["clientAuthenticatorType"] = "client-secret"


def _full_scope(api: dict[str, Any]) -> None:
    _client(api, "flow-engine")["fullScopeAllowed"] = True


def _engine_without_exchange(api: dict[str, Any]) -> None:
    _client(api, "flow-engine")["attributes"]["standard.token.exchange.enabled"] = "false"


def _api_exchanges(api: dict[str, Any]) -> None:
    # The former shape: flow was audience and exchanging client at once.
    _client(api, "flow")["attributes"]["standard.token.exchange.enabled"] = "true"


def _api_signs_in(api: dict[str, Any]) -> None:
    _client(api, "flow")["bearerOnly"] = False


def _engine_is_an_audience(api: dict[str, Any]) -> None:
    api[f"{BASE}/client-scopes"].append(
        {
            "id": "s-e",
            "name": "aud-flow-engine",
            "protocolMappers": [
                {
                    "protocolMapper": "oidc-audience-mapper",
                    "config": {"included.custom.audience": "flow-engine"},
                }
            ],
        }
    )


def _console_audience_mapper(api: dict[str, Any]) -> None:
    _client(api, "unrelated")["protocolMappers"] = [
        {
            "protocolMapper": "oidc-audience-mapper",
            "config": {"included.client.audience": "flow-console"},
        }
    ]


def _grant_type_only(api: dict[str, Any]) -> None:
    # PLT-16-A1: a policy bound only to the grant type reaches every client.
    policy = api[f"{BASE}/client-policies/policies"]["policies"][0]
    policy["conditions"] = policy["conditions"][:1]


def _grant_type_and_any_client(api: dict[str, Any]) -> None:
    # PLT-16-A1: any-client limits nothing; the policy still reaches every client.
    policy = api[f"{BASE}/client-policies/policies"]["policies"][0]
    policy["conditions"] = [policy["conditions"][0], {"condition": "any-client"}]


def _grant_type_and_access_type(api: dict[str, Any]) -> None:
    # Every confidential client of every module is no named set of clients.
    policy = api[f"{BASE}/client-policies/policies"]["policies"][0]
    policy["conditions"] = [
        policy["conditions"][0],
        {"condition": "client-access-type", "configuration": {"type": ["confidential"]}},
    ]


def _downscope_profile(api: dict[str, Any]) -> None:
    # MN-03: the executor breaks scope=aud-<a>; the former flow-downscope.
    api[f"{BASE}/client-policies/profiles"]["profiles"].append(
        {
            "name": "flow-downscope",
            "executors": [{"executor": "downscope-assertion-grant-enforcer"}],
        }
    )


def _impersonation(api: dict[str, Any]) -> None:
    api[f"{BASE}/users/u-sa/role-mappings/clients/rm/composite"] = [{"name": "impersonation"}]


def _admin_role(api: dict[str, Any]) -> None:
    api[f"{BASE}/users/u-sa/role-mappings/realm/composite"].append({"name": "flow-breakglass"})


def _manage(api: dict[str, Any]) -> None:
    api[f"{BASE}/users/u-sa/role-mappings/clients/rm/composite"] = [{"name": "manage-users"}]


def _identity_full_scope(api: dict[str, Any]) -> None:
    _client(api, "svc-flow-demo")["fullScopeAllowed"] = True


def _identity_secret(api: dict[str, Any]) -> None:
    _client(api, "svc-flow-demo")["clientAuthenticatorType"] = "client-secret"


def _shares_flow_key(api: dict[str, Any]) -> None:
    # Same public key under another kid is still the same credential.
    flow = json.loads(FLOW_JWKS)
    flow["keys"][0]["kid"] = "other"
    _client(api, "svc-flow-demo")["attributes"]["jwks.string"] = json.dumps(flow)


def _no_jwks(api: dict[str, Any]) -> None:
    _client(api, "svc-flow-demo")["attributes"] = {}


def _no_person_id(api: dict[str, Any]) -> None:
    api[f"{BASE}/client-scopes"][1]["protocolMappers"] = []


def _person_id_from_attribute(api: dict[str, Any]) -> None:
    """A user attribute can be edited; only the Keycloak user id cannot."""
    _client(api, "flow")["protocolMappers"] = [
        {
            "name": "person_id",
            "protocolMapper": "oidc-usermodel-attribute-mapper",
            "config": {"user.attribute": "person_id", "claim.name": "person_id"},
        }
    ]


def _person_id_from_username(api: dict[str, Any]) -> None:
    api[f"{BASE}/client-scopes"][1]["protocolMappers"][0]["config"]["user.attribute"] = "username"


def _console(api: dict[str, Any], *optional: str) -> None:
    api[f"{BASE}/clients"].append({"id": "c", "clientId": "flow-console"})
    api[f"{BASE}/clients/c/optional-client-scopes"] = [{"name": name} for name in optional]
    api[f"{BASE}/clients/c/default-client-scopes"] = [{"name": "profile"}]


def _console_without_the_decision_scope(api: dict[str, Any]) -> None:
    _console(api, "offline_access")
    api[f"{BASE}/client-scopes"].append({"id": "s-d", "name": "flow:approval.decide"})


def _no_decision_scope_in_the_realm(api: dict[str, Any]) -> None:
    _console(api, "flow:approval.decide")


def test_a_console_that_may_ask_for_the_decision_scope_passes() -> None:
    api = copy.deepcopy(good())
    _console(api, "flow:approval.decide")
    api[f"{BASE}/client-scopes"].append({"id": "s-d", "name": "flow:approval.decide"})
    assert run(api) == []


def _api_keeps_a_key(api: dict[str, Any]) -> None:
    attributes = _client(api, "flow")["attributes"]
    attributes.update({"use.jwks.string": "true", "jwks.string": _jwks("old-1")})


@pytest.mark.parametrize(
    ("change", "expected"),
    [
        (_api_keeps_a_key, "client flow holds a key"),
        (_no_person_id, "no mapper puts the Keycloak user id into person_id"),
        (_person_id_from_attribute, "client flow fills person_id from oidc-usermodel-attribute"),
        (_person_id_from_username, "client scope person-id fills person_id from"),
        (_legacy, "legacy token exchange"),
        (_no_v2, "Standard Token Exchange V2 is disabled"),
        (_secret, "client flow-engine does not use private_key_jwt"),
        (_full_scope, "client flow-engine has fullScopeAllowed"),
        (_engine_without_exchange, "client flow-engine has no standard token exchange"),
        (_api_exchanges, "client flow must be bearer-only without token exchange"),
        (_api_signs_in, "client flow must be bearer-only without token exchange"),
        (_engine_is_an_audience, "client scope aud-flow-engine makes flow-engine an audience"),
        (_console_audience_mapper, "client unrelated makes flow-console an audience"),
        (_grant_type_only, "client policy p is not limited to named clients or scopes"),
        (_grant_type_and_any_client, "client policy p is not limited to named clients or scopes"),
        (_grant_type_and_access_type, "client policy p is not limited to named clients"),
        (_downscope_profile, "client profile flow-downscope uses downscope-assertion-grant"),
        (_impersonation, "svc-flow-demo holds the impersonation role"),
        (_admin_role, "['flow-breakglass']"),
        (_manage, "realm-management/manage-users"),
        (_identity_full_scope, "service identity svc-flow-demo has fullScopeAllowed"),
        (_identity_secret, "client svc-flow-demo does not use private_key_jwt"),
        (_shares_flow_key, "clients flow-engine, svc-flow-demo share a credential"),
        (_no_jwks, "client svc-flow-demo has no registered key"),
        (
            _console_without_the_decision_scope,
            "client flow-console may not ask for the scope flow:approval.decide",
        ),
        (_no_decision_scope_in_the_realm, "the realm has no client scope flow:approval.decide"),
    ],
)
def test_each_deviation_is_an_error(change: Any, expected: str) -> None:
    api = copy.deepcopy(good())
    change(api)
    (error,) = run(api)
    assert expected in error


def _with_directory(api: dict[str, Any], realm: list[str], managed: list[str]) -> None:
    api[f"{BASE}/clients"].append(
        {
            "id": "d",
            "clientId": "flow-directory",
            "serviceAccountsEnabled": True,
            "fullScopeAllowed": False,
            "clientAuthenticatorType": "client-jwt",
            "attributes": {"use.jwks.string": "true", "jwks.string": _jwks("dir-1")},
        }
    )
    api[f"{BASE}/clients/d/service-account-user"] = {"id": "u-d"}
    api[f"{BASE}/users/u-d/role-mappings/realm/composite"] = [{"name": r} for r in realm]
    api[f"{BASE}/users/u-d/role-mappings/clients/rm/composite"] = [{"name": r} for r in managed]


def test_directory_client_may_only_read_users() -> None:
    api = good()
    _with_directory(api, [], ["view-users", "query-users", "query-groups"])
    assert run(api) == []
    api = good()
    _with_directory(api, [], ["view-users", "manage-users"])
    assert any("more than reading users" in e for e in run(api))
    api = good()
    _with_directory(api, ["flow-service-identity"], ["view-users"])
    assert any("must not be a service identity" in e for e in run(api))


def test_directory_client_without_the_admin_api_audience_is_an_error() -> None:
    """A realm that defines kc-admin-api: without it the administration API
    answers 401 and the directory never fills."""
    api = good()
    _with_directory(api, [], ["view-users"])
    api[f"{BASE}/client-scopes"].append({"id": "s-admin", "name": "kc-admin-api"})
    api[f"{BASE}/clients/d/default-client-scopes"] = [{"id": "s-profile", "name": "profile"}]
    (error,) = run(api)
    assert "flow-directory" in error
    assert "kc-admin-api" in error
    api[f"{BASE}/clients/d/default-client-scopes"].append({"id": "s-admin", "name": "kc-admin-api"})
    assert run(api) == []


@pytest.mark.parametrize("client", ["flow", "flow-engine"])
def test_missing_flow_client(client: str) -> None:
    api = good()
    api[f"{BASE}/clients"] = [c for c in api[f"{BASE}/clients"] if c["clientId"] != client]
    assert run(api) == [f"client {client} is missing"]


def test_two_service_identities_with_one_key_are_an_error() -> None:
    api = good()
    api[f"{BASE}/clients"].append(
        {
            "id": "sb",
            "clientId": "svc-flow-other",
            "serviceAccountsEnabled": True,
            "fullScopeAllowed": False,
            "clientAuthenticatorType": "client-jwt",
            "attributes": {"use.jwks.string": "true", "jwks.string": SA_JWKS},
        }
    )
    api[f"{BASE}/clients/sb/service-account-user"] = {"id": "u-sb"}
    api[f"{BASE}/users/u-sb/role-mappings/realm/composite"] = [{"name": "flow-service-identity"}]
    api[f"{BASE}/users/u-sb/role-mappings/clients/rm/composite"] = []
    assert run(api) == ["clients svc-flow-demo, svc-flow-other share a credential (ADR 0057)"]


def test_shared_key_url_is_a_shared_credential() -> None:
    api = good()
    for name in ("flow-engine", "svc-flow-demo"):
        _client(api, name)["attributes"] = {
            **_client(api, name)["attributes"],
            "use.jwks.string": "false",
            "use.jwks.url": "true",
            "jwks.url": "https://keys.example/jwks.json",
        }
    assert run(api) == ["clients flow-engine, svc-flow-demo share a credential (ADR 0057)"]
