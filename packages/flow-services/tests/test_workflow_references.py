"""Which workflows use a Studio app or an operation of the catalog (issue 289,
ADR 0234).

The first part needs no database. The API part needs ``FLOW_TEST_DSN``
(``make test-db``); its persons are not in the rig's group that owns the
root, so only their own bindings decide what they see.
"""

from __future__ import annotations

import uuid
from pathlib import Path
from typing import Any

import catalog_support as cs
from api_support import ApiRig, add_folders, api_rig, auth
from engine_support import dsn, run  # noqa: F401 - fixture
from test_catalog_rest_links import _approve, _paths

from papaia_flow_access.matrix import Action
from papaia_flow_access.model import FolderRole, SubjectKind
from papaia_flow_definition.strict_yaml import load
from papaia_flow_services import references_api, relay_routes
from papaia_flow_services.api import OPERATIONS, PREFIX
from papaia_flow_services.service_accounts import ServiceAccountRights

APPROVAL = """\
apiVersion: flow.papaia/v1beta1
kind: Workflow
metadata:
  name: {name}
  folder: {folder}
  title: {title}
spec:
  data_class: internal
  run_as: {{mode: service, identity: svc-flow-demo}}
  triggers:
    - {{id: start, type: manual@1}}
  steps:
    - id: check
      type: switch@1
      cases:
        - when: "${{true}}"
          steps:
            - id: release
              title: Approve the purchase
              type: approval@1
              assignees: {{persons: [P-ben]}}
              studio_app: {{app_ref: {app}}}
              outcomes: [approved, rejected]
    - id: done
      type: end@1
      outcome: succeeded
"""
ASSIGN = """\
apiVersion: flow.papaia/v1beta1
kind: Workflow
metadata: {{name: {name}, folder: {folder}}}
spec:
  data_class: personal
  compliance:
    purpose: Give orders to drivers
    legal_basis: contract
    data_subjects: [customers]
    retention: {{class: default}}
  run_as: {{mode: caller, identity: svc-flow-demo}}
  triggers:
    - id: start
      type: manual@1
      input_schema:
        type: object
        required: [order]
        additionalProperties: false
        properties:
          order: {{type: string, maxLength: 2048}}
  steps:
    - id: fixed
      title: Give the order to the driver
      type: studio_api/assign_entry@1
      input: {{app: dispatch, table: orders, entry: "${{trigger.data.order}}", person: p-7}}
    - id: computed
      type: studio_api/assign_entry@1
      input:
        app: "${{entryLink(trigger.data.order).app}}"
        table: orders
        entry: "${{entryLink(trigger.data.order).entry}}"
        person: p-7
"""


def _approval(name: str, folder: str, app: str = "purchase-app", title: str = "") -> str:
    return APPROVAL.format(name=name, folder=folder, app=app, title=title or name)


# -- without a database ----------------------------------------------------------------


def test_the_routes_read_only_and_name_the_right_to_see_a_workflow() -> None:
    ops = {op.name: op for op in OPERATIONS}
    for name in ("list_app_workflows", "list_operation_workflows"):
        assert ops[name].method == "GET" and not ops[name].writes
        assert ops[name].action == Action.VIEW_WORKFLOW


def test_the_relay_forwards_both_routes_to_studio_only() -> None:
    routes = {(r.method, r.path): r for r in relay_routes.ROUTES}
    for path in (
        "/studio-apps/{app}/workflows",
        "/catalog-operations/{entry}/{operation}/workflows",
    ):
        assert routes[("GET", path)].callers == {relay_routes.STUDIO}
    assert relay_routes.PARAMETERS["app"].fullmatch("purchase-app:v2")
    assert not relay_routes.PARAMETERS["app"].fullmatch("a/b")
    assert relay_routes.PARAMETERS["entry"].fullmatch("studio.api")
    assert not relay_routes.PARAMETERS["operation"].fullmatch("..%2F")


def test_the_step_type_of_an_operation_follows_the_derivation_of_the_catalog() -> None:
    assert references_api.operation_prefix("studio.api", "assign_entry") == (
        "studio_api/assign_entry"
    )
    assert references_api.operation_prefix("apps.api", "Assign-Entry") == "apps_api/assign_entry"
    # An entry or operation the catalog derives no action from: nobody uses it.
    assert references_api.operation_prefix("9studio", "assign_entry") is None
    assert references_api.operation_prefix("studio.api", "--") is None


def test_steps_of_an_app_are_found_in_branches() -> None:
    data = load(_approval("w", "a")).data
    assert references_api.app_steps(data, "purchase-app") == [
        {
            "id": "release",
            "title": "Approve the purchase",
            "type": "approval@1",
            "via": "studio_app",
        }
    ]
    assert references_api.app_steps(data, "other-app") == []


def test_steps_of_an_operation_name_only_a_fixed_app() -> None:
    data = load(ASSIGN.format(name="w", folder="a")).data
    steps = references_api.operation_steps(data, "studio_api/assign_entry")
    assert [(s["id"], s["title"], s["app"]) for s in steps] == [
        ("fixed", "Give the order to the driver", "dispatch"),
        ("computed", "computed", None),
    ]
    assert references_api.operation_steps(data, "apps_api/assign_entry") == []


# -- over the API (FLOW_TEST_DSN) -----------------------------------------------------


def _anna(*roles: str) -> dict[str, str]:
    return auth(*(roles or ("flow-user",)), sub="anna", groups=())


