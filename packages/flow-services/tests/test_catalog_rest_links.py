"""REST operations of the platform catalog in the registry (ADR 0227): an
approved REST action runs only as a person, flow-control knows what goes
with its call, and a definition cannot set the class of the run. Needs
``FLOW_TEST_DSN``."""

from __future__ import annotations

import uuid
from pathlib import Path
from typing import Any

import catalog_support as cs
from api_support import ApiRig, api_rig, auth
from engine_support import dsn, run  # noqa: F401 - fixture

from papaia_flow_contract import link
from papaia_flow_services import file_paths, links, platform_catalog
from papaia_flow_services.api import PREFIX
from papaia_flow_services.api_store import Deployments
from papaia_flow_services.commands import LocalControl

ENTRY = "0b9d4c1e-5f7a-4c3b-9e2d-1a2b3c4d5e6f"
ASSIGN_FLOW = """\
apiVersion: flow.papaia/v1beta1
kind: Workflow
metadata: {name: assign-order, folder: demo}
spec:
  data_class: personal
  run_as: {mode: caller, identity: svc-flow-dispatch}
  triggers:
    - {id: start, type: manual@1}
  steps:
    - id: assign
      type: apps_api/assign_entry@1
      input: {app: dispatch, table: orders, entry: %s, person: p-7%s}
"""


def _links(r: ApiRig) -> links.Links:
    control = r.api.control
    assert isinstance(control, LocalControl)  # noqa: S101 - the rig builds it
    return control.links


def _paths(r: ApiRig, catalog: Path) -> file_paths.FilePaths:
    control = r.api.control
    assert isinstance(control, LocalControl)  # noqa: S101 - the rig builds it

    async def registry() -> object:
        return await control._registry()  # noqa: SLF001 - the planning registry

    async def environment() -> object:
        return control.environment

    return file_paths.FilePaths(
        r.env.pool,
        Deployments(r.env.pool),
        r.registry,
        registry,  # type: ignore[arg-type]
        environment,  # type: ignore[arg-type]
        (),
        links=control.links,
        catalog=platform_catalog.PlatformCatalog(catalog),
    )


async def _approve(r: ApiRig, addon: str) -> None:
    shown = (await r.http.get(f"{PREFIX}/links/{addon}", headers=auth("flow-user"))).json()
    answer = await r.http.post(
        f"{PREFIX}/links/{addon}/decision",
        json={
            "decision": "approve",
            "reason": "checked",
            "declaration_digest": shown["decision_digest"],
        },
        headers=auth("flow-reviewer", sub="rev", key=str(uuid.uuid4())),
    )
    assert answer.status_code == 200, answer.text  # noqa: PLR2004


async def _plan(r: ApiRig, text: str) -> Any:
    return await r.http.post(
        PREFIX + "/workflows/plan", json={"definition": text}, headers=auth("flow-author")
    )


def test_a_rest_operation_runs_only_as_a_person(dsn: str, tmp_path: Path) -> None:  # noqa: F811
    async def body() -> None:
        async with api_rig(dsn) as r:
            catalog = cs.write(tmp_path / "platform" / "services.json", cs.rest_entry())
            assert await _paths(r, catalog).scan() == {"link.proposed": 1}
            await _approve(r, "apps-api")
            refusal = _links(r).refusal
            assert await refusal("apps_api", "assign_entry", "personal", "caller") == ""
            assert await refusal("apps_api", "assign_entry", "personal", "owner") == ""
            # A run as a service identity never calls it, whatever the IdP allows.
            assert await refusal("apps_api", "assign_entry", "personal", "service") == (
                "link_person"
            )
            assert await refusal("apps_api", "list_tasks", "personal", "service") == "link_person"
            assert link.REFUSAL_CODES["link_person"] == "FLOW-LINK-PERSON-ONLY"
            # The data class limit of the operation holds as for every action.
            assert await refusal("apps_api", "assign_entry", "confidential", "caller") == (
                "link_data_class"
            )

    run(body())


def test_an_entry_for_service_identities_gives_no_rest_call(dsn: str, tmp_path: Path) -> None:  # noqa: F811
    async def body() -> None:
        async with api_rig(dsn) as r:
            entry = cs.rest_entry(identity=["service"])
            catalog = cs.write(tmp_path / "platform" / "services.json", entry)
            await _paths(r, catalog).scan()
            await _approve(r, "apps-api")
            refusal = _links(r).refusal
            assert await refusal("apps_api", "assign_entry", "personal", "service") == (
                "link_person"
            )

    run(body())


