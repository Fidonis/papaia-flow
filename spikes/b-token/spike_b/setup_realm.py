"""Create the spike realm through the Keycloak admin REST API and export it.

Realm `flow-spike` (Keycloak defaults for token lifetimes, i.e. the "standard
lifetimes" of SE-39 d):

* `librechat`: stand-in for the chat client that hands the person's access
  token to Flow (R5). Its tokens carry `aud=flow` and, on request, the optional
  scopes `target-a`, `target-b` (each adds that audience). `target-c` is never
  available to it.
* `flow`: confidential, `private_key_jwt`, `fullScopeAllowed=false`, Standard
  Token Exchange V2 enabled, optional scopes `target-a`, `target-b`, `target-c`.
* `flow-svc-r5`: service identity of the R5 workflow (`service` mode),
  client credentials with `private_key_jwt`, marker role
  `flow-service-identity`.
* `other-pool`: a second confidential client with token exchange enabled, used
  for T-29 (a requester that is not in the subject token's audience).
* Client policy `flow-downscope`: executor `downscope-assertion-grant-enforcer`
  for every token-exchange grant in the realm.

Writes `realm-export.json` (partial export without secrets) next to this
package.
"""

from __future__ import annotations

import json
import secrets
import sys
from typing import Any

import httpx

from spike_b.common import KC, KEYS, POOL_SECRETS_FILE, REALM, ROOT, env, jwks

USERS = [f"person{i:02d}" for i in range(1, 11)]


def admin_token(client: httpx.Client) -> str:
    r = client.post(
        f"{KC}/realms/master/protocol/openid-connect/token",
        data={
            "grant_type": "password",
            "client_id": "admin-cli",
            "username": "admin",
            "password": env()["SPIKE_B_KC_ADMIN_PASSWORD"],
        },
    )
    r.raise_for_status()
    return str(r.json()["access_token"])


def ok(r: httpx.Response) -> httpx.Response:
    if r.status_code >= 400:
        print(r.request.method, r.request.url, r.status_code, r.text, file=sys.stderr)
        r.raise_for_status()
    return r


def audience_scope(name: str, audience: str) -> dict[str, Any]:
    return {
        "name": name,
        "protocol": "openid-connect",
        "attributes": {"include.in.token.scope": "true", "display.on.consent.screen": "false"},
        "protocolMappers": [
            {
                "name": f"audience {audience}",
                "protocol": "openid-connect",
                "protocolMapper": "oidc-audience-mapper",
                "config": {
                    "included.custom.audience": audience,
                    "access.token.claim": "true",
                    "id.token.claim": "false",
                },
            }
        ],
    }


def jwt_client(client_id: str, **extra: Any) -> dict[str, Any]:
    return {
        "clientId": client_id,
        "enabled": True,
        "publicClient": False,
        "clientAuthenticatorType": "client-jwt",
        "standardFlowEnabled": False,
        "directAccessGrantsEnabled": False,
        "fullScopeAllowed": False,
        "attributes": {
            "use.jwks.string": "true",
            "jwks.string": json.dumps(jwks(client_id)),
            "token.endpoint.auth.signing.alg": "RS256",
        },
        **extra,
    }


