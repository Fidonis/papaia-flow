"""The person roles of a realm Flow owns and the persons in it (FLO-17, FLO-35).

``flow-idp setup`` with ``person_roles = true`` creates the four catalog
roles, puts them into the scope of Flow's clients and gives ``flow-admin`` to
the first administrator; ``flow-idp persons`` adds, changes and removes a
person with exactly one of them. Against the in-memory admin API of
``test_idp_setup``.
"""

from __future__ import annotations

import copy
import re
import uuid
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

import pytest
from test_idp_setup import REALM, B, FakeKeycloak, _jwks

from papaia_flow_services import idp_persons, idp_setup, names
from papaia_flow_services.idp_setup import ConfigError, Desired, load, setup
from papaia_flow_services.realm_doctor import check_person_roles

ADMIN = "erika.muster"
FIRST = "Kz8pQ2mW7vXr4LtN9sYb3Hd5"  # noqa: S105 - a first password of the test only


class RealmWithPersons(FakeKeycloak):
    """The admin API of ``test_idp_setup`` with persons, their realm roles,
    the realm roles in the scope of a client and the sessions of a person."""

    def __init__(self, *, admin: str | None = ADMIN) -> None:
        super().__init__()
        self.persons: dict[str, dict[str, Any]] = {}
        self.scoped: dict[str, list[dict[str, Any]]] = {}
        self.logouts: list[str] = []
        self.calls: list[tuple[str, str]] = []
        if admin is not None:
            self._person(admin, enabled=True)

    def _person(self, name: str, **fields: Any) -> str:
        pid = str(uuid.uuid4())
        self.persons[pid] = {"id": pid, "username": name, **fields}
        self.mappings[pid] = []
        return pid

    def by_user(self, name: str) -> dict[str, Any]:
        return next(p for p in self.persons.values() if p["username"] == name)

    def roles_of(self, name: str) -> set[str]:
        return {r["name"] for r in self.mappings[self.by_user(name)["id"]]}

    def get(self, path: str) -> Any:
        self.calls.append(("GET", path))
        parts = urlsplit(path)
        if parts.path == f"{B}/users":
            query = parse_qs(parts.query)
            found = list(self.persons.values())
            if "username" in query:
                found = [p for p in found if p["username"] == query["username"][0]]
            if "max" in query:
                first = int(query.get("first", ["0"])[0])
                found = found[first : first + int(query["max"][0])]
            return copy.deepcopy(found)
        if m := re.fullmatch(f"{B}/clients/([^/]+)/scope-mappings/realm", path):
            return copy.deepcopy(self.scoped.get(m[1], []))
        return super().get(path)

    def post(self, path: str, body: Any) -> None:
        self.calls.append(("POST", path))
        if path == f"{B}/users":
            if any(p["username"] == body["username"] for p in self.persons.values()):
                raise AssertionError("409: the user exists")
            fields = {k: v for k, v in body.items() if k != "username"}
            self._person(body["username"], **copy.deepcopy(fields))
            self.writes += 1
        elif m := re.fullmatch(f"{B}/clients/([^/]+)/scope-mappings/realm", path):
            self.scoped.setdefault(m[1], []).extend(copy.deepcopy(body))
            self.writes += 1
        elif m := re.fullmatch(f"{B}/users/([^/]+)/logout", path):
            self.logouts.append(m[1])
            self.writes += 1
        else:
            super().post(path, body)

    def put(self, path: str, body: Any) -> None:
        self.calls.append(("PUT", path))
        if m := re.fullmatch(f"{B}/users/([^/]+)/reset-password", path):
            self.persons[m[1]]["credentials"] = [copy.deepcopy(body)]
            self.writes += 1
        elif m := re.fullmatch(f"{B}/users/([^/]+)", path):
            self.persons[m[1]].update(copy.deepcopy(body))
            self.writes += 1
        else:
            super().put(path, body)

    def delete(self, path: str, body: Any = None) -> None:
        self.calls.append(("DELETE", path))
        if m := re.fullmatch(f"{B}/users/([^/]+)/role-mappings/realm", path):
            gone = {r["name"] for r in body}
            self.mappings[m[1]] = [r for r in self.mappings[m[1]] if r["name"] not in gone]
            self.writes += 1
        else:
            super().delete(path)


