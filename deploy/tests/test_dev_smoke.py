"""Smoke test against a running development environment (make dev-up; make dev-smoke).

Pairing level (TS-11): `make test` deselects it, the nightly workflow runs it
against a fresh development stack.
"""

from __future__ import annotations

import base64
import json
import os
import subprocess
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

import pytest

pytestmark = [
    pytest.mark.pairing,
    pytest.mark.skipif(
        os.environ.get("FLOW_DEV_SMOKE") != "1", reason="needs a running dev stack (make dev-smoke)"
    ),
]

DEV = Path(__file__).resolve().parents[1] / "compose" / "dev"


def _env() -> dict[str, str]:
    values = {}
    for line in (DEV / ".env").read_text().splitlines():
        if "=" in line and not line.startswith("#"):
            k, v = line.split("=", 1)
            values[k] = v
    return values


ENV = _env() if (DEV / ".env").exists() else {}
TOKEN_URL = (
    f"http://127.0.0.1:{ENV.get('FLOW_DEV_KC_PORT', '58080')}"
    "/realms/flow-dev/protocol/openid-connect/token"
)


def _post(data: dict[str, str]) -> dict[str, Any]:
    body = urllib.parse.urlencode(data).encode()
    req = urllib.request.Request(TOKEN_URL, data=body, method="POST")  # noqa: S310
    with urllib.request.urlopen(req, timeout=10) as resp:  # noqa: S310
        result: dict[str, Any] = json.load(resp)
        return result


def _claims(token: str) -> dict[str, Any]:
    payload = token.split(".")[1]
    payload += "=" * (-len(payload) % 4)
    result: dict[str, Any] = json.loads(base64.urlsafe_b64decode(payload))
    return result


@pytest.mark.parametrize(
    ("username", "role", "group"),
    [
        ("ulla.user", "flow-user", "/flow/finance"),
        ("anna.author", "flow-author", "/flow/finance"),
        ("rita.reviewer", "flow-reviewer", "/flow/finance"),
        ("otto.operator", "flow-operator", "/flow/operations"),
        ("aude.auditor", "flow-auditor", None),
        ("adam.admin", "flow-admin", "/flow/operations"),
        ("bert.breakglass", "flow-breakglass", None),
        ("dora.dataowner", "flow-reviewer", "/flow/finance"),
    ],
)
def test_synthetic_user_token(username: str, role: str, group: str | None) -> None:
    token = _post(
        {
            "grant_type": "password",
            "client_id": "flow-dev-cli",
            "username": username,
            "password": ENV["FLOW_DEV_USER_PASSWORD"],
            "scope": "openid",
        }
    )["access_token"]
    claims = _claims(token)
    assert role in claims["realm_access"]["roles"]
    # ADR 0069: person_id is the Keycloak user id.
    assert claims["person_id"] == claims["sub"]
    aud = claims["aud"] if isinstance(claims["aud"], list) else [claims["aud"]]
    assert "flow" in aud
    if group:
        assert group in claims["kc_groups"]
    assert claims["exp"] - claims["iat"] <= 300


def test_ci_deployer_service_account() -> None:
    token = _post(
        {
            "grant_type": "client_credentials",
            "client_id": "flow-deployer-ci",
            "client_secret": ENV["FLOW_DEV_CLIENT_SECRET"],
        }
    )["access_token"]
    claims = _claims(token)
    roles = set(claims["realm_access"]["roles"])
    assert "flow-deployer" in roles
    assert not roles & {"flow-reviewer", "flow-admin"}
    # Flow treats a token with client_id and without person_id as a service
    # identity (papaia_flow_services.oidc); the realm must deliver exactly that.
    assert claims.get("client_id") == "flow-deployer-ci"
    assert "person_id" not in claims


def test_wrong_password_is_rejected() -> None:
    with pytest.raises(urllib.error.HTTPError) as err:
        _post(
            {
                "grant_type": "password",
                "client_id": "flow-dev-cli",
                "username": "ulla.user",
                "password": "wrong",
            }
        )
    # RFC 6749 section 5.2: wrong resource-owner credentials are invalid_grant (400).
    assert err.value.code == 400
    assert json.load(err.value)["error"] == "invalid_grant"


def test_flow_db_is_postgres_18() -> None:
    out = subprocess.run(
        [
            "docker",
            "compose",
            "-f",
            str(DEV / "docker-compose.yml"),
            "--env-file",
            str(DEV / ".env"),
            "exec",
            "-T",
            "flow-db",
            "psql",
            "-U",
            "flow_owner",
            "-d",
            "flow",
            "-Atc",
            "show server_version",
        ],
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()
    assert out.startswith("18.")
