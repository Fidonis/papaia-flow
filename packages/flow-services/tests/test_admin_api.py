"""The administration pages of the console over the API (FLOW-063; FL-10,
FL-34, FL-37, FL-40; FLO-12-A1/A3/A5, FLO-55-A3/A5, PLT-63-A1/A5).

The first part needs no database; the API part needs ``FLOW_TEST_DSN``
(``make test-db``).
"""

from __future__ import annotations

import asyncio
import json
import socket
import uuid
from types import SimpleNamespace
from typing import Any

import pytest
from api_support import ApiRig, api_rig, auth
from engine_support import dsn, run  # noqa: F401 - fixture
from papaia_kit._resources import contract_dir

from papaia_flow_release.environment import ConnectionBinding
from papaia_flow_services import admin_api, connected_services, console_shell, doctor
from papaia_flow_services.api import OPERATIONS, PREFIX, FlowApi, audit_page
from papaia_flow_services.problems import ApiError

SECRET = "pw-Admin-Page-7f3a1c"  # noqa: S105 - test value, never a real secret
ADMIN_PAGES = (
    "/admin/connections",
    "/admin/emergency-stop",
    "/admin/settings",
    "/admin/service-accounts",
    "/audit",
)


# -- without a database ------------------------------------------------------------------


def test_the_pages_are_reading_operations_with_their_rights() -> None:
    ops = {op.name: op for op in OPERATIONS}
    assert ops["admin_connections"].action == ops["set_secret"].action  # flow-admin only
    assert ops["admin_emergency_stop"].action == ops["set_switch"].action
    assert ops["editor_connections"].action == ops["create_start_draft"].action
    assert ops["editor_directory"].action == ops["create_start_draft"].action
    for name in (
        "admin_connections",
        "admin_emergency_stop",
        "editor_connections",
        "editor_directory",
    ):
        assert not ops[name].writes
        assert ops[name].method == "GET"


ROWS = [
    {
        "name": "crm",
        "version": 1,
        "state": "approved",
        "folder": "/sales",
        "provider": "http",
        "effect": "read",
        "hosts": ["crm.example.org:443"],
        "data_class": "internal",
        "config": {"registry": "x"},
    },
    {
        "name": "crm",
        "version": 2,
        "state": "proposed",
        "folder": "/sales",
        "provider": "http",
        "effect": "read",
        "hosts": ["crm2.example.org:443"],
        "data_class": "internal",
        "config": {},
    },
    {
        "name": "hr",
        "version": 1,
        "state": "proposed",
        "folder": "/hr",
        "provider": "http",
        "effect": "write",
        "hosts": ["hr.example.org"],
        "data_class": "employee",
        "config": {},
    },
]


def test_the_connection_list_names_state_and_shares_and_nothing_secret() -> None:
    rights = {"crm": [{"id": 4, "kind": "group", "subject": "/flow/sales", "created_by": "P-adm"}]}
    listed = admin_api.overview(ROWS, rights)
    assert [(c["name"], c["in_force"], c["latest"], c["state"]) for c in listed] == [
        ("crm", 1, 2, "proposed"),
        ("hr", None, 1, "proposed"),
    ]
    assert listed[0]["use_rights"] == [{"id": 4, "kind": "group", "subject": "/flow/sales"}]
    assert listed[0]["hosts"] == ["crm2.example.org:443"]
    assert all("config" not in c and "value" not in c for c in listed)


def test_the_editor_is_offered_connections_in_force_of_the_folder_the_person_may_use() -> None:
    """FLO-12-A1: shared with Anna's folder, usable by Anna."""
    assert admin_api.usable(ROWS, "/sales/leads", lambda _n: True) == [
        {"name": "crm", "provider": "http", "effect": "read"}
    ]
    assert admin_api.usable(ROWS, "/sales", lambda n: n != "crm") == []
    assert admin_api.usable(ROWS, "/hr", lambda _n: True) == []  # not yet approved
    assert admin_api.usable(ROWS, "/other", lambda _n: True) == []