CONFIG = """
realm = "r"
engine_client_jwks = "{engine}"
console_client_jwks = "{console}"
resources = []
decision_clients = ["flow-console"]
{extra}
"""


def _desired(tmp_path: Path, extra: str = "person_roles = true", **more: Any) -> Desired:
    keys = {n: _jwks(tmp_path, n) for n in ("engine", "console")}
    (tmp_path / "idp.toml").write_text(CONFIG.format(extra=extra, **keys))
    return load(tmp_path / "idp.toml", tmp_path, **more)


def _run(kc: RealmWithPersons, desired: Desired) -> tuple[int, list[str]]:
    lines: list[str] = []
    return setup(kc, desired, dry_run=False, out=lines.append), lines


def test_setup_creates_the_four_roles_and_gives_the_first_admin_flow_admin(
    tmp_path: Path,
) -> None:
    kc = RealmWithPersons()
    code, lines = _run(kc, _desired(tmp_path, first_admin=ADMIN))
    assert code == 0, lines
    present = {r["name"] for r in kc.roles}
    assert set(names.CATALOG_ROLES) <= present
    assert names.CATALOG_ROLES == ("flow-member", "flow-author", "flow-reviewer", "flow-admin")
    assert kc.roles_of(ADMIN) == {"flow-admin"}
    for client in ("flow-console", "flow-engine"):
        scoped = {r["name"] for r in kc.scoped[kc.by_name(client)["id"]]}
        assert scoped == set(names.CATALOG_ROLES), client
    assert check_person_roles(kc.get, REALM, ADMIN) == []


def test_a_second_run_changes_nothing(tmp_path: Path) -> None:
    kc = RealmWithPersons()
    desired = _desired(tmp_path, first_admin=ADMIN)
    assert _run(kc, desired)[0] == 0
    writes, roles = kc.writes, copy.deepcopy(kc.roles)
    lines: list[str] = []
    assert setup(kc, desired, dry_run=True, out=lines.append) == 0, lines
    assert lines == ["realm in the desired state"]
    assert _run(kc, desired)[0] == 0
    assert kc.writes == writes
    assert kc.roles == roles


def test_present_roles_stay_as_they_are(tmp_path: Path) -> None:
    kc = RealmWithPersons()
    kept = {"id": "r-author", "name": "flow-author", "description": "set by the operator"}
    kc.roles.append(copy.deepcopy(kept))
    assert _run(kc, _desired(tmp_path, first_admin=ADMIN))[0] == 0
    assert [r for r in kc.roles if r["name"] == "flow-author"] == [kept]


def test_without_person_roles_the_realm_gets_none(tmp_path: Path) -> None:
    """The platform's realm and the dev realm keep their roles: only a realm
    Flow owns gets the catalog roles from the setup."""
    kc = RealmWithPersons()
    code, lines = _run(kc, _desired(tmp_path, extra=""))
    assert code == 0, lines
    assert {r["name"] for r in kc.roles} == {"flow-admin", "flow-service-identity"}
    assert kc.scoped == {}


def test_a_first_admin_needs_person_roles_and_a_user_name(tmp_path: Path) -> None:
    with pytest.raises(ConfigError, match="person_roles"):
        _desired(tmp_path, extra="", first_admin=ADMIN)
    with pytest.raises(ConfigError, match="not a user name"):
        _desired(tmp_path, first_admin="Erika Muster")
    with pytest.raises(ConfigError, match="person_roles must be true or false"):
        _desired(tmp_path, extra='person_roles = "yes"')


def test_a_missing_first_admin_is_reported_not_created(tmp_path: Path) -> None:
    kc = RealmWithPersons(admin=None)
    code, lines = _run(kc, _desired(tmp_path, first_admin=ADMIN))
    assert code == 1
    assert f"note: the first administrator {ADMIN} is missing; no role given" in lines
    assert kc.persons == {}