def main() -> int:
    with httpx.Client(timeout=30) as c:
        c.headers["Authorization"] = f"Bearer {admin_token(c)}"
        base = f"{KC}/admin/realms/{REALM}"
        if c.get(base).status_code == 200:
            ok(c.delete(base))
        ok(
            c.post(
                f"{KC}/admin/realms",
                json={
                    "realm": REALM,
                    "enabled": True,
                    "sslRequired": "none",
                    "roles": {
                        "realm": [
                            {"name": "flow-user"},
                            {"name": "flow-service-identity"},
                        ]
                    },
                },
            )
        )
        # Scopes: `flow` audience (default for librechat) and one optional
        # scope per target audience.
        for name, aud in [
            ("flow-audience", "flow"),
            ("target-a", "target-a"),
            ("target-b", "target-b"),
            ("target-c", "target-c"),
        ]:
            ok(c.post(f"{base}/client-scopes", json=audience_scope(name, aud)))
        scopes = {s["name"]: s["id"] for s in ok(c.get(f"{base}/client-scopes")).json()}

        clients = [
            {
                "clientId": "librechat",
                "enabled": True,
                "publicClient": True,
                "standardFlowEnabled": False,
                # Test stand-in only: scripted sign-in of synthetic persons.
                "directAccessGrantsEnabled": True,
                "fullScopeAllowed": True,
            },
            jwt_client(
                "flow",
                attributes={
                    "use.jwks.string": "true",
                    "jwks.string": json.dumps(jwks("flow")),
                    "token.endpoint.auth.signing.alg": "RS256",
                    "standard.token.exchange.enabled": "true",
                },
            ),
            jwt_client("flow-svc-r5", serviceAccountsEnabled=True),
            jwt_client(
                "other-pool",
                attributes={
                    "use.jwks.string": "true",
                    "jwks.string": json.dumps(jwks("other-pool")),
                    "token.endpoint.auth.signing.alg": "RS256",
                    "standard.token.exchange.enabled": "true",
                },
            ),
        ]
        # Resource servers: V2 accepts only client IDs of the realm as audience.
        for target in ("target-a", "target-b", "target-c"):
            clients.append(
                {
                    "clientId": target,
                    "enabled": True,
                    "publicClient": False,
                    "bearerOnly": True,
                    "standardFlowEnabled": False,
                    "directAccessGrantsEnabled": False,
                }
            )
        for cl in clients:
            ok(c.post(f"{base}/clients", json=cl))
        ids = {cl["clientId"]: cl["id"] for cl in ok(c.get(f"{base}/clients")).json()}

        def set_scopes(client: str, default: list[str], optional: list[str]) -> None:
            for kind, names in (("default", default), ("optional", optional)):
                for n in names:
                    ok(c.put(f"{base}/clients/{ids[client]}/{kind}-client-scopes/{scopes[n]}"))

        set_scopes("librechat", ["flow-audience"], ["target-a", "target-b", "offline_access"])
        set_scopes("flow", [], ["target-a", "target-b", "target-c"])
        set_scopes("flow-svc-r5", [], ["target-a", "target-b"])
        set_scopes("other-pool", [], ["target-a", "target-b"])

        # Marker role for the service identity.
        sa = ok(c.get(f"{base}/clients/{ids['flow-svc-r5']}/service-account-user")).json()
        role = ok(c.get(f"{base}/roles/flow-service-identity")).json()
        ok(c.post(f"{base}/users/{sa['id']}/role-mappings/realm", json=[role]))

        # Synthetic persons.
        user_role = ok(c.get(f"{base}/roles/flow-user")).json()
        password = env().get("SPIKE_B_USER_PASSWORD") or secrets.token_hex(16)
        for u in USERS:
            ok(
                c.post(
                    f"{base}/users",
                    json={
                        "username": u,
                        "enabled": True,
                        "email": f"{u}@example.org",
                        "emailVerified": True,
                        "firstName": "Synthetic",
                        "lastName": u,
                        "credentials": [
                            {"type": "password", "value": password, "temporary": False}
                        ],
                    },
                )
            )
            uid = ok(c.get(f"{base}/users", params={"username": u, "exact": "true"})).json()[0][
                "id"
            ]
            ok(c.post(f"{base}/users/{uid}/role-mappings/realm", json=[user_role]))
        KEYS.mkdir(exist_ok=True)
        (KEYS / "user-password").write_text(password)

        # Client policy: downscoping for every token-exchange grant.
        ok(
            c.put(
                f"{base}/client-policies/profiles",
                json={
                    "profiles": [
                        {
                            "name": "flow-downscope",
                            "description": "SE-52: exchanged tokens never exceed the subject token",
                            "executors": [
                                {
                                    "executor": "downscope-assertion-grant-enforcer",
                                    "configuration": {},
                                }
                            ],
                        }
                    ]
                },
            )
        )
        set_policy(c, base, enabled=True)

        # Worker-pool credentials of the control stand-in (not Keycloak).
        POOL_SECRETS_FILE.write_text(
            json.dumps({"exec": secrets.token_hex(16), "fetch": secrets.token_hex(16)})
        )

        export = ok(
            c.post(
                f"{base}/partial-export",
                params={"exportClients": "true", "exportGroupsAndRoles": "true"},
            )
        ).json()
        # Partial export masks secrets; the JWKS are public keys only.
        (ROOT / "realm-export.json").write_text(json.dumps(export, indent=2, sort_keys=True) + "\n")
        info = ok(c.get(base)).json()
        print(
            json.dumps(
                {
                    "accessTokenLifespan": info.get("accessTokenLifespan"),
                    "ssoSessionIdleTimeout": info.get("ssoSessionIdleTimeout"),
                    "ssoSessionMaxLifespan": info.get("ssoSessionMaxLifespan"),
                    "offlineSessionIdleTimeout": info.get("offlineSessionIdleTimeout"),
                }
            )
        )
    return 0


def set_policy(c: httpx.Client, base: str, *, enabled: bool) -> None:
    ok(
        c.put(
            f"{base}/client-policies/policies",
            json={
                "policies": [
                    {
                        "name": "flow-downscope",
                        "enabled": enabled,
                        "conditions": [
                            {
                                "condition": "grant-type",
                                "configuration": {"grant_types": [TOKEN_EXCHANGE_GRANT]},
                            }
                        ],
                        "profiles": ["flow-downscope"],
                    }
                ]
            },
        )
    )


TOKEN_EXCHANGE_GRANT = "urn:ietf:params:oauth:grant-type:token-exchange"


def toggle_policy(enabled: bool) -> None:
    with httpx.Client(timeout=30) as c:
        c.headers["Authorization"] = f"Bearer {admin_token(c)}"
        set_policy(c, f"{KC}/admin/realms/{REALM}", enabled=enabled)


if __name__ == "__main__":
    sys.exit(main())