def test_flow_control_knows_what_goes_with_the_call(dsn: str, tmp_path: Path) -> None:  # noqa: F811
    async def body() -> None:
        async with api_rig(dsn) as r:
            catalog = cs.write(
                tmp_path / "platform" / "services.json", cs.rest_entry(), cs.entry("probe.items")
            )
            await _paths(r, catalog).scan()
            handover = _links(r).handover
            # Nothing before the approval.
            assert await handover("apps_api", "assign_entry") == {}
            await _approve(r, "apps-api")
            await _approve(r, "probe-items")
            assert await handover("apps_api", "assign_entry") == {
                "server": "apps-api",
                "run_fields": ["data_class"],
            }
            assert await handover("apps_api", "list_tasks") == {
                "server": "apps-api",
                "run_fields": [],
            }
            # A tool call and an unknown action get nothing.
            assert await handover("probe_items", "read_item") == {}
            assert await handover("apps_api", "drop_all") == {}
            assert await handover(None, None) == {}

    run(body())


def test_a_definition_cannot_set_the_class_of_the_run(dsn: str, tmp_path: Path) -> None:  # noqa: F811
    async def body() -> None:
        async with api_rig(dsn) as r:
            catalog = cs.write(tmp_path / "platform" / "services.json", cs.rest_entry())
            await _paths(r, catalog).scan()
            await _approve(r, "apps-api")
            planned = await _plan(r, ASSIGN_FLOW % (ENTRY, ""))
            assert planned.status_code == 200, planned.text  # noqa: PLR2004
            assert planned.json()["ok"] is True, planned.text
            assert planned.json()["capabilities"] == ["tool:apps_api/assign_entry:write"]
            refused = await _plan(r, ASSIGN_FLOW % (ENTRY, ", data_class: public"))
            assert refused.status_code == 200, refused.text  # noqa: PLR2004
            assert refused.json()["ok"] is False
            issues = refused.json()["issues"]
            assert issues, refused.text
            assert any("data_class" in (i["path"] + i["message"]) for i in issues), issues

    run(body())


EXAMPLE = Path(__file__).resolve().parents[3] / "docs" / "examples" / "assign-entry.workflow.yaml"


def test_the_example_plans_against_an_entry_of_studio(dsn: str, tmp_path: Path) -> None:  # noqa: F811
    async def body() -> None:
        async with api_rig(dsn) as r:
            studio = cs.rest_entry(
                "studio.api",
                provider="papaia-studio",
                audience="papaia-studio",
                address="https://papaia-studio-gateway:8443",
            )
            catalog = cs.write(tmp_path / "platform" / "services.json", studio)
            await _paths(r, catalog).scan()
            await _approve(r, "studio-api")
            planned = (await _plan(r, EXAMPLE.read_text("utf-8"))).json()
            assert planned["ok"] is True, planned["issues"]
            assert planned["capabilities"] == ["tool:studio_api/assign_entry:write"]
            assert planned["submission"]["refused"] == [], planned["submission"]

    run(body())


def test_an_approved_link_derived_as_tool_calls_is_proposed_again_and_keeps_its_approval(
    dsn: str,  # noqa: F811
    tmp_path: Path,
    monkeypatch: Any,
) -> None:
    """Upgrade: before ADR 0227 a REST operation was derived as a tool call.
    The new declaration is a new proposal; the descriptions did not change,
    so nothing approved is held meanwhile."""
    derive = platform_catalog._action  # noqa: SLF001 - the derivation under test

    def as_tools(name: str, entry: Any, operation: Any) -> Any:
        out = derive(name, entry, operation)
        if out is not None and out["via"] == "rest":
            for key in ("method", "path", "operation", "run_fields"):
                out.pop(key, None)
            out |= {"via": "tools", "tool": str(operation["name"])}
            out["input_schema"] = platform_catalog._plain(operation["input_schema"])  # noqa: SLF001
        return out

    async def body() -> None:
        async with api_rig(dsn) as r:
            catalog = cs.write(tmp_path / "platform" / "services.json", cs.rest_entry())
            paths = _paths(r, catalog)
            with monkeypatch.context() as patched:
                patched.setattr(platform_catalog, "_action", as_tools)
                await paths.scan()
                await _approve(r, "apps-api")
            refusal = _links(r).refusal
            assert await refusal("apps_api", "list_tasks", "personal", "caller") == ""
            cs.write(catalog, cs.rest_entry(version="0.4.1"))
            fresh = _paths(r, catalog)
            assert await fresh.scan() == {"link.proposed": 1}
            # Proposed again, the approved capabilities stay usable.
            assert await refusal("apps_api", "list_tasks", "personal", "caller") == ""
            assert await refusal("apps_api", "assign_entry", "personal", "caller") == ""
            # What goes with a call follows the approved declaration until
            # the new one is approved.
            assert await _links(r).handover("apps_api", "assign_entry") == {}
            await _approve(r, "apps-api")
            assert await _links(r).handover("apps_api", "assign_entry") == {
                "server": "apps-api",
                "run_fields": ["data_class"],
            }

    run(body())