def test_the_doctor_names_a_missing_role(tmp_path: Path) -> None:
    kc = RealmWithPersons()
    assert _run(kc, _desired(tmp_path, first_admin=ADMIN))[0] == 0
    kc.roles = [r for r in kc.roles if r["name"] != "flow-reviewer"]
    assert check_person_roles(kc.get, REALM, ADMIN) == [
        "realm role flow-reviewer is missing (FLO-35)"
    ]


def test_the_doctor_names_an_admin_without_flow_admin_and_a_client_without_roles(
    tmp_path: Path,
) -> None:
    kc = RealmWithPersons()
    assert _run(kc, _desired(tmp_path, first_admin=ADMIN))[0] == 0
    kc.mappings[kc.by_user(ADMIN)["id"]] = []
    kc.scoped[kc.by_name("flow-console")["id"]] = []
    errors = check_person_roles(kc.get, REALM, ADMIN)
    assert f"the first administrator {ADMIN} does not hold flow-admin" in errors
    assert any(e.startswith("client flow-console does not carry the roles") for e in errors)
    assert check_person_roles(kc.get, REALM, "nobody") == [
        *errors[:-1],
        "the first administrator nobody is missing",
    ]


def test_the_setup_reports_a_doctor_error_of_the_roles(tmp_path: Path) -> None:
    """A role the setup cannot keep is named by the check after the setup."""
    kc = RealmWithPersons()
    desired = _desired(tmp_path, first_admin=ADMIN)
    assert _run(kc, desired)[0] == 0
    original = kc.get

    def without_reviewer(path: str) -> Any:
        found = original(path)
        if path == f"{B}/roles":
            return [r for r in found if r["name"] != "flow-reviewer"]
        return found

    kc.get = without_reviewer  # type: ignore[method-assign]
    kc.post = lambda path, body: None  # type: ignore[method-assign] # the role is never kept
    lines: list[str] = []
    assert setup(kc, desired, dry_run=False, out=lines.append) == 1
    assert "not applied: create realm role flow-reviewer" in lines


# --- persons ------------------------------------------------------------------


@pytest.fixture
def realm(tmp_path: Path) -> RealmWithPersons:
    kc = RealmWithPersons()
    assert _run(kc, _desired(tmp_path, first_admin=ADMIN))[0] == 0
    kc.calls.clear()
    return kc


def _persons(kc: RealmWithPersons) -> idp_persons.Persons:
    return idp_persons.Persons(kc, REALM, first_admin=ADMIN)


def test_add_creates_a_person_with_one_role_and_a_first_password_to_change(
    realm: RealmWithPersons,
) -> None:
    change, value = _persons(realm).add("anna", "flow-author", first=lambda: FIRST)
    person = realm.by_user("anna")
    assert change == idp_persons.Change(person["id"], "anna", None, "flow-author")
    assert value == FIRST
    assert person["enabled"] is True
    assert person["requiredActions"] == ["UPDATE_PASSWORD"]
    assert person["credentials"] == [{"type": "password", "value": FIRST, "temporary": True}]
    assert realm.roles_of("anna") == {"flow-author"}


def test_first_passwords_are_random() -> None:
    drawn = {idp_persons.password() for _ in range(50)}
    assert len(drawn) == 50  # noqa: PLR2004
    assert all(len(v) == idp_persons.PASSWORD_LENGTH and v.isalnum() for v in drawn)


def test_set_gives_another_role_and_takes_the_old_one(realm: RealmWithPersons) -> None:
    persons = _persons(realm)
    persons.add("anna", "flow-author")
    change = persons.set("anna", "flow-reviewer")
    assert (change.role_before, change.role_after) == ("flow-author", "flow-reviewer")
    assert realm.roles_of("anna") == {"flow-reviewer"}
    same = persons.set("anna", None)
    assert (same.role_before, same.role_after) == ("flow-reviewer", "flow-reviewer")


def test_a_new_role_ends_the_sessions_and_the_same_role_keeps_them(
    realm: RealmWithPersons,
) -> None:
    """A session carries the role of its sign-in: after a change of the role
    the person signs in again, so a lower role holds at once."""
    persons = _persons(realm)
    persons.add("anna", "flow-admin")
    person = realm.by_user("anna")["id"]
    persons.set("anna", "flow-member")
    assert realm.logouts == [person]
    persons.set("anna", "flow-member")
    persons.set("anna", None)
    assert realm.logouts == [person]


