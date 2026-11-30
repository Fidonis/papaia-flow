"""``flow-idp-setup check-persons``: the three check persons of the smoke at the
bundled identity provider, against a throw-away realm of a local stand-in
of its administration interface (BE-33, FL-46)."""

from __future__ import annotations

import importlib.util
import io
import json
import sys
import threading
import uuid
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import ModuleType
from typing import Any, ClassVar
from urllib.parse import parse_qs, urlsplit

import pytest

EDITION = Path(__file__).resolve().parent.parent
TOKEN = "token-of-the-test"  # noqa: S105 - value of the test only
REALM = "/idp/admin/realms/flow"


def _module(name: str) -> ModuleType:
    sys.path.insert(0, str(EDITION / "idp"))
    try:
        spec = importlib.util.spec_from_file_location(name, EDITION / "idp" / f"{name}.py")
        assert spec is not None and spec.loader is not None
        module = importlib.util.module_from_spec(spec)
        sys.modules[name] = module
        spec.loader.exec_module(module)
        return module
    finally:
        sys.path.remove(str(EDITION / "idp"))


check_persons = _module("check_persons")


class Realm(BaseHTTPRequestHandler):
    """Users, groups and sessions of one realm, as the administration
    interface of the identity provider answers about them."""

    users: ClassVar[dict[str, dict[str, Any]]] = {}
    groups: ClassVar[dict[str, str]] = {}
    sessions: ClassVar[dict[str, int]] = {}
    seen: ClassVar[list[tuple[str, str, str]]] = []
    # Refuse the creation of a user once this many check persons exist.
    refuse_after: ClassVar[int | None] = None

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002 - name of the base class
        return

    def _answer(self, status: int, body: Any = None) -> None:
        raw = json.dumps(body if body is not None else {}).encode()
        self.send_response(status)
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def _authorised(self) -> bool:
        return self.headers.get("Authorization") == f"Bearer {TOKEN}"

    def _body(self) -> str:
        return self.rfile.read(int(self.headers.get("Content-Length", "0"))).decode()

    def do_GET(self) -> None:  # noqa: N802 - name of the base class
        cls = type(self)
        cls.seen.append(("GET", self.path, ""))
        if not self._authorised():
            self._answer(401)
            return
        url = urlsplit(self.path)
        query = {k: v[0] for k, v in parse_qs(url.query).items()}
        if url.path == f"{REALM}/users":
            found = [u for u in cls.users.values() if u["username"] == query.get("username")]
            self._answer(200, [{"id": u["id"], "username": u["username"]} for u in found])
        elif url.path == f"{REALM}/groups":
            name = query.get("search", "")
            self._answer(
                200,
                [
                    {"id": gid, "name": n, "path": f"/{n}"}
                    for n, gid in cls.groups.items()
                    if n == name
                ],
            )
        elif url.path.startswith(f"{REALM}/groups/") and url.path.endswith("/members"):
            gid = url.path.split("/")[-2]
            group = next((n for n, g in cls.groups.items() if g == gid), None)
            if group is None:
                self._answer(404)
                return
            members = [u for u in cls.users.values() if f"/{group}" in u.get("groups", [])]
            first, most = int(query.get("first", "0")), int(query.get("max", "100"))
            self._answer(
                200,
                [{"id": u["id"], "username": u["username"]} for u in members][first : first + most],
            )
        else:
            self._answer(404)

    def do_POST(self) -> None:  # noqa: N802 - name of the base class
        cls = type(self)
        body = self._body()
        cls.seen.append(("POST", self.path, body))
        if not self._authorised():
            self._answer(401)
            return
        if self.path == f"{REALM}/users":
            if cls.refuse_after is not None and len(_check_users()) >= cls.refuse_after:
                self._answer(500)
                return
            user = json.loads(body)
            if any(u["username"] == user["username"] for u in cls.users.values()):
                self._answer(409)
                return
            for group in user.get("groups", []):
                if group.lstrip("/") not in cls.groups:
                    self._answer(400)
                    return
            user["id"] = str(uuid.uuid4())
            cls.users[user["id"]] = user
            self._answer(201)
        elif self.path == f"{REALM}/groups":
            cls.groups[json.loads(body)["name"]] = str(uuid.uuid4())
            self._answer(201)
        elif self.path.startswith(f"{REALM}/users/") and self.path.endswith("/logout"):
            cls.sessions.pop(self.path.split("/")[-2], None)
            self._answer(204)
        else:
            self._answer(404)

    def do_DELETE(self) -> None:  # noqa: N802 - name of the base class
        cls = type(self)
        cls.seen.append(("DELETE", self.path, ""))
        if not self._authorised():
            self._answer(401)
            return
        uid = self.path.rsplit("/", 1)[-1]
        if self.path.startswith(f"{REALM}/users/") and uid in cls.users:
            del cls.users[uid]
            self._answer(204)
        else:
            self._answer(404)


