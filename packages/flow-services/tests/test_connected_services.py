"""Graded operation without the platform (FLO-24, FL-46 section 8.2): the
states of the services Flow would use in the stack, the refusal of a
language-model step without a model gateway, and the links of notices.

The first part needs no database; the API part needs ``FLOW_TEST_DSN``.
"""

from __future__ import annotations

import copy
import re
import uuid
from dataclasses import replace
from typing import Any

import pytest
from api_support import api_rig, auth
from engine_support import dsn, run  # noqa: F401 - fixture

from papaia_flow_providers import mcp_bridge
from papaia_flow_release.environment import Environment
from papaia_flow_release.routes import policy_from
from papaia_flow_services import block_catalogue, connected_services, notifications, workflows
from papaia_flow_services.api import PREFIX
from papaia_flow_services.commands import LocalControl
from papaia_flow_services.problems import describe
from papaia_flow_services.tasks import approval_item

ROUTES = {
    "preset": "midsize",
    "models": [{"alias": "local-small", "location": "local", "max_class": "professional_secret"}],
}
LLM = """\
apiVersion: flow.papaia/v1beta1
kind: Workflow
metadata: {name: classify, folder: demo}
spec:
  data_class: internal
  compliance: {ai_act: minimal}
  run_as: {mode: service, identity: svc-flow-demo}
  llm_budget: {run_tokens: 500, period_tokens: 1000, period: day}
  triggers:
    - {id: start, type: manual@1}
  steps:
    - id: classify
      type: llm@1
      model: local-small
      system: "Answer offer or question."
      input: {text: "${trigger.data.text}"}
      max_tokens: 50
      tests:
        min_pass: 0.5
        cases:
          - {input: {text: "Offer for chairs"}, expect: {contains: [offer]}}
          - {input: {text: "When do you open?"}, expect: {contains: [question]}}
"""


def llm() -> str:
    return LLM


GATEWAY = {
    "FLOW_LLM_GATEWAY_URL": "https://models.example.test/v1",
    "FLOW_LLM_GATEWAY_KEY_FILE": "/run/flow/model-gateway.key",
}
# Section 8.2, column "Angebundene Dienste", in the order of the page.
LINES_DE = [
    "Katalog der Plattform: Nicht angebunden. Es stehen nur eingebaute Bausteine zur Verfügung.",
    "Modell-Gateway: Nicht eingerichtet",
    "Assistant: Nicht vorhanden",
    "Studio: Nicht vorhanden",
    "Verbindungsregister: Nicht vorhanden",
    "KI-Landkarte: Nicht vorhanden",
    "Data: Nicht vorhanden",
    "Manager: Nicht vorhanden; Ereignisse gehen an den Export",
]


def environment(gateway: bool) -> Environment:
    return Environment("dev", model_routes=policy_from(ROUTES), model_gateway=gateway)


# -- is a model gateway entered? ----------------------------------------------------


def test_a_gateway_needs_address_and_key_file() -> None:
    assert connected_services.gateway_configured(GATEWAY)
    assert not connected_services.gateway_configured({})
    for name in GATEWAY:
        assert not connected_services.gateway_configured({**GATEWAY, name: "  "})
        assert not connected_services.gateway_configured(
            {k: v for k, v in GATEWAY.items() if k != name}
        )


def test_the_key_file_is_never_opened(tmp_path: Any) -> None:
    missing = tmp_path / "no-such-key"
    env = {**GATEWAY, "FLOW_LLM_GATEWAY_KEY_FILE": str(missing)}
    assert connected_services.gateway_configured(env)
    assert not missing.exists()


def test_standalone_takes_the_gateway_from_the_settings() -> None:
    base = Environment("prod")
    assert base.model_gateway  # unchanged where nobody decides
    assert not connected_services.environment_for(base, {}, stack=False).model_gateway
    assert connected_services.environment_for(base, GATEWAY, stack=False).model_gateway
    # The stack is not part of this rule: its gateway belongs to the platform.
    assert connected_services.environment_for(base, {}, stack=True).model_gateway


# -- the page "connected services" --------------------------------------------------


def test_standalone_names_every_missing_service_in_german() -> None:
    report = connected_services.report(stack=False, model_gateway=False)
    assert report["mode"] == "standalone"
    assert [s["text"]["de"] for s in report["services"]] == LINES_DE
    assert [s["id"] for s in report["services"]] == [
        "catalog",
        "model_gateway",
        "assistant",
        "studio",
        "connect",
        "knowledge_map",
        "data",
        "manager",
    ]


def test_every_line_is_there_in_english_and_differs_from_german() -> None:
    for service in connected_services.report(stack=False, model_gateway=False)["services"]:
        assert set(service["text"]) == set(service["name"]) == {"de", "en"}
        assert service["text"]["en"].startswith(service["name"]["en"] + ": ")
        assert service["text"]["de"].startswith(service["name"]["de"] + ": ")
        assert service["text"]["en"] != service["text"]["de"]