def test_remove_disables_takes_the_role_and_ends_the_sessions(realm: RealmWithPersons) -> None:
    persons = _persons(realm)
    persons.add("anna", "flow-author")
    change = persons.remove("anna")
    person = realm.by_user("anna")
    assert (change.role_before, change.role_after) == ("flow-author", None)
    assert person["enabled"] is False
    assert realm.roles_of("anna") == set()
    assert realm.logouts == [person["id"]]
    again = persons.remove("anna")
    assert (again.role_before, again.role_after) == (None, None)
    with pytest.raises(idp_persons.PersonError, match="is removed"):
        persons.set("anna", "flow-author")


def test_a_removed_person_is_added_again_with_a_new_first_password(
    realm: RealmWithPersons,
) -> None:
    persons = _persons(realm)
    persons.add("anna", "flow-author", first=lambda: "a" * 24)
    persons.remove("anna")
    change, value = persons.add("anna", "flow-member", first=lambda: FIRST)
    person = realm.by_user("anna")
    assert value == FIRST
    assert person["enabled"] is True
    assert person["credentials"] == [{"type": "password", "value": FIRST, "temporary": True}]
    assert change.role_after == "flow-member"
    assert realm.roles_of("anna") == {"flow-member"}


def test_an_active_person_is_not_added_twice(realm: RealmWithPersons) -> None:
    persons = _persons(realm)
    persons.add("anna", "flow-author")
    with pytest.raises(idp_persons.PersonError, match="exists"):
        persons.add("anna", "flow-admin")
    assert realm.roles_of("anna") == {"flow-author"}


def test_the_first_administrator_cannot_be_removed(realm: RealmWithPersons) -> None:
    with pytest.raises(idp_persons.PersonError, match="first administrator"):
        _persons(realm).remove(ADMIN)
    assert realm.roles_of(ADMIN) == {"flow-admin"}
    assert realm.by_user(ADMIN)["enabled"] is True


@pytest.mark.parametrize(
    ("user", "role"),
    [
        ("anna", "flow-operator"),  # not a catalog role
        ("anna", "realm-admin"),
        ("anna", "admin"),
        ("Anna Muster", "flow-author"),
        ("anna;id", "flow-author"),
        ("a" * 64, "flow-author"),
        ("flow-check-1", "flow-author"),  # kept for the check persons
        ("service-account-flow-engine", "flow-author"),
    ],
)
def test_a_wrong_user_or_role_is_refused_before_any_call(
    realm: RealmWithPersons, user: str, role: str
) -> None:
    with pytest.raises(ValueError, match="user name|role"):
        _persons(realm).add(user, role)
    assert realm.calls == []


def test_list_names_users_roles_and_states_and_never_a_password(
    realm: RealmWithPersons,
) -> None:
    persons = _persons(realm)
    persons.add("anna", "flow-author", first=lambda: FIRST)
    persons.add("ben", "flow-reviewer")
    persons.remove("ben")
    realm._person("flow-check-1", enabled=True)
    lines: list[str] = []
    assert idp_persons.command("list", persons, user=None, role=None, out=lines.append) == 0
    rows = [line.split("\t") for line in lines]
    assert [(r[0], r[2], r[3]) for r in rows] == [
        ("anna", "flow-author", "aktiv"),
        ("ben", "-", "entfernt"),
        (ADMIN, "flow-admin", "aktiv"),
    ]
    assert FIRST not in "\n".join(lines)


def test_the_command_prints_the_change_and_the_password_last(realm: RealmWithPersons) -> None:
    lines: list[str] = []
    persons = _persons(realm)
    assert (
        idp_persons.command("add", persons, user="anna", role="flow-author", out=lines.append) == 0
    )
    person = realm.by_user("anna")["id"]
    assert lines[:4] == [f"person={person}", "user=anna", "role-before=-", "role-after=flow-author"]
    assert lines[4].startswith("password=")
    assert len(lines) == 5  # noqa: PLR2004
    lines.clear()
    assert idp_persons.command("remove", persons, user="anna", role=None, out=lines.append) == 0
    assert lines == [f"person={person}", "user=anna", "role-before=flow-author", "role-after=-"]