def test_connections_of_the_installation_file_are_offered_by_right() -> None:
    """The shared directory of the delivery is declared in the file, not as an object."""
    bindings = {
        "files": ConnectionBinding("files", "files@1"),
        str(ROWS[0]["name"]): ConnectionBinding(str(ROWS[0]["name"]), "http@1"),
    }
    assert admin_api.installed(bindings, ROWS, lambda _n: True) == [
        {"name": "files", "provider": "files", "effect": ""}
    ]
    assert admin_api.installed(bindings, ROWS, lambda _n: False) == []


def test_the_audit_trail_is_newest_first_and_filtered() -> None:
    rows: list[dict[str, Any]] = [
        {"action": "kill_on", "actor": "P-dana", "run_id": None},
        {"action": "retry", "actor": "P-ben", "run_id": 7},
        {"action": "kill_off", "actor": "P-dana", "run_id": None},
    ]
    assert [r["action"] for r in audit_page(rows, {})] == ["kill_off", "retry", "kill_on"]
    assert [r["action"] for r in audit_page(rows, {"actor": "P-dana"})] == ["kill_off", "kill_on"]
    assert audit_page(rows, {"actor": "P-dana", "action": "kill_on", "limit": "1"}) == [rows[0]]
    for bad in (
        {"limit": "0"},
        {"limit": "x"},
        {"limit": "1001"},
        {"actor": ""},
        {"action": "a" * 201},
    ):
        with pytest.raises(ApiError):
            audit_page(rows, bad)


