"""Way b against a throw-away realm of a real Keycloak (FLO-18-A2, FLO-20-A1).

The realm is made as an operator of way b makes it: the group ``flow-check``
with the three check accounts, ``flow-idp setup`` with the public keys of an
installation. The claims each account's access token carries at the client
``flow-console`` come from the realm (``generate-example-access-token`` of
the admin API: the same mappers and scopes as a sign-in); flow-api gets them
signed by the key of the tests, since the realm's own key is not the one of
the test issuer.

* After ``flow-idp setup`` the token of B names ``/flow-check``: the run of
  the smoke example appears in B's tasks, B decides it, the run completes,
  and A, its author, may not decide it.
* Without the client scope ``flow-groups`` (the state of way b before this
  change) the token names no group, and the tasks of the account are refused
  with ``FLOW-CHECK-GROUP-MISSING``, not answered with an empty list.

Needs ``FLOW_TEST_DSN`` and a Keycloak reached at ``FLOW_TEST_REALM_URL``
(``http://127.0.0.1:PORT``, a throw-away server only: the test creates a realm
of its own and deletes it), with its administrator ``FLOW_TEST_REALM_ADMIN``
and the password in the file ``FLOW_TEST_REALM_ADMIN_PASSWORD_FILE``.
"""

from __future__ import annotations

import base64
import json
import os
import re
import secrets
import uuid
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest
from api_support import api_rig
from cryptography.hazmat.primitives.asymmetric import ec
from engine_support import dsn, run  # noqa: F401 - fixture
from test_check_group_claim import (
    DELEGATED,
    Account,
    active_example,
    b_decides,
    waiting_run,
    way_b,
)
from test_oidc import token

from papaia_flow_services.api import APPROVAL_SCOPE, PREFIX
from papaia_flow_services.idp_setup import GROUPS_SCOPE, HttpApi, load, setup

URL_ENV = "FLOW_TEST_REALM_URL"
ADMIN_ENV = "FLOW_TEST_REALM_ADMIN"
PASSWORD_ENV = "FLOW_TEST_REALM_ADMIN_PASSWORD_FILE"
_LOCAL = re.compile(r"^http://127\.0\.0\.1:[0-9]{1,5}$")
USERS = ("ops-check-1", "ops-check-2", "ops-check-3")
CONFIG = """realm = "{realm}"
engine_client_jwks = "engine-jwks.json"
console_client_jwks = "console-jwks.json"
resources = []
decision_clients = ["flow-console"]
"""


class Realm:
    """A realm of its own at the throw-away server, over the admin API."""

    def __init__(self, base: str, admin: str, password: str) -> None:
        answer = httpx.post(
            f"{base}/realms/master/protocol/openid-connect/token",
            data={
                "grant_type": "password",
                "client_id": "admin-cli",
                "username": admin,
                "password": password,
            },
            timeout=30,
        )
        answer.raise_for_status()
        self.base = base
        self.token = str(answer.json()["access_token"])
        self.name = "flow-check-" + secrets.token_hex(4)
        self.http = httpx.Client(
            base_url=f"{base}/admin/realms",
            headers={"Authorization": f"Bearer {self.token}"},
            timeout=30,
        )

    def call(self, method: str, path: str, body: Any = None) -> Any:
        answer = self.http.request(method, f"/{self.name}{path}" if path else "", json=body)
        answer.raise_for_status()
        return answer.json() if answer.content else None

    def create(self) -> None:
        self.http.post("", json={"realm": self.name, "enabled": True}).raise_for_status()
        self.call("POST", "/groups", {"name": "flow-check"})
        for user in USERS:
            self.call(
                "POST",
                "/users",
                {
                    "username": user,
                    "enabled": True,
                    "groups": ["/flow-check"],
                    "credentials": [
                        {"type": "password", "value": secrets.token_urlsafe(24), "temporary": False}
                    ],
                },
            )

    def client_id(self, client: str) -> str:
        (found,) = self.call("GET", f"/clients?clientId={client}")
        return str(found["id"])

    def account(self, user: str) -> Account:
        (found,) = self.call("GET", f"/users?username={user}&exact=true")
        return user, str(found["id"])

    def claims(self, account: Account) -> dict[str, Any]:
        """The claims of the account's access token at ``flow-console``."""
        query = httpx.QueryParams({"scope": "openid", "userId": account[1]})
        return dict(
            self.call(
                "GET",
                f"/clients/{self.client_id('flow-console')}/evaluate-scopes/"
                f"generate-example-access-token?{query}",
            )
        )

    def drop_groups_scope(self) -> None:
        """Way b as it was: flow-console without the scope ``flow-groups``."""
        client = self.client_id("flow-console")
        scopes = self.call("GET", f"/clients/{client}/default-client-scopes")
        (scope,) = [s for s in scopes if s["name"] == GROUPS_SCOPE]
        self.call("DELETE", f"/clients/{client}/default-client-scopes/{scope['id']}")

    def delete(self) -> None:
        try:
            self.http.delete(f"/{self.name}").raise_for_status()
        finally:
            self.http.close()