def test_the_first_administrator_keeps_flow_admin(realm: RealmWithPersons) -> None:
    """A change of the role would leave the installation without a Flow
    administrator (FLO-18-A1); the same role or a binding alone passes."""
    persons = _persons(realm)
    with pytest.raises(idp_persons.PersonError, match="first administrator"):
        persons.set(ADMIN, "flow-member")
    assert realm.roles_of(ADMIN) == {"flow-admin"}
    assert realm.logouts == []
    assert persons.set(ADMIN, "flow-admin").role_after == "flow-admin"
    assert persons.set(ADMIN, None).role_after == "flow-admin"
    lines: list[str] = []
    with pytest.raises(idp_persons.PersonError, match="first administrator"):
        idp_persons.command("set", persons, user=ADMIN, role="flow-author", out=lines.append)
    assert lines == []


@pytest.mark.parametrize("held", [["flow-member"], ["flow-admin", "flow-member"]])
def test_the_setup_leaves_the_first_administrator_flow_admin_alone(
    tmp_path: Path, held: list[str]
) -> None:
    """A role given to the first administrator by hand is replaced, never
    joined: the person holds exactly one role of Flow after the setup."""
    kc = RealmWithPersons()
    desired = _desired(tmp_path, first_admin=ADMIN)
    assert _run(kc, desired)[0] == 0
    kc.mappings[kc.by_user(ADMIN)["id"]] = [copy.deepcopy(r) for r in kc.roles if r["name"] in held]
    code, lines = _run(kc, desired)
    assert code == 0, lines
    assert kc.roles_of(ADMIN) == {"flow-admin"}
    assert check_person_roles(kc.get, REALM, ADMIN) == []
    writes = kc.writes
    assert _run(kc, desired)[0] == 0
    assert kc.writes == writes


def test_a_person_with_two_roles_is_listed_as_a_conflict_and_can_be_set(
    realm: RealmWithPersons,
) -> None:
    """One person with two roles of Flow (given by hand before) does not stop
    the list; persons set gives it one role again."""
    persons = _persons(realm)
    persons.add("anna", "flow-author")
    persons.add("ben", "flow-member")
    pid = realm.by_user("anna")["id"]
    realm.mappings[pid] += [copy.deepcopy(r) for r in realm.roles if r["name"] == "flow-admin"]
    rows = {r[0]: r for r in persons.listing()}
    assert rows["anna"][2:] == ("flow-admin,flow-author", "aktiv")
    assert rows["ben"][2:] == ("flow-member", "aktiv")
    with pytest.raises(idp_persons.PersonError, match="more than one role"):
        persons.set("anna", None)
    change = persons.set("anna", "flow-reviewer")
    assert (change.role_before, change.role_after) == ("flow-admin,flow-author", "flow-reviewer")
    assert realm.roles_of("anna") == {"flow-reviewer"}
    assert realm.logouts == [pid]
    removed = persons.remove("ben")
    assert removed.role_before == "flow-member"


def test_the_list_pages_through_every_person(
    realm: RealmWithPersons, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(idp_persons, "LIST_PAGE", 2)
    persons = _persons(realm)
    for n in range(5):
        persons.add(f"p{n}", "flow-member")
    listed = [r[0] for r in persons.listing()]
    assert listed == sorted([ADMIN, *(f"p{n}" for n in range(5))])
    pages = [c for c in realm.calls if c[0] == "GET" and "max=2" in c[1]]
    assert len(pages) == 4  # noqa: PLR2004 - six persons, two per page, one empty page


def test_the_order_of_redirect_addresses_the_idp_answers_is_no_change() -> None:
    """The IdP keeps redirect addresses as a set and may answer them in another
    order; the setup does not report that as a change it could not apply."""
    want = {"redirectUris": ["https://a.test/1", "https://a.test/2"], "webOrigins": ["+"]}
    have = {"redirectUris": ["https://a.test/2", "https://a.test/1"], "webOrigins": ["+"]}
    assert idp_setup._client_diff(have, want) == []
    have["redirectUris"] = ["https://a.test/2"]
    assert idp_setup._client_diff(have, want) != []
