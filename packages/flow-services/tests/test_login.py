"""``flow login``: password grant of the dev client, token store, renewal."""

from __future__ import annotations

import base64
import hashlib
import io
import json
import stat
from collections.abc import Callable
from pathlib import Path
from urllib.parse import parse_qs

import httpx
import pytest

from papaia_flow_services import cli, cli_words, login, names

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


# -- device grant (RFC 8628, ADR 0233) ------------------------------------------------

REALM = "https://idp.test/realms/papaia"
DEVICE = {
    "issuer": REALM,
    "token_endpoint": REALM + "/token",
    "jwks_uri": REALM + "/certs",
    "device_authorization_endpoint": REALM + "/device",
}
STARTED = {
    "device_code": "secret-device-code",
    "user_code": "WDJB-MJHT",
    "verification_uri": REALM + "/device-page",
    "verification_uri_complete": REALM + "/device-page?user_code=WDJB-MJHT",
    "expires_in": 600,
    "interval": 5,
}


def _jwt(**claims: object) -> str:
    body = base64.urlsafe_b64encode(json.dumps(claims).encode()).rstrip(b"=").decode()
    return f"h.{body}.s"


class DeviceIdp:
    """Answers the token endpoint with ``answers`` in turn, then with a token."""

    def __init__(self, *answers: str, started: object = None, aud: object = "flow") -> None:
        self.answers = list(answers)
        self.started = STARTED if started is None else started
        self.aud = aud
        self.calls: list[tuple[str, dict[str, list[str]]]] = []
        self.waits: list[float] = []
        self.now = 1000.0
        self.http = httpx.Client(transport=httpx.MockTransport(self.handle))

    def sleep(self, seconds: float) -> None:
        self.waits.append(seconds)
        self.now += seconds

    def handle(self, request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/.well-known/openid-configuration"):
            return httpx.Response(200, json=DEVICE)
        self.calls.append((request.url.path, parse_qs(request.content.decode())))
        if request.url.path.endswith("/device"):
            if isinstance(self.started, str):
                return httpx.Response(400, json={"error": self.started})
            return httpx.Response(200, json=self.started)
        if self.answers:
            return httpx.Response(400, json={"error": self.answers.pop(0)})
        token = _jwt(aud=self.aud, preferred_username="vera")
        return httpx.Response(
            200, json={"access_token": token, "refresh_token": "r", "expires_in": 60}
        )

    def login(self, show: Callable[[login.DeviceCode], None] = lambda _: None) -> login.Tokens:
        return login.device_login(
            self.http, show, issuer=REALM, sleep=self.sleep, clock=lambda: self.now
        )


def test_device_login_shows_the_code_waits_and_keeps_the_token() -> None:
    idp = DeviceIdp("authorization_pending", "slow_down", "authorization_pending")
    shown: list[login.DeviceCode] = []
    tokens = idp.login(shown.append)
    assert shown == [login.DeviceCode(REALM + "/device-page", "WDJB-MJHT", 10)]
    assert idp.waits == [5, 5, 10, 10]
    assert (tokens.client_id, tokens.token_url) == ("flow-cli", REALM + "/token")
    (_, start), *asked = idp.calls
    assert (start["client_id"], start["scope"]) == ([names.CLI], ["openid aud-flow"])
    # PKCE S256: the challenge first, the verifier with every question.
    verifier = asked[0][1]["code_verifier"][0]
    digest = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest())
    assert start["code_challenge"] == [digest.rstrip(b"=").decode()]
    assert start["code_challenge_method"] == ["S256"]
    assert {c["device_code"][0] for _, c in asked} == {"secret-device-code"}
    assert {c["grant_type"][0] for _, c in asked} == {login.DEVICE_GRANT}


@pytest.mark.parametrize(
    ("answer", "error"),
    [("access_denied", login.DeniedError), ("expired_token", login.ExpiredError)],
)
def test_device_login_ends_when_refused_or_expired(answer: str, error: type[Exception]) -> None:
    with pytest.raises(error):
        DeviceIdp("authorization_pending", answer).login()