def test_what_a_state_means_stands_apart_from_name_and_state() -> None:
    """The settings page shows the state as a badge and the rest as a note."""
    report = connected_services.report(stack=False, model_gateway=False)
    lines = {s["id"]: s for s in report["services"]}
    assert lines["catalog"]["note"] == {
        "de": "Es stehen nur eingebaute Bausteine zur Verfügung.",
        "en": lines["catalog"]["note"]["en"],
    }
    assert lines["manager"]["note"]["de"] == "Ereignisse gehen an den Export"
    assert "note" not in lines["studio"]
    for line in lines.values():
        if "note" in line:
            assert line["text"]["de"].endswith(line["note"]["de"])
            assert line["text"]["en"].endswith(line["note"]["en"])


def test_states_are_a_closed_set() -> None:
    states = {
        s["id"]: s["state"]
        for s in connected_services.report(stack=False, model_gateway=False)["services"]
    }
    assert states["catalog"] == "not_connected"
    assert states["model_gateway"] == "not_configured"
    assert {v for k, v in states.items() if k not in ("catalog", "model_gateway")} == {"absent"}
    assert set(states.values()) <= set(connected_services.STATES)


def test_an_entered_gateway_is_shown_as_connected() -> None:
    """FLO-24-A3: the status shows the model gateway as connected."""
    services = {
        s["id"]: s for s in connected_services.report(stack=False, model_gateway=True)["services"]
    }
    assert services["model_gateway"]["state"] == "connected"
    assert services["model_gateway"]["text"]["de"] == "Modell-Gateway: Angebunden"
    assert services["model_gateway"]["text"]["en"] == "Model gateway: Connected"
    assert services["catalog"]["state"] == "not_connected"  # nothing else changes


def test_the_stack_names_only_the_source_of_the_notification_preference() -> None:
    """The services of the platform are shown by the core; Flow names only
    where the notification preference comes from (FL-25, ADR 0153)."""
    for prefs in (True, False):
        found = connected_services.report(stack=True, model_gateway=True, prefs=prefs)
        assert found["mode"] == "suite"
        assert [s["id"] for s in found["services"]] == ["prefs"]


def test_no_line_points_into_another_module() -> None:
    """FLO-24-A4: a notice names a missing service, it never links to it."""
    for service in connected_services.report(stack=False, model_gateway=False)["services"]:
        assert set(service) - {"note"} == {"id", "name", "state", "text"}
        for text in [*service["text"].values(), *service.get("note", {}).values()]:
            assert "http" not in text and "/" not in text


# -- the check refuses a language-model step (FLO-24-A2) ------------------------------


def test_the_check_refuses_a_language_model_step_in_plain_words() -> None:
    plan = workflows.plan(llm(), workflows.registry_of([]), environment(gateway=False))
    assert plan["ok"] is False
    assert plan["lock"] is None
    assert [(i["code"], i["path"]) for i in plan["issues"]] == [
        ("FLOW-REL-MODEL-NOT-CONFIGURED", "/spec/steps/0")
    ]
    assert describe("FLOW-REL-MODEL-NOT-CONFIGURED", "de")["title"] == (
        "Sprachmodell ist in dieser Installation nicht eingerichtet."
    )
    assert describe("FLOW-REL-MODEL-NOT-CONFIGURED", "en")["title"] == (
        "No language model is set up in this installation."
    )


def test_with_a_gateway_the_same_workflow_passes_the_check() -> None:
    """FLO-24-A3."""
    plan = workflows.plan(llm(), workflows.registry_of([]), environment(gateway=True))
    assert plan["ok"] is True, plan["issues"]
    assert plan["lock"]["llm"]["steps"]["/spec/steps/0"]["model"] == "local-small"


def test_the_block_is_listed_locked_with_its_reason() -> None:
    """SA-08: a locked block names the reason."""
    open_ = {e["type"]: e for e in block_catalogue.entries([], [])}
    assert "locked" not in open_["llm@1"]
    locked = {e["type"]: e for e in block_catalogue.entries([], [], model_gateway=False)}
    assert locked["llm@1"]["locked"] == {
        "code": "FLOW-REL-MODEL-NOT-CONFIGURED",
        "reason": {
            "de": "Sprachmodell ist in dieser Installation nicht eingerichtet.",
            "en": "No language model is set up in this installation.",
        },
    }
    assert locked["llm.tools@1"]["locked"] == locked["llm@1"]["locked"]
    assert sorted(t for t, e in locked.items() if "locked" in e) == [
        "llm.tools@1",
        "llm@1",
        "mcp@1",
    ]


