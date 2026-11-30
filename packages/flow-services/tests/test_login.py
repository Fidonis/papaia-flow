"""``flow login``: password grant of the dev client, token store, renewal."""

from __future__ import annotations

import io
import json
import stat
from pathlib import Path
from urllib.parse import parse_qs

import httpx
import pytest

from papaia_flow_services import cli, login

ISSUER = "http://idp.test/realms/flow-dev"


TOKEN_PATH = "/realms/flow-dev/protocol/openid-connect/token"  # noqa: S105 - a path
DISCOVERY = {
    "issuer": ISSUER,
    "token_endpoint": "http://idp.test" + TOKEN_PATH,
    "jwks_uri": ISSUER + "/protocol/openid-connect/certs",
}


def idp(
    calls: list[dict[str, list[str]]], status: int = 200, discovered: list[str] | None = None
) -> httpx.Client:
    def handle(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/realms/flow-dev/.well-known/openid-configuration":
            if discovered is not None:
                discovered.append(str(request.url))
            return httpx.Response(200, json=DISCOVERY)
        assert request.url.path == TOKEN_PATH
        form = parse_qs(request.content.decode())
        calls.append(form)
        if status != httpx.codes.OK:
            return httpx.Response(status, json={"error": "invalid_grant"})
        n = len(calls)
        return httpx.Response(
            200,
            json={
                "access_token": f"a{n}",
                "refresh_token": f"r{n}",
                "expires_in": 300,
                "refresh_expires_in": 1800,
            },
        )

    return httpx.Client(transport=httpx.MockTransport(handle))


def test_password_login_and_store_with_private_mode(tmp_path: Path) -> None:
    calls: list[dict[str, list[str]]] = []
    tokens = login.password_login(idp(calls), "ulla.user", "pw", issuer=ISSUER, now=1000.0)
    assert calls[0]["grant_type"] == ["password"]
    assert calls[0]["client_id"] == [login.DEV_CLIENT]
    assert (tokens.access_token, tokens.expires_at, tokens.refresh_expires_at) == (
        "a1",
        1300.0,
        2800.0,
    )
    path = login.save(tokens, tmp_path / "cfg")
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert login.load(tmp_path / "cfg") == tokens


def test_access_token_is_renewed_when_expired(tmp_path: Path) -> None:
    calls: list[dict[str, list[str]]] = []
    http = idp(calls)
    login.save(login.password_login(http, "u", "pw", issuer=ISSUER, now=0.0), tmp_path)
    assert login.access_token(tmp_path, http, now=100.0) == "a1"
    assert login.access_token(tmp_path, http, now=290.0) == "a2"  # inside the margin
    assert calls[1]["grant_type"] == ["refresh_token"]
    assert calls[1]["refresh_token"] == ["r1"]
    assert json.loads((tmp_path / "token.json").read_text())["access_token"] == "a2"


def test_expired_session_and_missing_login_are_reported(tmp_path: Path) -> None:
    calls: list[dict[str, list[str]]] = []
    http = idp(calls)
    with pytest.raises(login.LoginError, match="not signed in"):
        login.access_token(tmp_path, http)
    login.save(login.password_login(http, "u", "pw", issuer=ISSUER, now=0.0), tmp_path)
    with pytest.raises(login.LoginError, match="expired"):
        login.access_token(tmp_path, http, now=5000.0)


def test_refused_login_names_the_reason() -> None:
    with pytest.raises(login.LoginError, match="invalid_grant"):
        login.password_login(idp([], status=401), "u", "bad", issuer=ISSUER)


def test_offline_refresh_token_has_no_expiry(tmp_path: Path) -> None:
    def handle(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/.well-known/openid-configuration"):
            return httpx.Response(200, json=DISCOVERY)
        return httpx.Response(
            200,
            json={
                "access_token": "a",
                "refresh_token": "r",
                "expires_in": 60,
                "refresh_expires_in": 0,
            },
        )

    http = httpx.Client(transport=httpx.MockTransport(handle))
    tokens = login.password_login(http, "u", "pw", issuer=ISSUER, now=0.0)
    assert tokens.refresh_expires_at == 0.0
    login.save(tokens, tmp_path)
    assert login.access_token(tmp_path, http, now=10_000.0) == "a"


def test_config_dir_order() -> None:
    assert login.config_dir({"FLOW_CONFIG_DIR": "/x"}) == Path("/x")
    assert login.config_dir({"XDG_CONFIG_HOME": "/c", "HOME": "/h"}) == Path("/c/papaia-flow")
    assert login.config_dir({"HOME": "/h"}) == Path("/h/.config/papaia-flow")


def test_logout_and_cli_without_login(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FLOW_CONFIG_DIR", str(tmp_path))
    monkeypatch.delenv("FLOW_TOKEN", raising=False)
    out, err = io.StringIO(), io.StringIO()
    assert cli.main(["logout"], out=out, err=err) == cli.OK
    assert out.getvalue() == "not signed in\n"
    status = cli.main(["--api", "https://127.0.0.1:9", "run", "list"], out=out, err=err)
    assert status == cli.USAGE
    assert "flow login" in err.getvalue()
    login.save(login.Tokens(ISSUER, "c", "a", "r", 1e12, 0.0), tmp_path)
    assert cli.main(["logout"], out=out, err=err) == cli.OK
    assert not (tmp_path / "token.json").exists()


def test_login_command_stores_the_token(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FLOW_CONFIG_DIR", str(tmp_path))
    monkeypatch.setenv("FLOW_PASSWORD", "pw")
    calls: list[dict[str, list[str]]] = []
    client = idp(calls)
    monkeypatch.setattr(httpx, "Client", lambda *_, **__: client)
    out = io.StringIO()
    status = cli.main(["login", "--user", "ulla.user", "--issuer", ISSUER], out=out)
    assert status == cli.OK, out.getvalue()
    assert "signed in as ulla.user" in out.getvalue()
    assert calls[0]["username"] == ["ulla.user"]
    assert login.load(tmp_path) is not None


def test_login_discovers_the_token_endpoint_of_the_issuer(tmp_path: Path) -> None:
    # ADR 0109: no token path of one IdP product is built into the client.
    discovered: list[str] = []
    calls: list[dict[str, list[str]]] = []
    http = idp(calls, discovered=discovered)
    tokens = login.password_login(http, "u", "pw", issuer=ISSUER, now=0.0)
    assert discovered == [ISSUER + "/.well-known/openid-configuration"]
    assert tokens.token_url == DISCOVERY["token_endpoint"]
    login.save(tokens, tmp_path)
    assert login.access_token(tmp_path, http, now=290.0) == "a2"
    assert len(discovered) == 1  # the refresh uses the stored endpoint


def test_explicit_token_endpoint_wins(tmp_path: Path) -> None:
    discovered: list[str] = []
    calls: list[dict[str, list[str]]] = []
    http = idp(calls, discovered=discovered)
    url = "http://idp.test" + TOKEN_PATH
    tokens = login.password_login(http, "u", "pw", issuer=ISSUER, token_url=url, now=0.0)
    assert discovered == []
    assert tokens.token_url == url


def test_a_token_file_without_endpoint_discovers_on_refresh(tmp_path: Path) -> None:
    # Token files written before discovery have no endpoint.
    discovered: list[str] = []
    calls: list[dict[str, list[str]]] = []
    http = idp(calls, discovered=discovered)
    (tmp_path / "token.json").write_text(
        json.dumps(
            {
                "issuer": ISSUER,
                "client_id": "c",
                "access_token": "old",
                "refresh_token": "r0",
                "expires_at": 0.0,
                "refresh_expires_at": 0.0,
            }
        )
    )
    assert login.access_token(tmp_path, http, now=100.0) == "a1"
    assert len(discovered) == 1


def test_discovery_of_another_issuer_is_refused() -> None:
    def handle(_: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={**DISCOVERY, "issuer": "http://evil.test/realms/x"})

    http = httpx.Client(transport=httpx.MockTransport(handle))
    with pytest.raises(login.LoginError, match="issuer"):
        login.password_login(http, "u", "pw", issuer=ISSUER)