def test_device_login_stops_asking_when_the_code_has_expired() -> None:
    idp = DeviceIdp(*["authorization_pending"] * 500)
    with pytest.raises(login.ExpiredError):
        idp.login()
    assert sum(idp.waits) == 600


def test_a_token_without_the_audience_of_flow_is_not_kept() -> None:
    with pytest.raises(login.NoAccessError):
        DeviceIdp(aud=["account"]).login()


@pytest.mark.parametrize(
    "change",
    [
        {"verification_uri": "http://idp.test/device"},
        {"verification_uri": "https://idp.test/\x1b[2Jdevice"},
        {"verification_uri": None},
        {"user_code": "AB\nCD"},
        {"user_code": "A" * 65},
    ],
)
def test_an_address_or_a_code_that_is_not_safe_to_show_is_refused(
    change: dict[str, object],
) -> None:
    shown: list[login.DeviceCode] = []
    with pytest.raises(login.LoginError):
        DeviceIdp(started={**STARTED, **change}).login(shown.append)
    assert shown == []


def test_an_identity_provider_that_refuses_the_client_is_named() -> None:
    with pytest.raises(login.LoginError, match="invalid_scope"):
        DeviceIdp(started="invalid_scope").login()


def test_an_identity_provider_without_the_device_grant_is_named() -> None:
    http = idp([])
    with pytest.raises(login.LoginError, match="no sign-in with a code"):
        login.device_login(http, lambda _: None, issuer=ISSUER)


@pytest.mark.parametrize("lang", ["de", "en"])
def test_login_without_a_user_asks_for_the_browser(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, lang: str
) -> None:
    monkeypatch.setenv("FLOW_CONFIG_DIR", str(tmp_path))
    idp = DeviceIdp()
    monkeypatch.setattr(httpx, "Client", lambda *_, **__: idp.http)
    monkeypatch.setattr("time.sleep", lambda _: None)
    out, err = io.StringIO(), io.StringIO()
    status = cli.main(["--lang", lang, "login", "--issuer", REALM], out=out, err=err)
    assert status == cli.OK, err.getvalue()
    assert REALM + "/device-page" in out.getvalue()
    assert "WDJB-MJHT" in out.getvalue()
    assert ("Angemeldet als vera" if lang == "de" else "Signed in as vera") in out.getvalue()
    assert "secret-device-code" not in out.getvalue()
    stored = login.load(tmp_path)
    assert stored is not None and stored.client_id == names.CLI


def test_login_says_in_words_what_is_missing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FLOW_CONFIG_DIR", str(tmp_path))
    idp = DeviceIdp(aud="account")
    monkeypatch.setattr(httpx, "Client", lambda *_, **__: idp.http)
    monkeypatch.setattr("time.sleep", lambda _: None)
    err = io.StringIO()
    status = cli.main(["--lang", "de", "login", "--issuer", REALM], out=io.StringIO(), err=err)
    assert status == cli.FINDINGS
    assert err.getvalue().strip() == cli_words.say("de", "login.NoAccessError")
    assert login.load(tmp_path) is None


def test_a_missing_sign_in_is_said_in_the_language_asked_for(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FLOW_CONFIG_DIR", str(tmp_path))
    monkeypatch.delenv("FLOW_TOKEN", raising=False)
    err = io.StringIO()
    args = ["--api", "https://127.0.0.1:9", "--lang", "de", "provider", "list"]
    assert cli.main(args, out=io.StringIO(), err=err) == cli.USAGE
    assert err.getvalue() == cli_words.say("de", "login.NotSignedInError") + "\n"
    login.save(login.Tokens(REALM, "c", "a", "r", 1.0, 1.0), tmp_path)
    err = io.StringIO()
    assert cli.main(args, out=io.StringIO(), err=err) == cli.USAGE
    assert err.getvalue() == cli_words.say("de", "login.SessionEndedError") + "\n"