def _jwks(path: Path, kid: str) -> None:
    numbers = ec.generate_private_key(ec.SECP256R1()).public_key().public_numbers()

    def b64(value: int) -> str:
        return base64.urlsafe_b64encode(value.to_bytes(32, "big")).rstrip(b"=").decode()

    path.write_text(
        json.dumps(
            {
                "keys": [
                    {
                        "kty": "EC",
                        "crv": "P-256",
                        "kid": kid,
                        "alg": "ES256",
                        "use": "sig",
                        "x": b64(numbers.x),
                        "y": b64(numbers.y),
                    }
                ]
            }
        )
    )


@pytest.fixture
def realm(tmp_path: Path) -> Iterator[Realm]:
    base = os.environ.get(URL_ENV, "")
    if not base:
        pytest.skip(f"needs {URL_ENV} (a throw-away Keycloak)")
    if not _LOCAL.match(base):
        pytest.fail(f"{URL_ENV} must be http://127.0.0.1:PORT of a throw-away server")
    password = Path(os.environ[PASSWORD_ENV]).read_text().strip()
    found = Realm(base, os.environ[ADMIN_ENV], password)
    found.create()
    try:
        _jwks(tmp_path / "engine-jwks.json", "engine-1")
        _jwks(tmp_path / "console-jwks.json", "console-1")
        (tmp_path / "idp.toml").write_text(CONFIG.format(realm=found.name))
        desired = load(tmp_path / "idp.toml", tmp_path, console_url="https://flow.example.test")
        lines: list[str] = []
        api = HttpApi(base, found.token)
        try:
            assert setup(api, desired, dry_run=False, out=lines.append) == 0, lines
        finally:
            api.client.close()
        yield found
    finally:
        found.delete()


def _issue(realm: Realm) -> Any:
    """Headers with the realm's claims of an account, signed for the test issuer."""
    taken = ("sub", "preferred_username", "person_id", "kc_groups", "realm_access")

    def issue(account: Account, *, decide: bool = False) -> dict[str, str]:
        claims = {k: v for k, v in realm.claims(account).items() if k in taken}
        claims.setdefault("realm_access", {"roles": []})
        claims.setdefault("kc_groups", None)
        if decide:
            claims |= {"scope": f"openid {APPROVAL_SCOPE}", "azp": "flow-console"}
        return {
            "Authorization": "Bearer " + token(**claims),
            "Idempotency-Key": str(uuid.uuid4()),
        }

    return issue


def test_after_flow_idp_setup_b_receives_and_decides_the_task_of_the_example(
    dsn: str,  # noqa: F811
    realm: Realm,
) -> None:
    a, b, c = (realm.account(u) for u in USERS)
    assert realm.claims(b).get("kc_groups") == ["/flow-check"]
    issue = _issue(realm)

    async def body() -> None:
        async with api_rig(dsn, DELEGATED) as r:
            way_b(r)
            await active_example(r, issue, a, b, c)
            run_id = await waiting_run(r, issue, a)
            await b_decides(r, run_id, issue, a, b)

    run(body())


def test_without_the_group_scope_the_token_names_no_group_and_is_refused(
    dsn: str,  # noqa: F811
    realm: Realm,
) -> None:
    realm.drop_groups_scope()
    b = realm.account(USERS[1])
    assert "kc_groups" not in realm.claims(b)
    issue = _issue(realm)

    async def body() -> None:
        async with api_rig(dsn, DELEGATED) as r:
            way_b(r)
            listed = await r.http.get(PREFIX + "/me/tasks", headers=issue(b))
            assert listed.status_code == 403, listed.text  # noqa: PLR2004
            assert listed.json()["code"] == "FLOW-CHECK-GROUP-MISSING"

    run(body())