def test_actions_of_an_addon_without_a_bridge_are_locked_its_events_are_not() -> None:
    """An action whose bridge is not deployed would fail with no_endpoint at
    run time; the palette offers it locked. Events need no bridge."""
    from test_event_identity import PAPERLESS  # noqa: PLC0415 - the archive declaration

    from papaia_flow_contract import link  # noqa: PLC0415

    manifest = link.manifest_of("paperless-documents", "2.1.0", PAPERLESS)
    name = manifest["metadata"]["name"]
    row = {
        "provider": name,
        "addon": "paperless-documents",
        "state": "active",
        "approved_declaration": PAPERLESS,
        "held": (),
    }

    def listed(endpoint: str | None) -> dict[str, dict[str, Any]]:
        provider = {"name": name, "state": "accepted", "manifest": manifest, "endpoint": endpoint}
        found = block_catalogue.entries([provider], [row])
        return {e["type"]: e for e in found if e.get("addon")}

    without = listed(None)
    assert without["paperless_documents/document_added@1"].get("locked") is None
    action = without["paperless_documents/get_document@1"]
    assert action["locked"] == {
        "code": block_catalogue.NO_BRIDGE_CODE,
        "reason": block_catalogue.NO_BRIDGE,
    }
    assert all("locked" not in e for e in listed("https://bridge:8443").values())


def test_a_field_a_bridge_fills_with_a_file_says_so_and_no_other() -> None:
    """ADR 0228: only the bridges of Flow resolve a file in a Base64 field; a
    provider that reads its input itself is offered as it declares it."""
    schema = {
        "type": "object",
        "properties": {
            "file_base64": {"type": "string", "contentEncoding": "base64"},
            "thumb": {"anyOf": [{"$ref": "#/$defs/image"}, {"type": "null"}]},
            "filename": {"type": "string"},
        },
        "$defs": {"image": {"type": "string", "contentEncoding": "base64"}},
    }
    tool = {"name": "upload", "inputSchema": schema}
    served = mcp_bridge.manifest_from_tools("Archive", [tool]).manifest
    kept = copy.deepcopy(served)
    other = copy.deepcopy(served)
    other["metadata"] |= {"name": "own_provider", "vendor": "example"}

    def fields(manifest: dict[str, Any], links: list[dict[str, Any]]) -> dict[str, Any]:
        name = manifest["metadata"]["name"]
        row = {"name": name, "state": "accepted", "manifest": manifest, "endpoint": "https://b"}
        listed = block_catalogue.entries([row], links)
        found: dict[str, Any] = next(e for e in listed if e["type"] == f"{name}/upload@1")
        return {k: f.get("x-accepts") for k, f in found["input_schema"]["properties"].items()}

    marked = {"file_base64": "file", "thumb": "file", "filename": None}
    link_row = {
        "provider": "own_provider",
        "addon": "own-provider",
        "state": "active",
        "approved_declaration": None,
    }
    assert fields(served, []) == marked
    assert fields(other, [link_row]) == marked
    assert fields(other, []) == dict.fromkeys(marked)
    assert served == kept  # the registration, so its hash, stays


def test_the_tool_block_is_locked_until_an_mcp_server_is_registered() -> None:
    """No step is offered that the release analysis would refuse."""

    def tool(listed: list[dict[str, Any]]) -> dict[str, Any]:
        return next(e for e in listed if e["type"] == "mcp@1" and e["kind"] == "action")

    assert tool(block_catalogue.entries([], []))["locked"]["reason"]["de"] == (
        "Es ist kein MCP-Server angemeldet."
    )
    server = {
        "name": "crm_tools",
        "state": "accepted",
        "manifest": {"metadata": {"name": "crm_tools", "vendor": "mcp"}, "spec": {}},
    }
    assert "locked" not in tool(block_catalogue.entries([server], []))
    listed = block_catalogue.entries([], [])
    trigger = next(e for e in listed if e["type"] == "mcp@1" and e["kind"] == "trigger")
    assert "locked" not in trigger
    assert trigger["title"]["de"] == "Start als Funktion (MCP)"


# -- links of notices stay inside Flow (FLO-24-A4) ------------------------------------

OWN_PATHS = re.compile(r"/(tasks/approvals/\d+|notifications/\d+)")
OTHER_MODULES = re.compile(r"\b(Me|Studio|Manager|Assistant|Assistenz)\b")


@pytest.mark.parametrize("kind", sorted(notifications.TEXTS))
@pytest.mark.parametrize("locale", notifications.LOCALES)
@pytest.mark.parametrize("task", [None, 7])
def test_a_notice_links_only_into_flow(kind: str, locale: str, task: int | None) -> None:
    row = {
        "id": 41,
        "kind": kind,
        "workflow": "Urlaubsantrag",
        "approval_task": task,
        "subject": None,
        "body": None,
    }
    base = "https://flow.example.test"
    subject, text, href = notifications.render(row, "link", locale, base)
    assert href.startswith(base + "/")
    assert OWN_PATHS.fullmatch(href[len(base) :])
    assert not OTHER_MODULES.search(subject + " " + text)
    # Without an address of the console the link is a path of Flow, never a host.
    assert OWN_PATHS.fullmatch(notifications.render(row, "link", locale)[2])