def _closed_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def test_the_services_page_and_the_diagnosis_command_show_the_same_states(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """FLO-12-A3: a stand-in with one failing service (the model gateway at
    an address nobody listens on) is "Gestört" with its reason, the same on
    the page (flow-api's report) and in ``flow-doctor --services``."""
    env = {
        "PAPAIA_MODE": "standalone",
        "FLOW_LLM_GATEWAY_URL": f"http://127.0.0.1:{_closed_port()}/v1",
        "FLOW_LLM_GATEWAY_KEY_FILE": "/run/secrets/gateway-key",
    }
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    assert doctor.main(["--services"]) == 1
    printed = capsys.readouterr().out.strip().splitlines()
    from_command = json.loads(printed[-1])
    api = SimpleNamespace(
        stack=False,
        environment=SimpleNamespace(model_gateway=True),
        core_preference=False,
        service_urls=connected_services.addresses(env, stack=False),
        service_reach=connected_services.reachable,
    )
    on_page = asyncio.run(FlowApi.services_report(api))  # type: ignore[arg-type]
    assert on_page == from_command
    states = {s["id"]: s["state"] for s in on_page["services"]}
    assert states["model_gateway"] == "disturbed"
    assert {states[k] for k in states if k != "model_gateway"} <= {"not_connected", "absent"}
    gateway = next(s for s in on_page["services"] if s["id"] == "model_gateway")
    assert gateway["reason"] == {
        "code": "unreachable",
        "de": "Die Adresse antwortet nicht",
        "en": "The address does not answer",
    }
    assert gateway["text"]["de"] == "Modell-Gateway: Gestört. Die Adresse antwortet nicht."
    assert "127.0.0.1" not in json.dumps(on_page)  # a reason never names the address
    assert any(line.startswith("disturbed") for line in printed)


def test_a_service_that_answers_is_connected() -> None:
    async def body() -> dict[str, Any]:
        server = await asyncio.start_server(lambda _r, w: w.close(), "127.0.0.1", 0)
        port = server.sockets[0].getsockname()[1]
        async with server:
            return await connected_services.diagnose_env(
                {"FLOW_PREFS_URL": f"http://127.0.0.1:{port}"}, stack=True
            )

    found = asyncio.run(body())
    assert found == connected_services.report(stack=True, model_gateway=False, prefs=True)
    assert asyncio.run(connected_services.reachable("not a url")) == "invalid_address"


# -- the frame ---------------------------------------------------------------------------


def _shell(path: str, catalog: Any = None) -> dict[str, Any]:
    shell = console_shell.shell_input(
        path=path,
        lang="de",
        setting="browser",
        appearance="light",
        sidebar="pinned",
        name="Dana",
        roles=("flow-admin",),
        csrf="c" * 32,
        catalog=catalog,
        installation="papaia",
        title=console_shell.texts("de")[console_shell.title_key(path)],
    )
    return dict(shell.document)


def test_the_emergency_stop_is_the_first_entry_of_the_administration() -> None:
    """PLT-63-A5, FLO-12: the group "Verwaltung" and the titles of its pages."""
    groups = _shell("/admin/emergency-stop")["nav"]["groups"]
    admin = next(g for g in groups if g["label"] == "Verwaltung")
    assert [(i["label"], i["href"]) for i in admin["items"]] == [
        ("Not-Aus", "/admin/emergency-stop"),
        ("Einstellungen", "/admin/settings"),
        ("Verbindungen", "/admin/connections"),
        ("Dienstkonten", "/admin/service-accounts"),
        ("Audit-Log", "/admin/audit"),
    ]
    assert console_shell.nav_current("/admin/settings/services") == "/admin/settings"
    assert console_shell.texts("de")[console_shell.title_key("/admin/settings/services")] == (
        "Angebundene Dienste"
    )
    assert console_shell.texts("en")[console_shell.title_key("/me")] == "My area"
    assert console_shell.nav_current("/runs/42") == "/runs"


def test_administration_pages_lead_back_to_the_manager_in_the_stack() -> None:
    """PLT-63-A1: the breadcrumb "Zurück zu Manager" on every administration page."""
    reference = json.loads(
        (contract_dir() / "shell" / "inputs" / "rs-anna-de-light.json").read_text("utf-8")
    )
    catalog = reference["catalog"]
    manager = next(e for e in catalog["services"] if e["id"] == "manager")
    for path in ("/admin/emergency-stop", "/admin/connections", "/admin/settings/services"):
        assert _shell(path, catalog)["page"]["back"] == {
            "module": "manager",
            "href": manager["ui"][0]["public_url"],
        }
    assert "back" not in _shell("/workflows", catalog)["page"]
    assert "back" not in _shell("/admin/connections")["page"]  # standalone: no Manager
    without = {**catalog, "services": [e for e in catalog["services"] if e["id"] != "manager"]}
    assert "back" not in _shell("/admin/connections", without)["page"]


# -- over the API ------------------------------------------------------------------------


async def _get(r: ApiRig, path: str, *roles: str, sub: str = "cem", **kw: Any) -> Any:
    return await r.http.get(PREFIX + path, headers=auth(*roles, sub=sub, **kw))


async def _post(r: ApiRig, path: str, body: Any, *roles: str, sub: str = "dana") -> Any:
    return await r.http.post(
        PREFIX + path, json=body, headers=auth(*roles, sub=sub, key=str(uuid.uuid4()))
    )


def test_a_person_without_the_administration_role_gets_403_on_every_page(
    dsn: str,  # noqa: F811
) -> None:
    """FLO-12-A5, FLO-55-A5."""

    async def body() -> None:
        async with api_rig(dsn) as r:
            for path in ADMIN_PAGES:
                for role in ("flow-user", "flow-author", "flow-reviewer"):
                    answer = await _get(r, path, role)
                    assert answer.status_code == 403, (path, role, answer.text)  # noqa: PLR2004
            # An operator without a binding at the root may not stop Flow.
            answer = await _get(r, "/admin/emergency-stop", "flow-operator", groups=())
            assert answer.status_code == 403, answer.text  # noqa: PLR2004
            refused = await _post(
                r,
                "/switches",
                {"scope": "folder:/demo", "on": True, "reason": "x"},
                "flow-user",
                sub="cem",
            )
            assert refused.status_code == 403  # noqa: PLR2004
            for path in ADMIN_PAGES:
                answer = await _get(r, path + "?x=1", "flow-admin", sub="dana")
                assert answer.json()["code"] == "FLOW-API-INVALID-REQUEST", path

    run(body())


def test_a_shared_connection_is_offered_in_the_editor_and_its_secret_in_no_answer(
    dsn: str,  # noqa: F811
) -> None:
    """FLO-12-A1: Dana creates a connection with a secret and shares it with
    Anna's folder; Anna can choose it in the editor; the test value is in no
    answer of the run."""

    async def body() -> None:
        answers: list[str] = []

        async def keep(answer: Any) -> Any:
            answers.append(answer.text)
            return answer

        async with api_rig(dsn, shipped=("http",)) as r:
            spec = {
                "name": "crm-read",
                "contract": "http@1",
                "provider": "http",
                "effect": "read",
                "hosts": ["crm.example.org:443"],
                "data_class": "internal",
                "folder": "/demo",
            }
            created = await keep(await _post(r, "/connections", spec, "flow-admin", sub="dana"))
            assert created.status_code == 201, created.text  # noqa: PLR2004
            version = created.json()["version"]
            approved = await keep(
                await _post(
                    r,
                    f"/connections/crm-read/versions/{version}/decision",
                    {"slot": "admin", "decision": "approve", "reason": "checked"},
                    "flow-admin",
                    sub="erik",
                )
            )
            assert approved.json()["state"] == "approved", approved.text
            secret = await keep(
                await _post(
                    r,
                    "/connections/crm-read/secrets",
                    {"name": "token", "value": SECRET},
                    "flow-admin",
                )
            )
            assert secret.status_code == 200, secret.text  # noqa: PLR2004
            shared = await keep(
                await _post(
                    r,
                    "/connections/crm-read/use-rights",
                    {"kind": "person", "subject": "P-anna"},
                    "flow-admin",
                )
            )
            assert shared.status_code == 201, shared.text  # noqa: PLR2004
            page = await keep(await _get(r, "/admin/connections", "flow-admin", sub="dana"))
            assert page.status_code == 200, page.text  # noqa: PLR2004
            listed = {c["name"]: c for c in page.json()["connections"]}
            assert listed["crm-read"]["in_force"] == version
            assert listed["crm-read"]["use_rights"][0]["subject"] == "P-anna"
            # The display name of the directory, "" without one (round 2, no. 13).
            assert isinstance(listed["crm-read"]["use_rights"][0]["name"], str)
            offered = await keep(
                await _get(r, "/editor/connections?folder=/demo", "flow-author", sub="anna")
            )
            assert offered.status_code == 200, offered.text  # noqa: PLR2004
            assert [c["name"] for c in offered.json()["connections"]] == ["crm-read"]
            # Ben has no right of use: nothing is offered to him.
            other = await keep(
                await _get(r, "/editor/connections?folder=/demo", "flow-author", sub="ben")
            )
            assert other.json()["connections"] == []
            # Who decides by name (round 2, no. 4): an author finds persons and
            # groups and the names of ids; bounds are refused, a member is not let in.
            persons = await keep(
                await _get(r, "/editor/directory?kind=persons&q=an", "flow-author", sub="anna")
            )
            assert persons.status_code == 200, persons.text  # noqa: PLR2004
            assert all(set(p) == {"id", "display"} for p in persons.json()["persons"])
            assert all("@" not in p["display"].split(" (")[0] for p in persons.json()["persons"])
            groups = await _get(r, "/editor/directory?kind=groups&q=fl", "flow-author", sub="anna")
            assert isinstance(groups.json()["groups"], list), groups.text
            named = await _get(
                r, "/editor/directory?kind=persons&ids=P-anna", "flow-author", sub="anna"
            )
            assert named.status_code == 200, named.text  # noqa: PLR2004
            for bad in ("q=a", "kind=roles&q=ab", "kind=groups&ids=x", "q=ab&other=1"):
                refused = await _get(r, f"/editor/directory?{bad}", "flow-author", sub="anna")
                assert refused.status_code in (400, 422), (bad, refused.text)
            member = await _get(r, "/editor/directory?q=an", "flow-user", sub="ben", groups=())
            assert member.status_code in (403, 404), member.text
            for bad in ("demo", "/demo?x", "/" + "a" * 300):
                refused = await _get(r, f"/editor/connections?folder={bad}", "flow-author")
                assert refused.status_code in (400, 422), (bad, refused.text)
            for path in (
                "/connections",
                "/connections/crm-read",
                "/connections/crm-read/secrets",
                "/admin/settings",
                "/audit",
            ):
                await keep(await _get(r, path, "flow-admin", sub="dana"))
            assert all(SECRET not in text for text in answers)
            stored = await r.env.pool.fetch(
                "SELECT answer::text AS t FROM flow_api.commands"
                " UNION ALL SELECT body FROM flow_gov.chain"
            )
            assert all(SECRET not in row["t"] for row in stored)

    run(body())


def test_the_settings_name_a_person_directory_that_was_never_filled(dsn: str) -> None:  # noqa: F811
    """ADR 0061: without a person ever recorded nobody is notified and ids
    stand in place of names; the administration reads it on the page, not in
    the log of flow-control alone."""

    async def body() -> None:
        async with api_rig(dsn) as r:

            async def line() -> dict[str, Any]:
                got = await _get(r, "/admin/settings", "flow-admin", sub="dana")
                assert got.status_code == 200, got.text  # noqa: PLR2004
                services = got.json()["connected_services"]["services"]
                found: dict[str, Any] = next(s for s in services if s["id"] == "directory")
                return found

            empty = await line()
            assert empty["state"] == "not_configured"
            assert empty["text"]["de"] == (
                "Personenverzeichnis: Nicht eingerichtet. Benachrichtigungen erreichen"
                " niemanden, und statt Namen stehen Kennungen da."
            )
            await r.env.pool.execute(
                "INSERT INTO flow_directory.persons"
                " (person_id, external_id, user_name, active, source, display_name)"
                " VALUES ('P-nora', 'P-nora', 'nora', true, 'idp', 'Nora Beispiel')"
            )
            assert (await line())["state"] == "connected"
            # The page of every signed-in person and the diagnosis command stay as they are.
            everyone = await _get(r, "/services", "flow-user", sub="uwe")
            assert all(s["id"] != "directory" for s in everyone.json()["services"])

    run(body())


def test_the_emergency_stop_page_shows_the_switches_and_clearing_needs_a_reason(
    dsn: str,  # noqa: F811
) -> None:
    """FLO-55-A3: setting and clearing name a reason (AR-48); both are in the audit trail."""

    async def body() -> None:
        async with api_rig(dsn) as r:
            await r.apply()
            on = await _post(
                r,
                "/switches",
                {"scope": "folder:/demo", "on": True, "reason": "incident"},
                "flow-admin",
            )
            assert on.status_code == 200, on.text  # noqa: PLR2004
            page = await _get(r, "/admin/emergency-stop", "flow-admin", sub="dana")
            assert page.status_code == 200, page.text  # noqa: PLR2004
            assert page.json()["switches"] == ["folder:demo"]
            assert page.json()["stopped"] is False
            # Since when, by whom and why (ADR 0225): from the audit.
            [detail] = page.json()["details"]
            assert detail["scope"] == "folder:demo"
            assert detail["reason"] == "incident"
            assert detail["at"] is not None
            off = {"scope": "folder:/demo", "on": False}
            refused = await _post(r, "/switches", off, "flow-admin")
            assert refused.json()["code"] == "FLOW-API-INVALID-REQUEST"
            extra = await _post(r, "/switches", {**off, "reason": "x", "by": "me"}, "flow-admin")
            assert extra.json()["code"] == "FLOW-API-INVALID-REQUEST"
            cleared = await _post(r, "/switches", {**off, "reason": "checked"}, "flow-admin")
            assert cleared.status_code == 200, cleared.text  # noqa: PLR2004
            trail = await _get(r, "/audit?actor=P-dana", "flow-admin", sub="dana")
            assert [(a["action"], a["reason"]) for a in trail.json()["audit"]][:2] == [
                ("kill_off", "checked"),
                ("kill_on", "incident"),
            ]
            assert (await _get(r, "/audit", "flow-auditor", sub="aud")).status_code == 200  # noqa: PLR2004

    run(body())