async def _get(r: ApiRig, path: str, headers: dict[str, str]) -> tuple[int, Any]:
    answer = await r.http.get(PREFIX + path, headers=headers)
    return answer.status_code, answer.json()


async def _setup(r: ApiRig, tmp_path: Path) -> None:
    """Anna may run the workflows of /a; /c is not hers. The catalog has
    Studio's entry with the REST operation assign_entry (ADR 0227)."""
    await add_folders(r.env.pool, ("/a", "/c"))
    access = r.api.access
    # A folder takes further bindings once it has two owners.
    for folder, owners in (("/a", ("P-o1", "P-o2")), ("/c", ("P-o3", "P-o4"))):
        for owner in owners:
            await access.bind(SubjectKind.PERSON, owner, folder, FolderRole.OWNER, "dev", "rig")
    await access.bind(SubjectKind.PERSON, "P-anna", "/a", FolderRole.RUNNER, "dev", "rig")
    await ServiceAccountRights(r.env.pool).grant(
        "svc-flow-demo", "use", "person", "P-anna", "dev", actor="rig"
    )
    studio = cs.rest_entry(
        "studio.api",
        provider="papaia-studio",
        audience="papaia-studio",
        address="https://papaia-studio-gateway:8443",
    )
    catalog = cs.write(tmp_path / "platform" / "services.json", studio)
    await _paths(r, catalog).scan()
    await _approve(r, "studio-api")
    await r.apply(_approval("purchase", "a", title="Order a purchase"), state="active")
    await r.apply(_approval("purchase-draft", "a"), state="draft")
    await r.apply(_approval("other-app", "a", app="other-app"), state="draft")
    await r.apply(_approval("secret-purchase", "c"), state="draft")
    await r.apply(ASSIGN.format(name="dispatch", folder="a"), state="draft")
    await r.apply(ASSIGN.format(name="secret-dispatch", folder="c"), state="draft")


def test_the_workflows_of_an_app_are_those_the_person_may_see(dsn: str, tmp_path: Path) -> None:  # noqa: F811
    async def body() -> None:
        async with api_rig(dsn) as r:
            await _setup(r, tmp_path)
            status, out = await _get(r, "/studio-apps/purchase-app/workflows", _anna())
            assert status == 200, out  # noqa: PLR2004
            assert out["app"] == "purchase-app" and out["truncated"] is False
            listed = {w["workflow"]: w for w in out["workflows"]}
            # Nothing of /c, not even its name.
            assert sorted(listed) == ["purchase", "purchase-draft"]
            assert "secret" not in str(out)
            assert listed["purchase"] | {"steps": None} == {
                "workflow": "purchase",
                "title": "Order a purchase",
                "folder": "/a",
                "status": "active",
                "has_active": True,
                "steps": None,
            }
            assert listed["purchase"]["steps"] == [
                {
                    "id": "release",
                    "title": "Approve the purchase",
                    "type": "approval@1",
                    "via": "studio_app",
                }
            ]
            assert (listed["purchase-draft"]["status"], listed["purchase-draft"]["has_active"]) == (
                "draft",
                False,
            )
            # The owners of /c see their workflow.
            owner = auth("flow-author", sub="o3", groups=())
            status, out = await _get(r, "/studio-apps/purchase-app/workflows", owner)
            assert [w["workflow"] for w in out["workflows"]] == ["secret-purchase"]
            # An app nobody uses is an empty list, never 404.
            status, out = await _get(r, "/studio-apps/nobody-app/workflows", _anna())
            assert (status, out["workflows"]) == (200, [])

    run(body())


def test_the_workflows_of_an_operation_name_the_fixed_app(dsn: str, tmp_path: Path) -> None:  # noqa: F811
    async def body() -> None:
        async with api_rig(dsn) as r:
            await _setup(r, tmp_path)
            path = "/catalog-operations/studio.api/assign_entry/workflows"
            status, out = await _get(r, path, _anna())
            assert status == 200, out  # noqa: PLR2004
            assert (out["entry"], out["operation"]) == ("studio.api", "assign_entry")
            (item,) = out["workflows"]
            assert item["workflow"] == "dispatch" and item["folder"] == "/a"
            assert [(s["id"], s["via"], s["app"]) for s in item["steps"]] == [
                ("fixed", "operation", "dispatch"),
                ("computed", "operation", None),
            ]
            status, out = await _get(
                r, "/catalog-operations/studio.api/list_tasks/workflows", _anna()
            )
            assert (status, out["workflows"]) == (200, [])
            status, out = await _get(r, "/catalog-operations/9x/assign_entry/workflows", _anna())
            assert (status, out["workflows"]) == (200, [])

    run(body())


def test_odd_ids_and_queries_are_refused(dsn: str, tmp_path: Path) -> None:  # noqa: F811
    async def body() -> None:
        async with api_rig(dsn) as r:
            for path in (
                "/studio-apps/purchase-app/workflows?limit=5",
                "/studio-apps/" + "a" * 129 + "/workflows",
                "/catalog-operations/studio.api/-x/workflows",
            ):
                status, out = await _get(r, path, _anna())
                assert (status, out["code"]) == (400, "FLOW-API-INVALID-REQUEST"), path
            # A service account sees no workflow of a folder either.
            service = auth("flow-user", sub="svc-x", person="", key=str(uuid.uuid4()))
            status, out = await _get(r, "/studio-apps/purchase-app/workflows", service)
            assert status in {200, 403}, out
            if status == 200:  # noqa: PLR2004
                assert out["workflows"] == []

    run(body())