def test_a_task_links_only_into_flow() -> None:
    item = approval_item({"id": 3, "run_id": 9, "workflow": "w", "folder": "demo"})
    assert item.href == "/tasks/approvals/3"


# -- over the API ---------------------------------------------------------------------


async def get(r: Any, path: str, *roles: str) -> Any:
    return await r.http.get(PREFIX + path, headers=auth(*roles))


async def post(r: Any, path: str, body: Any, *roles: str) -> Any:
    return await r.http.post(
        PREFIX + path, json=body, headers=auth(*roles, sub="anna", key=str(uuid.uuid4()))
    )


def test_every_signed_in_person_reads_the_connected_services(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with api_rig(dsn, environment(gateway=False)) as r:
            anonymous = await r.http.get(PREFIX + "/services")
            assert anonymous.status_code == 401  # noqa: PLR2004
            for role in ("flow-user", "flow-author", "flow-admin"):
                answer = await get(r, "/services", role)
                assert answer.status_code == 200, answer.text  # noqa: PLR2004
                assert [s["text"]["de"] for s in answer.json()["services"]] == LINES_DE
            unknown = await r.http.get(PREFIX + "/services?x=1", headers=auth("flow-user"))
            assert unknown.json()["code"] == "FLOW-API-INVALID-REQUEST"
            r.api.base_environment = replace(r.api.base_environment, model_gateway=True)
            found = (await get(r, "/services", "flow-user")).json()["services"]
            assert {s["id"]: s["state"] for s in found}["model_gateway"] == "connected"
            r.api.stack = True
            answer = (await get(r, "/services", "flow-user")).json()
            assert answer["mode"] == "suite"
            assert [(s["id"], s["state"]) for s in answer["services"]] == [("prefs", "absent")]
            r.api.core_preference = True
            answer = (await get(r, "/services", "flow-user")).json()
            assert [(s["id"], s["state"]) for s in answer["services"]] == [("prefs", "connected")]

    run(body())


def test_a_submission_with_a_language_model_step_is_refused(dsn: str) -> None:  # noqa: F811
    """FLO-24-A2: refused at the check; no release, so no run fails later."""

    async def body() -> None:
        async with api_rig(dsn, environment(gateway=False)) as r:
            headers = {"Accept-Language": "de"}
            for path in ("/releases", "/workflows/plan"):
                answer = await r.http.post(
                    PREFIX + path,
                    json={"definition": llm()},
                    headers=auth("flow-author", sub="anna", key=str(uuid.uuid4())) | headers,
                )
                found = answer.json()
                issues = {i["code"]: i for i in found.get("issues", [])}
                assert "FLOW-REL-MODEL-NOT-CONFIGURED" in issues, answer.text
            assert (await get(r, "/releases", "flow-author")).json()["releases"] == []
            listed = (await get(r, "/catalogue", "flow-author")).json()["entries"]
            entries = {e["type"]: e for e in listed}
            assert entries["llm@1"]["locked"]["code"] == "FLOW-REL-MODEL-NOT-CONFIGURED"
            # flow-control checks again with its own settings before it writes.
            r.api.base_environment = replace(r.api.base_environment, model_gateway=True)
            answer = await post(r, "/releases", {"definition": llm()}, "flow-author")
            assert answer.status_code == 422, answer.text  # noqa: PLR2004
            control = r.api.control
            assert isinstance(control, LocalControl)
            control.base_environment = replace(control.base_environment, model_gateway=True)
            answer = await post(r, "/releases", {"definition": llm()}, "flow-author")
            assert answer.status_code == 201, answer.text  # noqa: PLR2004
            listed = (await get(r, "/catalogue", "flow-author")).json()["entries"]
            assert "locked" not in {e["type"]: e for e in listed}["llm@1"]

    run(body())


def test_only_who_builds_workflows_reads_the_model_aliases(dsn: str) -> None:  # noqa: F811
    """The catalogue names the model aliases of the installation at a
    language-model block for authors and administrators, not for everyone
    who reads it."""

    async def body() -> None:
        async with api_rig(dsn, environment(gateway=True)) as r:

            async def offered(role: str) -> Any:
                listed = (await get(r, "/catalogue", role)).json()["entries"]
                model = {e["type"]: e for e in listed}["llm@1"]["input_schema"]["properties"]
                return model["model"].get("x-suggestions")

            assert await offered("flow-author") == ["local-small"]
            assert await offered("flow-admin") == ["local-small"]
            assert await offered("flow-user") is None

    run(body())
