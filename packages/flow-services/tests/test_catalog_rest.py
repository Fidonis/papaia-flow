"""REST operations of the platform catalog (ADR 0227): an operation ``via:
rest`` is a REST action that names its entry, its method and its path; the
author never fills the class of the run; flow-control hands the address of
the entry and the class of the run over with each call. The registry side
needs a database and lies in ``test_catalog_rest_links.py``."""

from __future__ import annotations

import asyncio
import copy
import types
from pathlib import Path
from typing import Any

import catalog_support as cs
from papaia_kit.catalog import parse_services

from papaia_flow_contract import link
from papaia_flow_engine.interface import StepPlan
from papaia_flow_interpreter.executors import Call
from papaia_flow_services import links, platform_catalog
from papaia_flow_services.control_api import WorkerProtocol


def _offered(*entries: dict[str, Any]) -> dict[str, links.Found]:
    return dict(platform_catalog.offered(parse_services(cs.services(*entries))))


def _declaration() -> dict[str, Any]:
    found = _offered(cs.rest_entry())["apps-api"]
    assert found[1] is not None, found[2]
    return found[1]


def test_a_rest_operation_is_a_rest_action_of_its_entry() -> None:
    assign = link.actions(_declaration())["assign_entry"]
    assert (assign["via"], assign["server"], assign["method"], assign["path"]) == (
        "rest",
        "apps-api",
        "POST",
        cs.ASSIGN_PATH,
    )
    assert assign["operation"] == "assign_entry"
    assert "tool" not in assign
    assert "base_url" not in assign  # the address is no part of what is approved
    assert (assign["identity"], assign["audience"]) == ("person", "papaia-apps")
    assert (assign["effect"], assign["retry"]) == ("write", "idempotent")
    reads = link.actions(_declaration())["list_tasks"]
    assert (reads["via"], reads["method"], reads["path"]) == ("rest", "GET", "/api/v1/me/tasks")
    assert "run_fields" not in reads


def test_the_author_never_fills_the_class_of_the_run() -> None:
    assign = link.actions(_declaration())["assign_entry"]
    assert assign["run_fields"] == ["data_class"]
    schema = assign["input_schema"]
    assert "data_class" not in schema["properties"]
    assert schema["required"] == ["app", "table", "entry", "person"]
    # A value the author writes is outside the schema of the block.
    given = {
        "app": "dispatch",
        "table": "orders",
        "entry": "0b9d4c1e-5f7a-4c3b-9e2d-1a2b3c4d5e6f",
        "person": "p-1",
    }
    assert link.schema_problem(schema, given) is None
    assert link.schema_problem(schema, {**given, "data_class": "public"}) is not None


def test_the_description_digest_follows_the_catalog_not_the_derived_schema() -> None:
    entry = parse_services(cs.services(cs.rest_entry())).entries["apps.api"]
    operation = next(o for o in entry.data["operations"] if o["name"] == "assign_entry")
    assign = link.actions(_declaration())["assign_entry"]
    assert assign["described"] == platform_catalog.described(entry, operation)


def test_a_path_field_the_input_does_not_require_gives_no_declaration() -> None:
    entry = cs.rest_entry()
    schema = entry["operations"][1]["input_schema"]
    schema["required"] = [f for f in schema["required"] if f != "table"]
    found = _offered(entry)["apps-api"]
    assert (found[1], found[2]) == (None, "source")


def test_the_registration_of_a_rest_action_is_a_valid_provider() -> None:
    manifest = link.manifest_of("apps-api", "0.4.0", _declaration())
    actions = {a["name"]: a for a in manifest["spec"]["actions"]}
    assert actions["assign_entry"]["effect"] == "write"
    assert actions["list_tasks"]["effect"] == "read"


def test_the_address_of_an_entry_comes_from_the_catalog(tmp_path: Path) -> None:
    catalog = parse_services(cs.services(cs.rest_entry(), cs.entry("probe.items")))
    assert platform_catalog.addresses(catalog) == {
        "apps_api": "https://apps-gateway:8080",
        "probe_items": "http://probe-mcp:8000/mcp",
    }
    # Ids that share a link name give no address, as they give no link.
    twins = parse_services(cs.services(cs.rest_entry("apps.api"), cs.rest_entry("apps_api")))
    assert platform_catalog.addresses(twins) == {}
    path = cs.write(tmp_path / "services.json", cs.rest_entry())
    live = platform_catalog.LinkAddresses(platform_catalog.PlatformCatalog(path))
    assert live("apps_api") == "https://apps-gateway:8080"
    cs.write(path, cs.rest_entry(address="https://apps-gateway-tls:8443"))
    assert live("apps_api") == "https://apps-gateway-tls:8443"
    path.write_text("not a catalog", "utf-8")
    assert live("apps_api") == "https://apps-gateway-tls:8443"  # the last valid state
    assert live("nobody") is None


def _call(input_: Any, data_class: str = "personal") -> Call:
    return Call(
        run_id=7,
        step_id="assign",
        type="apps_api/assign_entry@1",
        config={"input": input_},
        idempotency_key="7:assign:0",
        attempt=1,
        data_class=data_class,
        run_as={"mode": "caller"},
    )


def _handover(found: dict[str, Any], call: Call, address: str | None) -> tuple[Call, str | None]:
    async def handover(provider: str | None, capability: str | None) -> dict[str, Any]:
        assert (provider, capability) == ("apps_api", "assign_entry")
        return found

    rig = types.SimpleNamespace(
        link_handover=handover, link_address=lambda provider: {"apps_api": address}.get(provider)
    )
    plan = StepPlan(id="assign", provider="apps_api", capability="assign_entry")
    return asyncio.run(
        WorkerProtocol._rest_handover(rig, plan, "apps_api/assign_entry@1", call)  # type: ignore[arg-type]  # noqa: SLF001
    )


def test_flow_control_writes_the_class_of_the_run_over_any_value() -> None:
    given = {"app": "dispatch", "person": "p-1", "data_class": "public"}
    call = _call(copy.deepcopy(given))
    handed, address = _handover(
        {"server": "apps-api", "run_fields": ["data_class"]}, call, "https://apps-gateway:8080"
    )
    assert handed.config["input"] == {**given, "data_class": "personal"}
    assert address == "https://apps-gateway:8080"
    # The stored call stays as planned.
    assert call.config["input"] == given


def test_a_step_that_is_no_rest_action_of_a_catalog_link_gets_nothing() -> None:
    call = _call({"q": "x"})
    handed, address = _handover({}, call, "https://apps-gateway:8080")
    assert (handed, address) == (call, None)
    # Without the class among its fields the input stays as it is.
    handed, address = _handover({"server": "apps-api", "run_fields": []}, call, None)
    assert (handed, address) == (call, None)