@pytest.fixture
def realm() -> Iterator[Any]:
    Realm.users, Realm.groups, Realm.sessions, Realm.seen = {}, {}, {}, []
    Realm.refuse_after = None
    # The persons of the installation: the throw-away realm is not empty.
    for name in ("flow-admin", "erika.muster"):
        uid = str(uuid.uuid4())
        Realm.users[uid] = {"id": uid, "username": name, "groups": []}
    server = ThreadingHTTPServer(("127.0.0.1", 0), Realm)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield check_persons.Admin(
        f"http://127.0.0.1:{server.server_address[1]}/idp", "flow", TOKEN, None
    )
    server.shutdown()
    server.server_close()
    thread.join(timeout=5)


def _check_users() -> list[dict[str, Any]]:
    return [u for u in Realm.users.values() if "/flow-check" in u.get("groups", [])]


def _passwords(text: str) -> dict[str, str]:
    return dict(line.split(":", 1) for line in text.splitlines())


def test_create_makes_three_persons_in_the_check_group_with_random_passwords(realm: Any) -> None:
    before = len(Realm.users)
    out = io.StringIO()
    assert check_persons.create(realm, out) == 3  # noqa: PLR2004
    made = _check_users()
    assert sorted(u["username"] for u in made) == ["flow-check-1", "flow-check-2", "flow-check-3"]
    assert len(Realm.users) == before + 3
    assert set(Realm.groups) == {"flow-check"}
    for user in made:
        assert user["enabled"] is True
        assert user["requiredActions"] == []
        assert user["groups"] == ["/flow-check"]
    # The passwords go to the one channel flowctl sends into its file.
    passwords = _passwords(out.getvalue())
    assert sorted(passwords) == ["flow-check-1", "flow-check-2", "flow-check-3"]
    for user in made:
        (credential,) = user["credentials"]
        assert credential == {
            "type": "password",
            "value": passwords[user["username"]],
            "temporary": False,
        }
    assert all(len(p) == 32 and p.isalnum() for p in passwords.values())  # noqa: PLR2004
    assert len(set(passwords.values())) == 3  # noqa: PLR2004
    # A second run draws new passwords.
    check_persons.remove(realm)
    again = io.StringIO()
    check_persons.create(realm, again)
    assert set(_passwords(again.getvalue()).values()).isdisjoint(passwords.values())


def test_remove_deletes_the_persons_and_their_sessions_and_is_idempotent(realm: Any) -> None:
    before = {u["id"] for u in Realm.users.values()}
    check_persons.create(realm, io.StringIO())
    made = [u["id"] for u in _check_users()]
    for uid in made:
        Realm.sessions[uid] = 1
    assert check_persons.remove(realm) == 3  # noqa: PLR2004
    assert {u["id"] for u in Realm.users.values()} == before
    assert not set(Realm.sessions) & set(made)
    logged_out = [p for m, p, _ in Realm.seen if m == "POST" and p.endswith("/logout")]
    assert sorted(logged_out) == sorted(f"{REALM}/users/{uid}/logout" for uid in made)
    # Again: nothing is changed.
    writes = len([1 for m, _, _ in Realm.seen if m != "GET"])
    assert check_persons.remove(realm) == 0
    assert len([1 for m, _, _ in Realm.seen if m != "GET"]) == writes
    assert {u["id"] for u in Realm.users.values()} == before


