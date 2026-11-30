"""The realm setup of the bundled identity provider, against a local stand-in server."""

from __future__ import annotations

import importlib.util
import json
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import ModuleType
from typing import Any, ClassVar

import pytest

EDITION = Path(__file__).resolve().parent.parent
PASSWORD = "installation-secret-of-the-test"  # noqa: S105 - value of the test only
TOKEN = "token-of-the-test"  # noqa: S105 - value of the test only
PERSON = "5c1b9a2e-3d4f-4a6b-8c7d-9e0f1a2b3c4d"


def _module() -> ModuleType:
    spec = importlib.util.spec_from_file_location("realm_setup", EDITION / "idp" / "realm_setup.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


realm_setup = _module()


class Provider(BaseHTTPRequestHandler):
    realms: ClassVar[set[str]] = set()
    seen: ClassVar[list[tuple[str, str, str]]] = []
    refuse_token: ClassVar[int] = 0
    users: ClassVar[dict[str, dict[str, Any]]] = {}

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002 - name of the base class
        return

    def _answer(self, status: int, body: dict[str, Any] | None = None) -> None:
        raw = json.dumps(body or {}).encode()
        self.send_response(status)
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def _answer_list(self, body: list[dict[str, Any]]) -> None:
        raw = json.dumps(body).encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_POST(self) -> None:  # noqa: N802 - name of the base class
        body = self.rfile.read(int(self.headers.get("Content-Length", "0"))).decode()
        type(self).seen.append(("POST", self.path, body))
        if self.path.endswith("/protocol/openid-connect/token"):
            if type(self).refuse_token > 0:
                type(self).refuse_token -= 1
                self._answer(503)
            elif f"password={PASSWORD}" in body and "client_id=admin-cli" in body:
                self._answer(200, {"access_token": TOKEN})
            else:
                self._answer(401)
        elif self.path == "/idp/admin/realms" and self._authorised():
            type(self).realms.add(json.loads(body)["realm"])
            self._answer(201)
        elif self.path == "/idp/admin/realms/flow/users" and self._authorised():
            user = json.loads(body)
            type(self).users[user["username"]] = {**user, "id": PERSON}
            self._answer(201)
        else:
            self._answer(403)

    def do_GET(self) -> None:  # noqa: N802 - name of the base class
        type(self).seen.append(("GET", self.path, ""))
        if not self._authorised():
            self._answer(401)
        elif self.path.startswith("/idp/admin/realms/flow/users?"):
            name = self.path.split("username=", 1)[1].split("&", 1)[0]
            found = type(self).users.get(name)
            self._answer_list([{"id": found["id"], "username": name}] if found else [])
        elif self.path.rsplit("/", 1)[-1] in type(self).realms:
            self._answer(200, {"realm": "flow"})
        else:
            self._answer(404)

    def _authorised(self) -> bool:
        return self.headers.get("Authorization") == f"Bearer {TOKEN}"


@pytest.fixture
def provider() -> Iterator[str]:
    Provider.realms, Provider.seen, Provider.refuse_token = set(), [], 0
    Provider.users = {}
    server = ThreadingHTTPServer(("127.0.0.1", 0), Provider)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{server.server_address[1]}/idp"
    server.shutdown()
    server.server_close()
    thread.join(timeout=5)


def test_the_realm_is_created_once(provider: str) -> None:
    token = realm_setup.admin_token(provider, ("flow-install", PASSWORD), None)
    assert realm_setup.ensure_realm(provider, "flow", token, None) is True
    assert realm_setup.ensure_realm(provider, "flow", token, None) is False
    created = [body for method, path, body in Provider.seen if path == "/idp/admin/realms"]
    assert len(created) == 1
    assert json.loads(created[0]) == {"realm": "flow", "enabled": True, "sslRequired": "all"}


def test_the_sign_in_waits_for_a_starting_provider(provider: str) -> None:
    Provider.refuse_token = 2
    token = realm_setup.admin_token(provider, ("flow-install", PASSWORD), None, pause=0.01)
    assert token == TOKEN


def test_a_refused_sign_in_fails_without_naming_the_password(provider: str) -> None:
    with pytest.raises(realm_setup.SetupError) as failure:
        realm_setup.admin_token(provider, ("flow-install", "wrong"), None, attempts=2, pause=0.01)
    assert "401" in str(failure.value)
    assert "wrong" not in str(failure.value)


def test_a_refused_realm_request_fails(provider: str) -> None:
    with pytest.raises(realm_setup.SetupError):
        realm_setup.ensure_realm(provider, "flow", "another-token", None)


@pytest.mark.parametrize(
    "change",
    [
        {"FLOW_IDP_URL": "http://flow-idp:8080/idp"},
        {"FLOW_IDP_URL": "https://flow-idp:8443/idp?x=1"},
        {"FLOW_IDP_REALM": "Flow Realm"},
        {"FLOW_IDP_REALM": ""},
        {"FLOW_IDP_ADMIN_USER": "admin;id"},
        {"FLOW_IDP_ADMIN_PASSWORD": ""},
        {"FLOW_IDP_ADMIN_PASSWORD": "x" * 257},
    ],
)
def test_settings_are_checked(change: dict[str, str]) -> None:
    env = {
        "FLOW_IDP_URL": "https://flow-idp:8443/idp",
        "FLOW_IDP_REALM": "flow",
        "FLOW_IDP_ADMIN_USER": "flow-install",
        "FLOW_IDP_ADMIN_PASSWORD": PASSWORD,
    }
    assert realm_setup.settings(env) == (
        "https://flow-idp:8443/idp",
        "flow",
        "flow-install",
        PASSWORD,
    )
    with pytest.raises(realm_setup.SetupError) as failure:
        realm_setup.settings({**env, **change})
    assert PASSWORD not in str(failure.value)


FIRST = "first-password-of-the-test"  # noqa: S105 - value of the test only


def test_the_first_administrator_is_created_once_with_a_password_to_change(
    provider: str,
) -> None:
    token = realm_setup.admin_token(provider, ("flow-install", PASSWORD), None)
    person = realm_setup.ensure_admin(provider, "flow", token, ("erika.muster", FIRST), None)
    assert person == PERSON
    user = Provider.users["erika.muster"]
    assert user["enabled"] is True
    assert user["requiredActions"] == ["UPDATE_PASSWORD"]
    assert user["credentials"] == [{"type": "password", "value": FIRST, "temporary": True}]
    # Again: the person is there, nothing is created and no password is set.
    again = realm_setup.ensure_admin(provider, "flow", token, ("erika.muster", "other"), None)
    assert again == person
    created = [1 for method, path, _ in Provider.seen if (method, path[-6:]) == ("POST", "/users")]
    assert len(created) == 1
    assert len(Provider.users) == 1


def test_a_refused_administrator_fails_without_naming_the_password(provider: str) -> None:
    with pytest.raises(realm_setup.SetupError) as failure:
        realm_setup.ensure_admin(provider, "flow", "another-token", ("erika.muster", FIRST), None)
    assert FIRST not in str(failure.value)


@pytest.mark.parametrize(
    "env",
    [
        {"FLOW_ADMIN_NAME": "Erika Muster", "FLOW_ADMIN_INITIAL_PASSWORD": FIRST},
        {"FLOW_ADMIN_NAME": "erika.muster", "FLOW_ADMIN_INITIAL_PASSWORD": ""},
        {"FLOW_ADMIN_NAME": "erika.muster", "FLOW_ADMIN_INITIAL_PASSWORD": "short"},
        {"FLOW_ADMIN_NAME": "admin", "FLOW_ADMIN_INITIAL_PASSWORD": "admin" * 4},
        {"FLOW_ADMIN_NAME": "erika.muster", "FLOW_ADMIN_INITIAL_PASSWORD": "x" * 257},
    ],
)
def test_the_administrator_settings_are_checked(env: dict[str, str]) -> None:
    good = {"FLOW_ADMIN_NAME": "erika.muster", "FLOW_ADMIN_INITIAL_PASSWORD": FIRST}
    assert realm_setup.admin_settings(good) == ("erika.muster", FIRST)
    with pytest.raises(realm_setup.SetupError) as failure:
        realm_setup.admin_settings(env)
    assert FIRST not in str(failure.value)


def test_the_passwords_come_from_files(tmp_path: Path) -> None:
    """FLO-53-A1: the delivery mounts both passwords as files (``*_FILE``)."""
    admin = tmp_path / "admin.password"
    admin.write_text(PASSWORD + "\n", encoding="utf-8")
    first = tmp_path / "first.password"
    first.write_text(FIRST, encoding="utf-8")
    env = {
        "FLOW_IDP_URL": "https://flow-idp:8443/idp",
        "FLOW_IDP_REALM": "flow",
        "FLOW_IDP_ADMIN_USER": "flow-install",
        "FLOW_IDP_ADMIN_PASSWORD_FILE": str(admin),
        "FLOW_ADMIN_NAME": "erika.muster",
        "FLOW_ADMIN_INITIAL_PASSWORD_FILE": str(first),
    }
    assert realm_setup.settings(env)[3] == PASSWORD
    assert realm_setup.admin_settings(env) == ("erika.muster", FIRST)


@pytest.mark.parametrize(
    "change",
    [
        {"FLOW_IDP_ADMIN_PASSWORD_FILE": "/nonexistent/admin.password"},
        {"FLOW_IDP_ADMIN_PASSWORD": PASSWORD},  # value and file together
    ],
)
def test_a_password_file_that_does_not_fit_is_refused(
    tmp_path: Path, change: dict[str, str]
) -> None:
    admin = tmp_path / "admin.password"
    admin.write_text(PASSWORD, encoding="utf-8")
    env = {
        "FLOW_IDP_URL": "https://flow-idp:8443/idp",
        "FLOW_IDP_REALM": "flow",
        "FLOW_IDP_ADMIN_USER": "flow-install",
        "FLOW_IDP_ADMIN_PASSWORD_FILE": str(admin),
        **change,
    }
    with pytest.raises(realm_setup.SetupError) as failure:
        realm_setup.settings(env)
    assert PASSWORD not in str(failure.value)


# --- person roles and persons (FLO-17, FLO-35) ----------------------------------


def test_the_setup_gives_flow_admin_to_the_first_administrator(tmp_path: Path) -> None:
    command = realm_setup.setup_command(
        "https://flow-idp:8443/idp", tmp_path / "t", "https://flow.example.com", "erika.muster"
    )
    assert command[command.index("--first-admin") + 1] == "erika.muster"
    config = (EDITION / "idp" / "idp-setup.toml").read_text()
    assert "\nperson_roles = true\n" in config.split("[directory]", 1)[0]


def _setup_env() -> dict[str, str]:
    return {
        "FLOW_IDP_REALM": "flow",
        "FLOW_IDP_ADMIN_USER": "flow-install",
        "FLOW_IDP_ADMIN_PASSWORD": PASSWORD,
        "FLOW_ADMIN_NAME": "erika.muster",
        "FLOW_ADMIN_INITIAL_PASSWORD": FIRST,
        "FLOW_CONSOLE_URL": "https://flow.example.com",
    }


def _plain_provider(monkeypatch: pytest.MonkeyPatch, provider: str) -> None:
    """The stand-in answers over plain http; the checked settings point to it."""
    monkeypatch.setattr(
        realm_setup, "settings", lambda env: (provider, "flow", "flow-install", PASSWORD)
    )


def _ran(monkeypatch: pytest.MonkeyPatch) -> list[tuple[list[str], str, int]]:
    """The commands realm_setup starts, with the token file as they saw it."""
    ran: list[tuple[list[str], str, int]] = []

    def run(command: list[str], check: bool) -> Any:
        assert check is False
        token_file = Path(command[command.index("--admin-token-file") + 1])
        ran.append((command, token_file.read_text(), token_file.stat().st_mode & 0o777))

        class Done:
            returncode = 0

        return Done()

    monkeypatch.setattr(realm_setup.subprocess, "run", run)
    return ran


def test_the_setup_run_names_the_first_administrator(
    provider: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    ran = _ran(monkeypatch)
    _plain_provider(monkeypatch, provider)
    assert realm_setup.run(_setup_env(), None) == 0
    ((command, token, mode),) = ran
    assert command[:2] == ["flow-idp", "setup"]
    assert command[command.index("--first-admin") + 1] == "erika.muster"
    assert (token, mode) == (TOKEN, 0o600)


@pytest.mark.parametrize(
    ("argv", "expected"),
    [
        (["persons", "add", "--user", "anna", "--role", "flow-author"],
         ["persons", "add", "--user", "anna", "--role", "flow-author"]),
        (["persons", "list"], ["persons", "list"]),
        (["check-roles"], ["check-roles"]),
    ],
)  # fmt: skip
def test_persons_and_check_roles_go_to_flow_idp_with_the_token_in_a_file(
    provider: str, monkeypatch: pytest.MonkeyPatch, argv: list[str], expected: list[str]
) -> None:
    ran = _ran(monkeypatch)
    _plain_provider(monkeypatch, provider)
    assert realm_setup.idp_run(argv, _setup_env(), None) == 0
    ((command, token, mode),) = ran
    assert command[:2] == ["flow-idp", expected[0]]
    assert command[command.index("--realm") + 1] == "flow"
    assert command[command.index("--first-admin") + 1] == "erika.muster"
    assert command[len(command) - len(expected) + 1 :] == expected[1:]
    assert (token, mode) == (TOKEN, 0o600)
    # Neither the token nor a password is an argument.
    assert TOKEN not in command and PASSWORD not in " ".join(command)


def test_persons_without_an_action_is_refused(
    provider: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    ran = _ran(monkeypatch)
    _plain_provider(monkeypatch, provider)
    with pytest.raises(realm_setup.SetupError, match="needs an action"):
        realm_setup.idp_run(["persons"], _setup_env(), None)
    assert ran == []
    assert Provider.seen == []