def test_a_left_over_check_person_is_removed_by_the_next_create(realm: Any) -> None:
    check_persons.create(realm, io.StringIO())
    left = {u["id"] for u in _check_users()}
    # The smoke crashed; the next one starts with create.
    check_persons.create(realm, io.StringIO())
    now = {u["id"] for u in _check_users()}
    assert len(now) == 3 and not now & left  # noqa: PLR2004


def test_remove_deletes_only_the_check_persons_not_other_members_of_the_group(
    realm: Any,
) -> None:
    """An administrator put a real person into flow-check by mistake: the
    smoke ends no session of that person and deletes nobody but its own three."""
    uid = str(uuid.uuid4())
    Realm.users[uid] = {"id": uid, "username": "erika.check", "groups": ["/flow-check"]}
    Realm.sessions[uid] = 1
    check_persons.create(realm, io.StringIO())
    assert check_persons.remove(realm) == 3  # noqa: PLR2004
    assert uid in Realm.users
    assert uid in Realm.sessions
    touched = [p for m, p, _ in Realm.seen if m != "GET"]
    assert not [p for p in touched if uid in p]
    assert [u["username"] for u in _check_users()] == ["erika.check"]


def test_a_failed_create_leaves_no_person_and_writes_no_password(realm: Any) -> None:
    before = len(Realm.users)
    # The second person is refused.
    Realm.refuse_after = 1
    out = io.StringIO()
    with pytest.raises(check_persons.SetupError) as failure:
        check_persons.create(realm, out)
    assert "500" in str(failure.value)
    assert len(Realm.users) == before
    assert out.getvalue() == ""


def test_the_command_line_writes_the_passwords_to_standard_output_only(
    realm: Any, capsys: pytest.CaptureFixture[str]
) -> None:
    assert check_persons.command(["create"], realm) == 0
    created = capsys.readouterr()
    passwords = _passwords(created.out)
    assert sorted(passwords) == ["flow-check-1", "flow-check-2", "flow-check-3"]
    assert created.err == "check-persons: created 3\n"
    assert check_persons.command(["remove"], realm) == 0
    removed = capsys.readouterr()
    assert (removed.out, removed.err) == ("", "check-persons: removed 3\n")
    for wrong in (["create", "--out", "/run/check/file"], ["delete"], []):
        assert check_persons.command(wrong, realm) == 2
    assert not any(p in capsys.readouterr().err for p in passwords.values())


def test_each_check_person_has_a_complete_synthetic_profile(realm: Any) -> None:
    """The realm keeps the provider's user profile (email, first and last name
    required, FLOW-105): a check person without them is sent to the profile
    step after the password and the code sign-in of the smoke fails. Each one
    gets fixed test data under the reserved domain ``.invalid``, never
    deliverable, and nothing else: no realm role, no group but flow-check."""
    check_persons.create(realm, io.StringIO())
    made = sorted(_check_users(), key=lambda u: u["username"])
    assert [u["username"] for u in made] == ["flow-check-1", "flow-check-2", "flow-check-3"]
    for user in made:
        name = user["username"]
        assert user["email"] == f"{name}@check.invalid"
        assert user["email"].endswith("@check.invalid")
        assert user["firstName"] == "Check"
        assert user["lastName"] == name
        assert user["emailVerified"] is True
        assert user["requiredActions"] == []
        assert user["groups"] == ["/flow-check"]
        assert "realmRoles" not in user
        assert "clientRoles" not in user
        assert "attributes" not in user
    assert len({u["email"] for u in made}) == 3  # noqa: PLR2004


def test_the_realm_settings_and_its_user_profile_are_never_written(realm: Any) -> None:
    """Real persons keep the required profile of the realm: the check persons
    module writes users, their sessions and the group flow-check only."""
    check_persons.create(realm, io.StringIO())
    check_persons.remove(realm)
    writes = [(m, urlsplit(p).path) for m, p, _ in Realm.seen if m != "GET"]
    assert writes
    allowed = (f"{REALM}/users", f"{REALM}/groups")
    for method, path in writes:
        assert "/users/profile" not in path
        assert path.startswith(allowed), (method, path)
        assert path != REALM
    assert not [p for _, p, _ in Realm.seen if "/users/profile" in p]
