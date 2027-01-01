"""REST API of M1 (WP9): OpenAPI, idempotency per writing endpoint, roles, errors.

FA-19 acceptance: the OpenAPI description contains every resource; one test
per writing endpoint shows that a repeated ``Idempotency-Key`` has no second
effect.
"""

from __future__ import annotations

import base64
import dataclasses
import datetime as dt
import json
import time
import uuid
from collections.abc import Awaitable, Callable
from typing import Any

import httpx
import pytest
from api_support import (
    ALL,
    FOUR_EYES_MODES,
    HELLO,
    ApiRig,
    api_rig,
    approvals_of,
    auth,
    follow_four_eyes,
)
from contract_support import manifest
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from engine_support import EveryTrace, dsn, plan, run  # noqa: F401 - fixture
from publisher_support import payload, pem, sign
from test_run_delegation_db import SEALER as DELEGATION_SEALER
from test_run_delegation_db import _reset as reset_delegations

from papaia_flow_access.model import FolderRole, Share, ShareLevel, SubjectKind
from papaia_flow_contract.publisher import Publisher
from papaia_flow_contract.signing import public_key_text
from papaia_flow_definition.validator import validate_text
from papaia_flow_engine.interface import StepPlan
from papaia_flow_engine.retry import Outcome
from papaia_flow_release.environment import ConnectionBinding
from papaia_flow_release.routes import policy_from
from papaia_flow_services import link_install, me_settings, state_store, trace_debug
from papaia_flow_services.api import OPERATIONS, PREFIX, RESOURCES, openapi
from papaia_flow_services.bundles import Publishers
from papaia_flow_services.commands import LocalControl
from papaia_flow_services.connections import ConnectionSpec, ConnectionStore, UseRights
from papaia_flow_services.control import load_active
from papaia_flow_services.governance import Pseudonyms
from papaia_flow_services.observability import HttpTelemetry, Telemetry
from papaia_flow_services.provider_host import SHIPPED
from papaia_flow_services.run_delegation import Limits, RunDelegations
from papaia_flow_services.service_accounts import ServiceAccountRights
from papaia_flow_services.state_store import StateStore
from papaia_flow_services.workflow_settings import SettingsStore

LEVEL_G = (
    HELLO.replace("folder: demo", "folder: mine")
    .replace("{mode: service, identity: svc-flow-demo}", "{mode: caller}")
    .replace("type: wait@1\n      duration: 1h", "type: set@1\n      values: {n: 1}")
)
# Operator duties: the administrator has no retry (3.3).
OPERATOR_WRITES = frozenset(
    {
        "retry_run",
        "replay_event",
        "activate_release",
        "promote_workflow",
        "rollback_workflow",
        "retire_workflow",
    }
)
WRITES = sorted(op.name for op in OPERATIONS if op.writes)


def test_openapi_describes_every_route_and_resource() -> None:
    doc = openapi()
    described = {(m.upper(), p) for p, item in doc["paths"].items() for m in item}
    # The API object is not needed for the route table.
    from papaia_flow_services.api import FlowApi  # noqa: PLC0415

    routes = FlowApi.routes(FlowApi.__new__(FlowApi))
    served = {
        (m, r.path)
        for r in routes
        if not r.path.endswith("openapi.json")
        for m in (r.methods or set()) - {"HEAD"}
    }
    assert served == described
    tags = {t for item in doc["paths"].values() for e in item.values() for t in e["tags"]}
    assert (
        tags
        == set(RESOURCES)
        == {
            "workflows",
            "releases",
            "runs",
            "providers",
            "subscriptions",
            "events",
            "access",
            "switches",
            "connections",
            "lookups",
            "tasks",
            "compliance",
        }
    )
    for path, item in doc["paths"].items():
        for method, entry in item.items():
            refs = [p.get("$ref", "") for p in entry["parameters"]]
            writes = entry["operationId"] in WRITES
            assert ("#/components/parameters/IdempotencyKey" in refs) == writes, (method, path)
    assert set(WRITES) == {
        "apply_workflow",
        "start_run",
        "start_webhook",
        "reauth_run",
        "cancel_run",
        "signal_workflow",
        "retry_run",
        "bulk_runs",
        "review_run",
        "continue_run",
        "register_provider",
        "decide_provider",
        "maintain_provider",
        "reset_position",
        "replay_event",
        "create_binding",
        "revoke_binding",
        "create_folder",
        # The display name of a folder (ADR 0210).
        "set_folder_title",
        "set_switch",
        "submit_release",
        "decide_release",
        "evaluate_release",
        "judge_version",
        "activate_release",
        "create_designation",
        "revoke_designation",
        "promote_workflow",
        "confirm_promotion",
        "rollback_workflow",
        "retire_workflow",
        "restore_version",
        "create_start_draft",
        "save_template",
        "remove_template",
        "test_run_definition",
        "test_run_workflow",
        "create_connection",
        "decide_connection",
        "propose_lookup",
        "decide_lookup",
        "decide_approval",
        "set_calendar",
        "set_approval_rules",
        # What runs send to the collector of traces (ADR 0240).
        "set_trace_mode",
        "set_workflow_trace_mode",
        # Debug of the traces of a workflow (ADR 0241).
        "request_trace_debug",
        "approve_trace_debug",
        "end_trace_debug",
        "grant_use_right",
        "revoke_use_right",
        # Rights on service accounts of workflows (ADR 0152).
        "grant_service_account_right",
        "revoke_service_account_right",
        "set_secret",
        "delete_secret",
        "hand_over_run",
        "create_delegation",
        "end_delegation",
        "renew_delegation",
        "activate_breakglass",
        "confirm_breakglass",
        "end_breakglass",
        "open_support_view",
        "finish_directory_task",
        "start_recertification",
        "confirm_recertification",
        "lift_host_lock",
        "create_subject_request",
        # Links of add-ons (ADR 0115).
        "decide_link",
        # The installing administrator (ADR 0122).
        "approve_link_at_install",
        "suspend_link",
        "set_link_secret",
        "replay_link_event",
        "discard_link_event",
        # Channels of notifications (ADR 0118).
        "configure_notification_channel",
        "decide_notification_channel",
        "disable_notification_channel",
        "propose_publisher",
        "decide_publisher",
        "import_bundle",
        "clone_workflow",
        "read_notification",
        "redeliver_notification",
        "propose_settings",
        "decide_settings",
        "set_quota",
        # The deputy of a workflow (ADR 0167).
        "set_deputy",
        # Deputies of a person over the contract of the settings area (ADR 0124).
        "create_my_setting_item",
        "set_my_settings_group",
        "erase_my_notifications",
        "revoke_my_delegation",
        "revoke_my_delegation_purpose",
        "change_my_setting_item",
        # The group "Abläufe" over Flow's own route (ADR 0175).
        "set_workflow_settings",
        # Built-in forms (FL-09).
        "submit_form",
        # The library and its shares (FL-03, ADR 0156).
        "create_share",
        "revoke_share",
        "move_workflow",
        # Tasks from the apps of other modules (FL-24).
        "decide_task",
        "submit_task_form",
        # The editor's draft and its edit lock (FL-04, ADR 0166).
        "save_draft",
        "save_draft_scratch",
        "delete_draft_scratch",
        "take_edit_lock",
        "release_edit_lock",
        # Requests for workflows (ADR 0235).
        "submit_workflow_request",
        "decide_workflow_request",
    }


# -- one test per writing endpoint: a repeated key has no second effect --------------------

Setup = Callable[[ApiRig], Awaitable[tuple[str, dict[str, Any], Callable[[], Awaitable[Any]]]]]


async def _apply(r: ApiRig) -> Any:
    await r.approve()

    async def effect() -> Any:
        return len(await r.api.deployments.history("hello"))

    return "/workflows", {"definition": HELLO}, effect


async def _runs(r: ApiRig) -> int:
    return len(await r.env.layer.runs())


async def _start(r: ApiRig) -> Any:
    await r.apply()
    return "/runs", {"workflow": "hello", "input": {"a": 1}}, lambda: _runs(r)


async def _start_webhook(r: ApiRig) -> Any:
    # A person's webhook needs the person's delegation (ADR 0169).
    from test_person_webhooks import HOOKED, _delegation  # noqa: PLC0415

    await r.apply(HOOKED)
    await _delegation(r)
    return "/webhooks/hooked", {"input": {}}, lambda: _runs(r)


# HELLO with a form as its trigger (FL-09).
FORM_HELLO = HELLO.replace(
    "type: manual@1",
    "type: form@1\n      input_schema: {type: object, properties: {a: {type: integer}}}",
)


async def _submit_form(r: ApiRig) -> Any:
    await r.apply(FORM_HELLO)
    return "/forms/hello/submissions", {"input": {"a": 1}}, lambda: _runs(r)


async def _cancel(r: ApiRig) -> Any:
    await r.apply()
    run_id = await r.start()

    async def effect() -> Any:
        return len(await r.env.layer.audit(run_id))

    return f"/runs/{run_id}/cancel", {"reason": "test"}, effect


async def _retry(r: ApiRig) -> Any:
    await r.apply()
    run_id = await r.start()
    await r.env.layer.cancel(run_id, actor="otto", reason="test")
    return f"/runs/{run_id}/retry", {}, lambda: _runs(r)


async def _bulk(r: ApiRig) -> Any:
    await r.apply()
    run_id = await r.start()
    await r.start()

    async def effect() -> Any:
        return len(await r.env.layer.audit(run_id))

    body = {"action": "cancel", "filter": {"workflow": "hello"}, "max": 5, "reason": "test"}
    return "/runs/bulk", body, effect


async def _review(r: ApiRig) -> Any:
    run_id = await r.env.layer.enqueue(plan(StepPlan("a"), workflow="w"))
    (claim,) = await r.env.layer.claim("w1", 1)
    await r.env.layer.mark(claim)
    await r.env.layer.report(claim, Outcome.UNKNOWN_OUTCOME)

    async def effect() -> Any:
        return len(await r.env.layer.audit(run_id))

    return f"/runs/{run_id}/review", {"decision": "cancel", "reason": "checked"}, effect


async def _continue(r: ApiRig) -> Any:
    step = StepPlan("a", repeatability="idempotent", max_attempts=1)
    run_id = await r.env.layer.enqueue(plan(step, workflow="w"))
    (claim,) = await r.env.layer.claim("w1", 1)
    await r.env.layer.mark(claim)
    await r.env.layer.report(claim, Outcome.RETRYABLE)

    async def effect() -> Any:
        return len(await r.env.layer.audit(run_id))

    return f"/runs/{run_id}/continue", {"reason": "target runs again"}, effect


async def _register(r: ApiRig) -> Any:
    async def effect() -> Any:
        return [(p["name"], p["registered_at"]) for p in await r.api.catalog.providers()]

    return "/providers", {"manifest": manifest("other")}, effect


async def _decide_provider(r: ApiRig) -> Any:
    await r.registry.register(manifest("other"), state="proposed", registered_by="P-adm")

    async def effect() -> Any:
        return (await r.api.catalog.provider("other"))["state"]

    return "/providers/other/decision", {"decision": "approve", "reason": "ok"}, effect


async def _maintain_provider(r: ApiRig) -> Any:
    key = ec.generate_private_key(ec.SECP256R1())
    publisher = Publisher("registry.example/acme/other", (pem(key),))
    await r.registry.register(manifest("other"), state="accepted", publisher=publisher)
    later = manifest("other")
    later["metadata"]["version"] = "1.0.1"
    digest = "sha256:" + "e" * 64
    pl, sig = sign(key, payload(image=publisher.image, digest=digest))

    async def effect() -> Any:
        return (await r.api.catalog.provider("other"))["approved_image_digest"]

    body = {
        "manifest": later,
        "image_digest": digest,
        "signature": {"payload": pl, "signature": sig},
    }
    return "/providers/other/maintenance", body, effect


_CONN = {
    "name": "crm",
    "contract": "sql@1",
    "provider": "sql",
    "effect": "read",
    "hosts": ["db.internal"],
    "data_class": "internal",
}


async def _conn(r: ApiRig) -> ConnectionStore:
    store = ConnectionStore(r.env.pool)
    await store.create(ConnectionSpec.parse(_CONN), actor="P-a")
    return store


async def _create_connection(r: ApiRig) -> Any:
    async def effect() -> Any:
        return await ConnectionStore(r.env.pool).overview()

    return "/connections", dict(_CONN), effect


async def _decide_connection(r: ApiRig) -> Any:
    store = await _conn(r)

    async def effect() -> Any:
        return [v["state"] for v in (await store.get("crm"))["versions"]]

    body = {"slot": "admin", "decision": "approve", "reason": "ok"}
    return "/connections/crm/versions/1/decision", body, effect


def _lookup_versions(r: ApiRig) -> Any:
    async def effect() -> Any:
        return [(x["version"], x["state"]) for x in await state_store.lookups(r.env.pool, "ops")]

    return effect


async def _propose_lookup(r: ApiRig) -> Any:
    return (
        "/lookups",
        {"folder": "/ops", "name": "cost_centres", "value": {"4711": "anna"}},
        (_lookup_versions(r)),
    )


async def _decide_lookup(r: ApiRig) -> Any:
    await StateStore(r.env.pool).propose("ops", "cost_centres", {"4711": "anna"}, actor="P-a")
    body = {"folder": "/ops", "decision": "approve", "reason": "ok"}
    return "/lookups/cost_centres/versions/1/decision", body, _lookup_versions(r)


async def _subject_request(r: ApiRig) -> Any:
    control = r.api.control
    assert isinstance(control, LocalControl)
    control.pseudonyms = Pseudonyms(b"k" * 32)

    async def effect() -> Any:
        return await r.env.pool.fetchval("SELECT count(*) FROM flow_api.subject_requests")

    return (
        "/data-subjects/requests",
        {"kind": "access", "person_id": "P-x", "reference": "1"},
        effect,
    )


async def _set_calendar(r: ApiRig) -> Any:
    async def effect() -> Any:
        return await r.env.pool.fetchval("SELECT max(version) FROM flow_api.calendars")

    week = {"mon": ["08:00-17:00"]}
    body = {"folder": "/ops", "calendar": {"timezone": "Europe/Berlin", "week": week}}
    return "/calendars", body, effect


async def _set_approval_rules(r: ApiRig) -> Any:
    async def effect() -> Any:
        return await r.env.pool.fetchval("SELECT version FROM flow_api.approval_rules")

    return "/approval-rules", {"document": {"tiers": {"T": {"mode": "none"}}}}, effect


def _trace_modes(r: ApiRig) -> Callable[[], Awaitable[Any]]:
    async def effect() -> Any:
        rows = await r.env.pool.fetch("SELECT scope, changed_at FROM flow_api.trace_modes")
        return [tuple(row) for row in rows]

    r.api.collector = True
    return effect


async def _set_trace_mode(r: ApiRig) -> Any:
    return "/trace-mode", {"mode": "off"}, _trace_modes(r)


async def _set_workflow_trace_mode(r: ApiRig) -> Any:
    await r.apply(HELLO, state="draft")
    return "/workflows/hello/trace-mode", {"mode": "off"}, _trace_modes(r)


async def _trace_debug(r: ApiRig, asked: bool) -> tuple[str, Callable[[], Awaitable[Any]]]:
    """Debug, asked for by somebody else or not at all."""
    await r.apply(HELLO, state="draft")
    await follow_four_eyes(r, "off")
    r.api.collector = True
    if asked:
        await r.env.sql(
            "INSERT INTO flow_api.trace_debug (workflow, reason, requested_by, requested_at)"
            " VALUES ('hello', 'x', 'P-else', clock_timestamp())"
        )

    async def effect() -> Any:
        rows = await r.env.pool.fetch("SELECT * FROM flow_api.trace_debug")
        return [tuple(row) for row in rows]

    number = await r.env.pool.fetchval("SELECT max(id) FROM flow_api.trace_debug")
    return f"/workflows/hello/trace-debug/{number}", effect


async def _request_trace_debug(r: ApiRig) -> Any:
    _, effect = await _trace_debug(r, asked=False)
    return "/workflows/hello/trace-debug", {"reason": "x"}, effect


async def _approve_trace_debug(r: ApiRig) -> Any:
    path, effect = await _trace_debug(r, asked=True)
    return path + "/approval", {}, effect


async def _end_trace_debug(r: ApiRig) -> Any:
    path, effect = await _trace_debug(r, asked=True)
    return path + "/end", {"released": False}, effect


async def _set_deputy(r: ApiRig) -> Any:
    """The deputy of a workflow (ADR 0167): an active person who is not the owner."""
    await r.apply(HELLO, state="draft")
    await r.env.pool.execute(
        "INSERT INTO flow_directory.persons (person_id, external_id, user_name, active, source)"
        " VALUES ('P-dep', 'P-dep', 'dep', true, 'idp')"
    )

    async def effect() -> Any:
        return await r.env.pool.fetchval(
            "SELECT deputy FROM flow_api.workflow_deputies WHERE workflow = 'hello'"
        )

    return "/workflows/hello/deputy", {"deputy": "P-dep"}, effect


async def _decide_approval(r: ApiRig, form: str = "") -> Any:
    text = HELLO.replace(
        "    - id: pause\n      type: wait@1\n      duration: 1h\n",
        "    - id: ok\n      type: approval@1\n      assignees: {persons: [P-u-1]}\n"
        "      outcomes: [yes]\n" + form,
    )
    await r.apply(text)
    await r.http.post(
        PREFIX + "/runs", json={"workflow": "hello"}, headers=auth("flow-user", sub="s", key="s")
    )
    await r.env.layer.claim("w1", 5)
    await approvals_of(r).sync()
    task = await r.env.pool.fetchrow("SELECT id, parameter_hash FROM flow_api.approval_tasks")

    async def effect() -> Any:
        return await r.env.pool.fetchval("SELECT count(*) FROM flow_api.approval_votes")

    body = {"outcome": "yes", "parameter_hash": task["parameter_hash"]}
    return f"/approvals/{task['id']}/decision", body, effect


async def _decide_task(r: ApiRig) -> Any:
    path, body, effect = await _decide_approval(r)
    return path.replace("/approvals/", "/tasks/"), body, effect


async def _submit_task_form(r: ApiRig) -> Any:
    form = "      form: {schema: {type: object, properties: {note: {type: string}}}}\n"
    path, body, effect = await _decide_approval(r, form)
    filled = {"form": {"note": "ok"}, "parameter_hash": body["parameter_hash"]}
    return path.replace("/approvals/", "/tasks/").replace("/decision", "/form"), filled, effect


async def _grant(r: ApiRig) -> Any:
    await _conn(r)
    rights = UseRights(r.env.pool)

    async def effect() -> Any:
        return await rights.of_connection("crm")

    return "/connections/crm/use-rights", {"kind": "person", "subject": "P-x"}, effect


async def _grant_account(r: ApiRig) -> Any:
    rights = ServiceAccountRights(r.env.pool)

    async def effect() -> Any:
        return await rights.of_account("svc-flow-d1")

    return (
        "/service-accounts/svc-flow-d1/rights",
        {"right": "use", "kind": "person", "subject": "P-x"},
        effect,
    )


async def _revoke_account_right(r: ApiRig) -> Any:
    rights = ServiceAccountRights(r.env.pool)
    right = await rights.grant("svc-flow-d1", "use", "person", "P-x", "dev", actor="rig")

    async def effect() -> Any:
        return await rights.of_account("svc-flow-d1")

    return f"/service-account-rights/{right}/revoke", {}, effect


async def _revoke_right(r: ApiRig) -> Any:
    rights = UseRights(r.env.pool)
    right = await rights.grant("crm", "person", "P-x", "dev", actor="rig")

    async def effect() -> Any:
        return await rights.of_connection("crm")

    return f"/use-rights/{right}/revoke", {}, effect


async def _set_secret(r: ApiRig) -> Any:
    await _conn(r)
    # FLOW-112: only a secret the contract declares is kept (sql: password).
    await r.registry.register(SHIPPED["sql"], trust="platform")

    async def effect() -> Any:
        return await r.api.control.secrets.names("crm")  # type: ignore[attr-defined]

    return "/connections/crm/secrets", {"name": "password", "value": "v-1"}, effect


async def _delete_secret(r: ApiRig) -> Any:
    await _conn(r)
    await r.api.control.secrets.put("crm", "password", "v-1", actor="rig")  # type: ignore[attr-defined]

    async def effect() -> Any:
        return await r.api.control.secrets.names("crm")  # type: ignore[attr-defined]

    return "/connections/crm/secrets/password/delete", {}, effect


async def _reset(r: ApiRig) -> Any:
    dep = await r.apply()
    await r.event(dep["deployment_digest"])

    async def effect() -> Any:
        return (await r.api.catalog.subscription("s1"))["epoch"]

    return "/subscriptions/s1/reset-position", {"position": "p0"}, effect


async def _replay(r: ApiRig) -> Any:
    dep = await r.apply()
    seq = await r.event(dep["deployment_digest"])
    return f"/events/{seq}/replay", {}, lambda: _runs(r)


async def _folder(r: ApiRig) -> Any:
    async def effect() -> Any:
        return await r.api.access.folders()

    return "/access/folders", {"path": "/team"}, effect


async def _folder_title(r: ApiRig) -> Any:
    await r.api.access.create_folder("/team", actor="rig")

    async def effect() -> Any:
        return await r.env.pool.fetchval(
            "SELECT count(*) FROM flow_gov.chain WHERE body::jsonb ->> 'action' = 'folder.titled'"
        )

    return "/access/folders/title", {"path": "/team", "title": "Team"}, effect


async def _root_bindings(r: ApiRig) -> Any:
    return len(await r.api.access.bindings("/", "dev"))


async def _bind(r: ApiRig) -> Any:
    body = {
        "kind": "group",
        "subject": "/g2",
        "folder": "/",
        "role": "viewer",
        "environment": "dev",
    }
    return "/access/bindings", body, lambda: _root_bindings(r)


async def _revoke(r: ApiRig) -> Any:
    binding_id = await r.api.access.bind(
        SubjectKind.GROUP, "/g2", "/", FolderRole.VIEWER, "dev", "rig"
    )
    return f"/access/bindings/{binding_id}/revoke", {}, lambda: _root_bindings(r)


async def _switch(r: ApiRig) -> Any:
    async def effect() -> Any:
        return len(await r.env.layer.audit())

    return "/switches", {"scope": "folder:/demo", "on": True, "reason": "test"}, effect


async def _releases(r: ApiRig) -> int:
    return len(await r.api.releases.listing())


async def _submit(r: ApiRig) -> Any:
    return "/releases", {"definition": HELLO}, lambda: _releases(r)


async def _decide(r: ApiRig) -> Any:
    answer = await r.http.post(
        PREFIX + "/releases",
        json={"definition": HELLO},
        headers=auth("flow-admin", sub="adm", key="submit-1"),
    )
    release_id = answer.json()["id"]

    async def effect() -> Any:
        return len(await r.api.releases.decisions(release_id))

    return f"/releases/{release_id}/decision", {"slot": "reviewer", "decision": "approve"}, effect


async def _evaluate(r: ApiRig) -> Any:
    # ADR 0083: routes of the suite in the environment of flow-control.
    control = r.api.control
    assert isinstance(control, LocalControl)
    routes = policy_from(
        {"models": [{"alias": "m", "location": "local", "max_class": "professional_secret"}]}
    )
    control.base_environment = dataclasses.replace(control.base_environment, model_routes=routes)
    control.llm.routes = routes
    text = HELLO.replace(
        "    - id: pause\n",
        "    - id: ask\n      type: llm@1\n      model: m\n      prompt: hi\n"
        "      tests: {cases: [{input: {}, expect: {contains: [hi]}}]}\n    - id: pause\n",
    ).replace(
        "  data_class: internal\n", "  data_class: internal\n  compliance: {ai_act: minimal}\n"
    )
    answer = await r.http.post(
        PREFIX + "/releases",
        json={"definition": text},
        headers=auth("flow-admin", sub="adm", key="submit-llm"),
    )
    release_id = answer.json()["id"]

    async def effect() -> Any:
        return await r.env.pool.fetchval("SELECT count(*) FROM flow_api.llm_evaluations")

    return f"/releases/{release_id}/evaluation", {}, effect


async def _designations(r: ApiRig) -> int:
    return len(await r.api.access.designations("/"))


async def _designate(r: ApiRig) -> Any:
    body = {"kind": "data_owner", "person": "P-new", "folder": "/"}
    return "/access/designations", body, lambda: _designations(r)


async def _undesignate(r: ApiRig) -> Any:
    designation_id = await r.api.access.designate("data_owner", "P-old", "/", actor="rig")
    return f"/access/designations/{designation_id}/revoke", {}, lambda: _designations(r)


async def _activate_release(r: ApiRig) -> Any:
    release = await r.approve()
    assert release is not None

    async def effect() -> Any:
        return len(await r.api.deployments.history("hello"))

    return f"/releases/{release['id']}/activate", {}, effect


def _bundle(text: str, workflow: str = "hello") -> dict[str, Any]:
    return {
        "kind": "FlowBundle",
        "workflow": workflow,
        "environment": "test",
        "definition": text,
        "definition_digest": validate_text(text).definition_digest,
    }


async def _promote(r: ApiRig) -> Any:
    return "/promotions", _bundle(HELLO), lambda: _releases(r)


async def _confirm(r: ApiRig) -> Any:
    await r.api.access.create_folder("/mine", actor="t")
    await r.api.access.bind(SubjectKind.PERSON, "P-anna", "/mine", FolderRole.OWNER, "dev", "t")
    answer = await r.http.post(
        PREFIX + "/promotions",
        json=_bundle(LEVEL_G),
        headers=auth("flow-operator", sub="otto", key="promote-1"),
    )
    assert answer.status_code == 201, answer.text  # noqa: PLR2004
    release_id = answer.json()["id"]

    async def effect() -> Any:
        return len(await r.api.releases.decisions(release_id))

    return f"/releases/{release_id}/confirm", {"decision": "approve"}, effect


async def _rollback(r: ApiRig) -> Any:
    await r.apply()
    first = await r.api.deployments.active("hello")
    assert first is not None
    await r.apply(HELLO.replace("duration: 1h", "duration: 2h"))

    async def effect() -> Any:
        active = await r.api.deployments.active("hello")
        assert active is not None
        return active["deployment_digest"]

    return "/workflows/hello/rollback", {"deployment_digest": first["deployment_digest"]}, effect


async def _retire(r: ApiRig) -> Any:
    await r.apply()

    async def effect() -> Any:
        rows = await r.env.pool.fetch("SELECT body FROM flow_gov.chain ORDER BY seq")
        return sum('"workflow.retired"' in row["body"] for row in rows)

    return "/workflows/hello/retire", {"reason": "replaced"}, effect


async def _templates(r: ApiRig) -> Any:
    return await r.env.val("SELECT count(*) FROM flow_api.templates")


def _signing(r: ApiRig) -> None:
    """Own templates are signed bundles: the installation needs its key."""
    control = r.api.control
    assert isinstance(control, LocalControl)
    control.export_key = Ed25519PrivateKey.generate()


async def _save_template(r: ApiRig) -> Any:
    _signing(r)
    await r.apply()
    return "/workflows/hello/template", {"title": "Hallo"}, lambda: _templates(r)


async def _remove_template(r: ApiRig) -> Any:
    _signing(r)
    await r.apply()
    saved = await r.http.post(
        PREFIX + "/workflows/hello/template",
        json={"title": "Hallo"},
        headers=auth("flow-admin", key="template-1"),
    )
    assert saved.status_code == 201, saved.text  # noqa: PLR2004
    return f"/start/templates/{saved.json()['own_template']}", {}, lambda: _templates(r)


async def _judge(r: ApiRig) -> Any:
    # ADR 0191: a judged check without a verdict is queued once.
    control = r.api.control
    assert isinstance(control, LocalControl)
    control.llm.routes = policy_from(
        {"models": [{"alias": "m", "location": "local", "max_class": "professional_secret"}]}
    )
    await r.apply(
        HELLO.replace(
            "  steps:\n",
            "  ui:\n    evaluations:\n      - name: c\n        checks:\n"
            "          - {kind: judged, target: steps.note, criterion: ok, model: m}\n"
            "  steps:\n    - {id: note, type: set@1, values: {n: 1}}\n",
        )
    )

    async def effect() -> Any:
        return await r.env.val("SELECT count(*) FROM flow_api.llm_evaluations")

    return "/workflows/hello/versions/1.0/judgements", {}, effect


async def _restore(r: ApiRig) -> Any:
    await r.apply()
    await r.apply(HELLO.replace("duration: 1h", "duration: 2h"))

    async def effect() -> Any:
        return await r.env.val("SELECT count(*) FROM flow_api.releases")

    return "/workflows/hello/versions/1.0/restore", {}, effect


async def _test_runs(r: ApiRig) -> Any:
    async def effect() -> Any:
        rows = await r.env.pool.fetch("SELECT body FROM flow_gov.chain ORDER BY seq")
        return sum('"workflow.test_run"' in row["body"] for row in rows)

    return effect


async def _test_run_definition(r: ApiRig) -> Any:
    return "/workflows/test-run", {"definition": HELLO}, await _test_runs(r)


async def _test_run_workflow(r: ApiRig) -> Any:
    await r.apply()
    return "/workflows/hello/test-run", {"input": {"n": 1}}, await _test_runs(r)


CALLER_HELLO = """\
apiVersion: flow.papaia/v1beta1
kind: Workflow
metadata:
  name: hello-caller
  folder: demo
spec:
  data_class: internal
  run_as: {mode: caller}
  triggers:
    - id: start
      type: manual@1
  steps:
    - id: ask
      type: echo/send@1
      timeout: 30s
      input: {n: 1}
"""


def _echo_manifest() -> dict[str, Any]:
    action = {
        "name": "send",
        "version": 1,
        "title": {"en": "send"},
        "effect": "read",
        "retry": "safe",
        "input_schema": {"type": "object"},
        "output_schema": {"type": "object"},
        "errors": ["retryable"],
    }
    return {
        "apiVersion": "provider.flow.papaia/v1alpha",
        "kind": "Provider",
        "metadata": {
            "name": "echo",
            "vendor": "fidonis",
            "version": "1.0.0",
            "license": "MIT",
            "contract": "v1alpha",
        },
        "spec": {"endpoint": {"base_path": "/v1"}, "actions": [action]},
    }


async def _reauth(r: ApiRig) -> Any:
    """A caller run whose section ended (SE-08): the person continues it."""
    await r.registry.register(_echo_manifest(), endpoint="https://127.0.0.1:9")
    await r.apply(CALLER_HELLO)
    run_id = await r.start("hello-caller")
    (claim,) = await r.env.layer.claim("w1", 1)
    assert claim.run_id == run_id
    await r.env.layer.token_expired(run_id, keep_lease=False)

    async def effect() -> Any:
        return (await r.env.layer.run(run_id)).state

    return f"/runs/{run_id}/reauth", {}, effect


async def _hand_over(r: ApiRig) -> Any:
    path, _, _ = await _reauth(r)
    run_id = int(path.split("/")[2])

    async def effect() -> Any:
        return await r.api.access.run_holder(run_id, "P-u-1")

    return f"/runs/{run_id}/hand-over", {"to": "P-colleague", "reason": "leave"}, effect


async def _delegations(r: ApiRig) -> int:
    return int(
        await r.env.pool.fetchval(
            "SELECT count(*) FROM flow_access.delegations WHERE ended_at IS NULL"
        )
    )


SOON = (dt.datetime.now(dt.UTC) + dt.timedelta(days=7)).isoformat()


async def _delegate(r: ApiRig) -> Any:
    await r.api.access.designate("data_owner", "P-dele", "/", actor="rig")
    body = {"delegate": "P-dx", "folder": "/", "until": SOON, "reason": "leave",
            "delegator": "P-dele"}  # fmt: skip
    return "/access/delegations", body, lambda: _delegations(r)


async def _end_delegation(r: ApiRig) -> Any:
    await r.api.access.designate("data_owner", "P-dele", "/", actor="rig")
    delegation_id = await r.env.pool.fetchval(
        "INSERT INTO flow_access.delegations (delegator, delegate, folder, environment,"
        " reason, created_by, until) VALUES ('P-dele', 'P-dx', '/', $1, 'leave', 'rig',"
        " clock_timestamp() + interval '7 days') RETURNING id",
        r.api.environment.name,
    )
    return f"/access/delegations/{delegation_id}/end", {}, lambda: _delegations(r)


async def _renew_delegation(r: ApiRig) -> Any:
    path, _, _ = await _end_delegation(r)
    until = (dt.datetime.now(dt.UTC) + dt.timedelta(days=30)).isoformat()
    # A renewal ends one record and names one: count every record.
    return (
        path.replace("/end", "/renew"),
        {"until": until},
        lambda: _count(r, "SELECT count(*) FROM flow_access.delegations"),
    )


async def _my_folder(r: ApiRig) -> None:
    """A folder of P-u-1's own, so u-1 may name a deputy for it (ADR 0124)."""
    await r.api.access.create_folder("/mine", actor="rig")
    await r.api.access.bind(
        SubjectKind.PERSON, "P-u-1", "/mine", FolderRole.OWNER, r.api.environment.name, "rig"
    )


async def _my_deputy(r: ApiRig) -> Any:
    await _my_folder(r)
    # Only a person of the directory may be named (ADR 0124).
    await r.env.pool.execute(
        "INSERT INTO flow_directory.persons (person_id, external_id, user_name, active, source)"
        " VALUES ('P-dx', 'P-dx', 'dx', true, 'idp')"
    )
    body = {"delegate": "P-dx", "folder": "/mine", "until": SOON}
    return "/me/settings/deputies/items", body, lambda: _delegations(r)


async def _end_my_deputy(r: ApiRig) -> Any:
    await _my_folder(r)
    item = await r.env.pool.fetchval(
        "INSERT INTO flow_access.delegations (delegator, delegate, folder, environment,"
        " reason, created_by, until) VALUES ('P-u-1', 'P-dx', '/mine', $1, 'leave', 'rig',"
        " clock_timestamp() + interval '7 days') RETURNING id",
        r.api.environment.name,
    )
    return f"/me/settings/deputies/items/{item}/end", {}, lambda: _delegations(r)


async def _my_notifications(r: ApiRig) -> Any:
    """The settings group of the notifications, replaced whole (contract v2)."""
    body = {
        "channels": [],
        "mute_info": False,
        "locale": "de",
        "quiet_hours": True,
        "digest": "off",
    }

    async def stored() -> Any:
        return await r.env.pool.fetchval(
            "SELECT quiet_hours FROM flow_api.notification_preferences WHERE person_id = 'P-u-1'"
        )

    return "/me/settings/notifications", body, stored


async def _my_workflow_settings(r: ApiRig) -> Any:
    """The caller changes the group "Abläufe" in Flow (ADR 0175)."""

    async def stored() -> Any:
        return await r.env.pool.fetchval(
            "SELECT greeting FROM flow_api.person_settings WHERE person_id = 'P-u-1'"
        )

    return "/me/workflow-settings", {"greeting": False}, stored


async def _submit_workflow_request(r: ApiRig) -> Any:
    """A person asks for a workflow (ADR 0235)."""

    async def stored() -> Any:
        return await r.env.pool.fetchval("SELECT count(*) FROM flow_api.workflow_requests")

    return "/workflow-requests", {"title": "Check incoming invoices"}, stored


async def _decide_workflow_request(r: ApiRig) -> Any:
    """An open request that the administrator accepts (ADR 0235)."""
    request = await r.env.pool.fetchval(
        "INSERT INTO flow_api.workflow_requests (title, requested_by) VALUES ('x', 'P-anna')"
        " RETURNING id"
    )

    async def state() -> Any:
        return await r.env.pool.fetchval(
            "SELECT state FROM flow_api.workflow_requests WHERE id = $1", request
        )

    return f"/workflow-requests/{request}/decision", {"decision": "accept"}, state


async def _erase_my_notifications(r: ApiRig) -> Any:
    """A notification delivered to the caller, which they delete (ADR 0142)."""
    now = dt.datetime.now(dt.UTC)
    notification = await r.env.pool.fetchval(
        "INSERT INTO flow_api.notifications (dedup_key, kind, run_id, step, workflow, folder,"
        " data_class, urgency, recipients, created_at)"
        " VALUES ('k', 'step', 1, 'tell', 'asking', 'demo', 'internal', 'info', 1, $1)"
        " RETURNING id",
        now,
    )
    await r.env.pool.execute(
        "INSERT INTO flow_api.notification_deliveries (notification_id, person_id, channel, mode,"
        " state, not_before, created_at, updated_at)"
        " VALUES ($1, 'P-u-1', 'mail', 'full', 'sent', $2, $2, $2)",
        notification,
        now,
    )
    return (
        "/me/data/notifications/erase",
        {},
        lambda: _count(r, "SELECT count(*) FROM flow_api.notification_deliveries"),
    )


async def _my_delegation(r: ApiRig) -> tuple[str, RunDelegations]:
    """A delegation flow.run of the caller P-u-1, held by flow-control (ADR 0137)."""
    await reset_delegations(r.env.dsn)
    control = r.api.control
    assert isinstance(control, LocalControl)
    control.delegations = RunDelegations(r.env.pool, DELEGATION_SEALER, Limits())
    mine = await control.delegations.grant(
        "P-u-1", "offline-material-of-u-1", auth_time=time.time() - 30
    )
    return str(mine.delegation_id), control.delegations


async def _revoke_my_delegation(r: ApiRig, suffix: str = "") -> Any:
    """The caller revokes their delegation (ME-14-A2), without a fresh sign-in."""
    delegation_id, store = await _my_delegation(r)

    async def state() -> Any:
        return await store.active("P-u-1") is None

    return f"/me/delegations/{delegation_id}{suffix}", {}, state


async def _revoke_my_delegation_purpose(r: ApiRig) -> Any:
    return await _revoke_my_delegation(r, "/flow.run")


async def _count(r: ApiRig, sql: str) -> Any:
    return await r.env.pool.fetchval(sql)


async def _breakglass_row(r: ApiRig, person: str) -> int:
    activation: int = await r.env.pool.fetchval(
        "INSERT INTO flow_access.breakglass (person, reason, until)"
        " VALUES ($1, 'incident', clock_timestamp() + interval '1 hour') RETURNING id",
        person,
    )
    return activation


async def _activate_breakglass(r: ApiRig) -> Any:
    sql = "SELECT count(*) FROM flow_access.breakglass"
    return "/breakglass", {"reason": "incident", "minutes": 30}, lambda: _count(r, sql)


async def _confirm_breakglass(r: ApiRig) -> Any:
    activation = await _breakglass_row(r, "P-other")
    sql = "SELECT count(payload_confirmed_by) FROM flow_access.breakglass"
    return f"/breakglass/{activation}/confirm", {"reason": "seen"}, lambda: _count(r, sql)


async def _end_breakglass(r: ApiRig) -> Any:
    activation = await _breakglass_row(r, "P-u-1")
    sql = "SELECT count(ended_at) FROM flow_access.breakglass"
    return f"/breakglass/{activation}/end", {}, lambda: _count(r, sql)


async def _support_view(r: ApiRig) -> Any:
    await r.apply()
    run_id = await r.start()
    await r.api.access.bind(SubjectKind.PERSON, "P-u-1", "/", FolderRole.SUPPORT, "dev", "rig")
    sql = "SELECT count(*) FROM flow_access.support_views"
    return f"/runs/{run_id}/support-view", {"reason": "ticket"}, lambda: _count(r, sql)


async def _finish_task(r: ApiRig) -> Any:
    task = await r.env.pool.fetchval(
        "INSERT INTO flow_directory.tasks (kind, person_id, object_kind, object_id)"
        " VALUES ('rotate_secret', 'P-gone', 'secret', 'crm/token') RETURNING id"
    )
    sql = "SELECT count(done_at) FROM flow_directory.tasks"
    return f"/access/directory/tasks/{task}/done", {"note": "rotated"}, lambda: _count(r, sql)


async def _start_recert(r: ApiRig) -> Any:
    sql = "SELECT count(*) FROM flow_access.recert_campaigns"
    return "/access/recertification/campaigns", {}, lambda: _count(r, sql)


async def _confirm_recert(r: ApiRig) -> Any:
    bid = await r.env.pool.fetchval("SELECT min(id) FROM flow_access.bindings")
    sql = "SELECT count(*) FROM flow_access.certifications"
    return f"/access/recertification/binding/{bid}/confirm", {"note": ""}, lambda: _count(r, sql)


async def _lift_lock(r: ApiRig) -> Any:
    action = await r.env.pool.fetchval(
        "INSERT INTO flow_directory.host_actions (kind, person_id, actor, reason)"
        " VALUES ('lock', 'P-gone', 'ops', 'IdP down') RETURNING id"
    )
    sql = "SELECT count(lifted_at) FROM flow_directory.host_actions"
    return f"/access/directory/host-locks/{action}/lift", {"reason": "back"}, lambda: _count(r, sql)


async def _signal(r: ApiRig) -> Any:
    await r.apply(SIGNALLED.replace("NAME", "ask"))
    answer = await r.http.post(
        PREFIX + "/runs",
        json={"workflow": "ask", "input": {"key": "k-1"}},
        headers=auth("flow-user", key=str(uuid.uuid4())),
    )
    run_id = answer.json()["run_id"]
    await r.env.layer.claim("w", 5)

    async def effect() -> Any:
        return (await r.env.layer.run(run_id)).state

    return "/workflows/ask/signals", {"signal": "reply", "correlation": "k-1"}, effect


async def _exportable(r: ApiRig) -> str:
    """An active ``hello`` and its signed bundle (ADR 0114)."""
    control = r.api.control
    assert isinstance(control, LocalControl)
    control.export_key = Ed25519PrivateKey.generate()
    await r.apply()
    answer = await r.http.get(PREFIX + "/workflows/hello/bundle", headers=auth("flow-admin"))
    return answer.text


_DRAFTS = "SELECT count(*) FROM flow_api.deployments WHERE state = 'draft'"
_LOCKS = "SELECT count(*) FROM flow_api.edit_locks"


async def _save_draft(r: ApiRig) -> Any:
    await r.apply(HELLO, state="draft")
    changed = HELLO.replace("folder: demo", "folder: demo\n  title: Hallo")
    return "/workflows/hello/draft", {"definition": changed}, lambda: _count(r, _DRAFTS)


async def _take_edit_lock(r: ApiRig) -> Any:
    await r.apply(HELLO, state="draft")
    return "/workflows/hello/edit-lock", {}, lambda: _count(r, _LOCKS)


async def _release_edit_lock(r: ApiRig) -> Any:
    await r.apply(HELLO, state="draft")
    taken = await r.http.post(
        PREFIX + "/workflows/hello/edit-lock",
        json={},
        headers=auth("flow-admin", key=str(uuid.uuid4())),
    )
    assert taken.status_code == 200, taken.text  # noqa: PLR2004
    return "/workflows/hello/edit-lock/release", {}, lambda: _count(r, _LOCKS)


# The scratch copy of an incomplete draft (ADR 0215); a replay keeps its time.
_SCRATCH = "SELECT count(*)::text || max(saved_at)::text FROM flow_api.draft_scratch"


async def _save_draft_scratch(r: ApiRig) -> Any:
    await r.apply(HELLO, state="draft")
    body = {"definition": HELLO.replace("folder: demo", "folder: demo\n  title: Hallo")}
    return "/workflows/hello/draft/scratch", body, lambda: _count(r, _SCRATCH)


async def _delete_draft_scratch(r: ApiRig) -> Any:
    await r.apply(HELLO, state="draft")
    kept = await r.http.put(
        PREFIX + "/workflows/hello/draft/scratch",
        json={"definition": HELLO},
        headers=auth("flow-admin", key=str(uuid.uuid4())),
    )
    assert kept.status_code == 200, kept.text  # noqa: PLR2004
    return "/workflows/hello/draft/scratch", {}, lambda: _count(r, _SCRATCH)


async def _import_bundle(r: ApiRig) -> Any:
    return "/imports", {"bundle": await _exportable(r)}, lambda: _count(r, _DRAFTS)


async def _start_draft(r: ApiRig) -> Any:
    request = {
        "template": "leave-request",
        "who": {
            "team-lead": {"kind": "person", "subject": "P-ben"},
            "hr": {"kind": "group", "subject": "hr"},
        },
        "name": "leave",
        "folder": "demo",
        "title": "Urlaubsantrag",
        "service_account": "svc-flow-demo",
    }
    return "/start/drafts", request, lambda: _count(r, _DRAFTS)


async def _clone(r: ApiRig) -> Any:
    await _exportable(r)
    return "/workflows/hello/clone", {"new_name": "hello-two"}, lambda: _count(r, _DRAFTS)


_SHARES = "SELECT count(*) FROM flow_access.shares WHERE revoked_at IS NULL"


async def _create_share(r: ApiRig) -> Any:
    await r.apply(state="draft")
    body = {"workflow": "hello", "kind": "group", "subject": "/sales", "level": "run"}
    return "/shares", body, lambda: _count(r, _SHARES)


async def _revoke_share(r: ApiRig) -> Any:
    await r.apply(state="draft")
    share = Share(SubjectKind.GROUP, "/sales", ShareLevel.RUN, "dev", workflow="hello")
    share_id = await r.api.access.share(share, actor="P-adm")
    return f"/shares/{share_id}/revoke", {}, lambda: _count(r, _SHARES)


async def _move(r: ApiRig) -> Any:
    await r.apply(state="draft")
    await r.api.access.create_folder("/elsewhere", actor="rig")
    return "/workflows/hello/move", {"folder": "/elsewhere"}, lambda: _count(r, _DRAFTS)


async def _propose_publisher(r: ApiRig) -> Any:
    body = {"name": "Other", "public_key": public_key_text(Ed25519PrivateKey.generate())}
    sql = "SELECT count(*) FROM flow_api.bundle_publishers"
    return "/bundle-publishers", body, lambda: _count(r, sql)


async def _decide_publisher(r: ApiRig) -> Any:
    proposed = await Publishers(r.env.pool).propose(
        name="Other", key=public_key_text(Ed25519PrivateKey.generate()), actor="P-adm"
    )
    sql = "SELECT state FROM flow_api.bundle_publishers"
    path = f"/bundle-publishers/{proposed['key_id']}/decision"
    return path, {"decision": "approve", "reason": "compared"}, lambda: _count(r, sql)


async def _notified(r: ApiRig) -> Any:
    """An approval task whose assignee P-u-1 the directory knows without an
    address: one message on the task list, one failed mail delivery (ADR 0113)."""
    await r.env.pool.execute(
        "INSERT INTO flow_directory.persons (person_id, external_id, user_name, active, source)"
        " VALUES ('P-u-1', 'u-1', 'u-1', true, 'idp')"
    )
    await r.env.pool.execute(
        "INSERT INTO flow_directory.memberships (person_id, group_name) VALUES ('P-u-1', $1)", ALL
    )
    control = r.api.control
    assert isinstance(control, LocalControl)
    await control.notifications.configure_channel("mail", kind="mail", connection="notify-mail")
    await _decide_approval(r)
    return await r.env.pool.fetchrow(
        "SELECT id, notification_id FROM flow_api.notification_deliveries WHERE channel = 'mail'"
    )


def _deliveries(r: ApiRig, state: str) -> Callable[[], Awaitable[Any]]:
    sql = "SELECT count(*) FROM flow_api.notification_deliveries WHERE state = $1"
    return lambda: r.env.pool.fetchval(sql, state)


async def _read_notification(r: ApiRig) -> Any:
    row = await _notified(r)
    return f"/me/notifications/{row['notification_id']}/read", {}, _deliveries(r, "read")


async def _redeliver_notification(r: ApiRig) -> Any:
    row = await _notified(r)
    return f"/notifications/{row['id']}/redeliver", {}, _deliveries(r, "pending")


SETTABLE = HELLO.replace(
    "  triggers:", "  settings:\n    limit: {type: integer, default: 1}\n  triggers:"
)


def _settings_versions(r: ApiRig) -> Any:
    async def effect() -> Any:
        return [
            (x["version"], x["state"])
            for x in await r.env.rows(
                "SELECT version, state FROM flow_api.workflow_settings ORDER BY version"
            )
        ]

    return effect


async def _propose_settings(r: ApiRig) -> Any:
    await r.apply(SETTABLE, state="draft")
    return "/workflows/hello/settings", {"values": {"limit": 2}}, _settings_versions(r)


async def _decide_settings(r: ApiRig) -> Any:
    await r.apply(SETTABLE, state="draft")
    await SettingsStore(r.env.pool).propose("hello", {"limit": 2}, actor="P-a")
    body = {"decision": "approve", "reason": "ok"}
    return "/workflows/hello/settings/versions/1/decision", body, _settings_versions(r)


async def _set_quota(r: ApiRig) -> Any:
    sql = "SELECT count(*) FROM flow_api.run_quotas"
    return "/quotas", {"scope": "folder:/demo", "runs_per_day": 5}, lambda: _count(r, sql)


async def _link(r: ApiRig, approve: bool = True) -> Any:
    """A link of a stand-in add-on (ADR 0115), proposed and, if asked, approved."""
    control = r.api.control
    assert isinstance(control, LocalControl)  # noqa: S101 - the rig builds it
    declaration = {"api": 1, "source": "urn:papaia:addon:crm-standin", "actions": []}
    await r.env.pool.execute(
        "INSERT INTO flow_api.links (addon, provider, addon_version, declaration,"
        " declaration_digest, proposed_by) VALUES ('crm-standin', 'crm_standin', '1.0.0', $1,"
        " $2, 'file:addon/crm-standin/papaia-app.yaml')",
        declaration,
        "sha256:" + "a" * 64,
    )
    if approve:
        await control.links.decide(
            "crm-standin", approve=True, actor="P-x", reason="ok", digest="sha256:" + "a" * 64
        )

    async def effect() -> Any:
        row = await r.env.pool.fetchrow(
            "SELECT state, pending, secret_set_at FROM flow_api.links WHERE addon = 'crm-standin'"
        )
        return tuple(row)

    return effect


async def _decide_link(r: ApiRig) -> Any:
    effect = await _link(r, approve=False)
    body = {"decision": "approve", "reason": "ok", "declaration_digest": "sha256:" + "a" * 64}
    return "/links/crm-standin/decision", body, effect


async def _approve_link_at_install(r: ApiRig) -> Any:
    effect = await _link(r, approve=False)
    # The release at install is off unless switched on (ADR 0141).
    control = r.api.control
    assert isinstance(control, LocalControl)  # noqa: S101 - the rig builds it
    control.links.install = link_install.policy_from({"FLOW_LINK_APPROVE_AT_INSTALL": "on"})
    body = {"declaration_digest": "sha256:" + "a" * 64, "addon_version": "1.0.0"}
    return "/links/crm-standin/install-approval", body, effect


async def _suspend_link(r: ApiRig) -> Any:
    return "/links/crm-standin/suspend", {"reason": "incident"}, await _link(r)


async def _link_secret(r: ApiRig) -> Any:
    value = base64.b64encode(b"s" * 32).decode()
    return "/links/crm-standin/secret", {"value": value}, await _link(r)


async def _replay_link_event(r: ApiRig) -> Any:
    await _link(r)
    event = await r.env.pool.fetchval(
        "INSERT INTO flow_api.link_events (addon, event, reason, body)"
        " VALUES ('crm-standin', 'note.added', 'schema', '{}') RETURNING id"
    )
    sql = "SELECT count(*) FROM flow_api.link_events WHERE state = 'replay'"
    return f"/links/crm-standin/quarantine/{event}/replay", {}, lambda: _count(r, sql)


async def _discard_link_event(r: ApiRig) -> Any:
    await _link(r)
    event = await r.env.pool.fetchval(
        "INSERT INTO flow_api.link_events (addon, event, reason, body)"
        " VALUES ('crm-standin', 'note.added', 'schema', '{}') RETURNING id"
    )
    sql = "SELECT count(*) FROM flow_api.link_events WHERE state = 'discarded' AND body IS NULL"
    return f"/links/crm-standin/quarantine/{event}/discard", {}, lambda: _count(r, sql)


_CHANNEL_ROWS = (
    "SELECT (SELECT count(*) FROM flow_api.notification_channels WHERE enabled),"
    " (SELECT count(*) FROM flow_api.notification_channel_proposals)"
)


async def _mail_connection(r: ApiRig) -> None:
    """A connection of the provider mail in force for the channel commands."""
    control = r.api.control
    assert isinstance(control, LocalControl)  # noqa: S101 - the rig builds it
    binding = ConnectionBinding("team-mail", "mail@1", provider="mail")
    bound = {**control.environment.connections, "team-mail": binding}
    control.environment = dataclasses.replace(control.environment, connections=bound)
    control.base_environment = dataclasses.replace(control.base_environment, connections=bound)


async def _channel_rows(r: ApiRig) -> Any:
    return tuple(await r.env.pool.fetchrow(_CHANNEL_ROWS))


async def _configure_channel(r: ApiRig) -> Any:
    await _mail_connection(r)
    body = {"kind": "mail", "connection": "team-mail", "external": False}
    return "/notification-channels/team", body, lambda: _channel_rows(r)


async def _decide_channel(r: ApiRig) -> Any:
    await _mail_connection(r)
    await r.env.pool.execute(
        "INSERT INTO flow_api.notification_channel_proposals (name, kind, connection,"
        " max_data_class, external, proposed_by) VALUES ('partner', 'mail', 'team-mail',"
        " 'internal', true, 'P-a')"
    )
    body = {"decision": "approve", "reason": "ok"}
    return "/notification-channels/partner/decision", body, lambda: _channel_rows(r)


async def _disable_channel(r: ApiRig) -> Any:
    await r.env.pool.execute(
        "INSERT INTO flow_api.notification_channels (name, kind, connection)"
        " VALUES ('team', 'mail', 'team-mail')"
    )
    return "/notification-channels/team/disable", {"reason": "incident"}, lambda: _channel_rows(r)


SETUPS: dict[str, Setup] = {
    "save_template": _save_template,
    "remove_template": _remove_template,
    "discard_link_event": _discard_link_event,
    "configure_notification_channel": _configure_channel,
    "decide_notification_channel": _decide_channel,
    "disable_notification_channel": _disable_channel,
    "decide_link": _decide_link,
    "approve_link_at_install": _approve_link_at_install,
    "suspend_link": _suspend_link,
    "set_link_secret": _link_secret,
    "replay_link_event": _replay_link_event,
    "set_quota": _set_quota,
    "propose_settings": _propose_settings,
    "decide_settings": _decide_settings,
    "import_bundle": _import_bundle,
    "clone_workflow": _clone,
    "create_share": _create_share,
    "revoke_share": _revoke_share,
    "move_workflow": _move,
    "propose_publisher": _propose_publisher,
    "decide_publisher": _decide_publisher,
    "read_notification": _read_notification,
    "redeliver_notification": _redeliver_notification,
    "signal_workflow": _signal,
    "lift_host_lock": _lift_lock,
    "start_recertification": _start_recert,
    "confirm_recertification": _confirm_recert,
    "finish_directory_task": _finish_task,
    "activate_breakglass": _activate_breakglass,
    "confirm_breakglass": _confirm_breakglass,
    "end_breakglass": _end_breakglass,
    "open_support_view": _support_view,
    "hand_over_run": _hand_over,
    "create_delegation": _delegate,
    "create_my_setting_item": _my_deputy,
    "set_my_settings_group": _my_notifications,
    "erase_my_notifications": _erase_my_notifications,
    "set_workflow_settings": _my_workflow_settings,
    "submit_workflow_request": _submit_workflow_request,
    "decide_workflow_request": _decide_workflow_request,
    "revoke_my_delegation": _revoke_my_delegation,
    "revoke_my_delegation_purpose": _revoke_my_delegation_purpose,
    "change_my_setting_item": _end_my_deputy,
    "end_delegation": _end_delegation,
    "renew_delegation": _renew_delegation,
    "reauth_run": _reauth,
    "retire_workflow": _retire,
    "restore_version": _restore,
    "test_run_definition": _test_run_definition,
    "test_run_workflow": _test_run_workflow,
    "promote_workflow": _promote,
    "confirm_promotion": _confirm,
    "rollback_workflow": _rollback,
    "submit_release": _submit,
    "activate_release": _activate_release,
    "decide_release": _decide,
    "evaluate_release": _evaluate,
    "judge_version": _judge,
    "create_designation": _designate,
    "revoke_designation": _undesignate,
    "create_folder": _folder,
    "set_folder_title": _folder_title,
    "create_binding": _bind,
    "revoke_binding": _revoke,
    "set_switch": _switch,
    "apply_workflow": _apply,
    "create_start_draft": _start_draft,
    "save_draft": _save_draft,
    "take_edit_lock": _take_edit_lock,
    "release_edit_lock": _release_edit_lock,
    "save_draft_scratch": _save_draft_scratch,
    "delete_draft_scratch": _delete_draft_scratch,
    "start_run": _start,
    "start_webhook": _start_webhook,
    "submit_form": _submit_form,
    "cancel_run": _cancel,
    "retry_run": _retry,
    "bulk_runs": _bulk,
    "review_run": _review,
    "continue_run": _continue,
    "register_provider": _register,
    "decide_provider": _decide_provider,
    "maintain_provider": _maintain_provider,
    "create_connection": _create_connection,
    "decide_connection": _decide_connection,
    "decide_approval": _decide_approval,
    "decide_task": _decide_task,
    "submit_task_form": _submit_task_form,
    "set_calendar": _set_calendar,
    "set_approval_rules": _set_approval_rules,
    "set_trace_mode": _set_trace_mode,
    "set_workflow_trace_mode": _set_workflow_trace_mode,
    "request_trace_debug": _request_trace_debug,
    "approve_trace_debug": _approve_trace_debug,
    "end_trace_debug": _end_trace_debug,
    "set_deputy": _set_deputy,
    "create_subject_request": _subject_request,
    "propose_lookup": _propose_lookup,
    "decide_lookup": _decide_lookup,
    "grant_use_right": _grant,
    "revoke_use_right": _revoke_right,
    "grant_service_account_right": _grant_account,
    "revoke_service_account_right": _revoke_account_right,
    "set_secret": _set_secret,
    "delete_secret": _delete_secret,
    "reset_position": _reset,
    "replay_event": _replay,
}


@pytest.mark.parametrize("name", WRITES)
def test_repeated_idempotency_key_has_no_second_effect(
    dsn: str,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    name: str,
) -> None:
    # As if Flow told the people who use a workflow about debug (ADR 0241).
    monkeypatch.setattr(trace_debug, "NOTICE_SHOWN", True)

    # Retry and replay are operator duties; the administrator has no retry (3.3).
    roles = (
        ("flow-operator",)
        if name
        in (
            "retry_run",
            "continue_run",
            "bulk_runs",
            "replay_event",
            "activate_release",
            "promote_workflow",
            "rollback_workflow",
            "retire_workflow",
            "redeliver_notification",
        )
        else ("flow-admin",)
    )
    if name in (  # reviewers decide (3.3)
        "decide_release",
        "decide_provider",
        "decide_lookup",
        "decide_publisher",
        "decide_settings",
        "decide_link",
        "decide_notification_channel",
    ):
        roles = ("flow-reviewer",)
    if name in ("activate_breakglass", "end_breakglass"):  # SE-27
        roles = ("flow-breakglass",)
    if name == "open_support_view":  # SE-55: the folder role support
        roles = ("flow-user",)
    # SE-48 (b): an approval task is decided by an assignee with the scope.
    deciding = ("decide_approval", "decide_task", "submit_task_form")
    extra: dict[str, Any] = (
        {"scope": "flow:approval.decide", "azp": "flow-console"} if name in deciding else {}
    )
    if name in deciding:
        roles = ("flow-user",)
    if name == "create_subject_request":  # the data protection officer (ADR 0087)
        extra = {"sub": "dpo"}
    if name in ("create_my_setting_item", "erase_my_notifications"):  # a fresh sign-in
        extra = {"auth_time": time.time()}

    async def body() -> None:
        async with api_rig(dsn) as r:
            path, payload, effect = await SETUPS[name](r)
            before = await effect()
            url = PREFIX + path
            method = next(op.method for op in OPERATIONS if op.name == name)

            tagged: dict[str, str] = {}
            if name == "change_my_setting_item":  # under the item's tag (ADR 0124)
                items = await r.http.get(
                    PREFIX + "/me/settings/deputies/items", headers=auth(*roles, **extra)
                )
                tagged["If-Match"] = items.json()["items"][0]["etag"]
            if name == "save_draft":  # under the revision it was read with (ADR 0166)
                read = await r.http.get(PREFIX + "/workflows/hello/draft", headers=auth(*roles))
                tagged["If-Match"] = read.json()["etag"]
            if name == "set_my_settings_group":  # under the group's tag (contract v2)
                read = await r.http.get(PREFIX + "/me/settings", headers=auth(*roles, **extra))
                tagged["If-Match"] = read.json()["groups"]["notifications"]["etag"]

            async def send(body: dict[str, Any], headers: dict[str, str]) -> httpx.Response:
                return await r.http.request(method, url, json=body, headers=headers | tagged)

            first = await send(payload, auth(*roles, key="k-1", **extra))
            assert first.status_code in (200, 201), first.text
            after_first = await effect()
            assert after_first != before or name == "register_provider"
            again = await send(payload, auth(*roles, key="k-1", **extra))
            assert (again.status_code, again.json()) == (first.status_code, first.json())
            assert again.headers["idempotency-replayed"] == "true"
            assert await effect() == after_first
            other = dict(payload, extra=1)
            reused = await send(other, auth(*roles, key="k-1", **extra))
            # The routes of the personal area answer a reused key as its
            # conflict (409, contract v2) with Flow's code as module_code;
            # every other route as before.
            settings = me_settings.of_contract(
                next(op.path for op in OPERATIONS if op.name == name)
            )
            own = "module_code" if settings else "code"
            assert (reused.status_code, reused.json()[own]) == (
                409 if settings else 422,
                "FLOW-API-IDEMPOTENCY-KEY-REUSED",
            )
            missing = await send(payload, auth(*roles, **extra))
            assert missing.json()[own] == "FLOW-API-IDEMPOTENCY-KEY-REQUIRED"
            assert await effect() == after_first

    run(body())


# -- behaviour -----------------------------------------------------------------------------


def test_authentication_roles_and_languages(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with api_rig(dsn) as r:
            assert (await r.http.get(PREFIX + "/openapi.json")).status_code == 200
            anonymous = await r.http.get(PREFIX + "/runs")
            assert anonymous.status_code == 401
            assert anonymous.headers["www-authenticate"] == "Bearer"
            assert anonymous.headers["content-type"] == "application/problem+json"
            bad = await r.http.get(PREFIX + "/runs", headers={"Authorization": "Bearer x.y.z"})
            assert bad.json()["code"] == "FLOW-API-UNAUTHENTICATED"
            no_role = await r.http.get(PREFIX + "/runs", headers=auth("offline_access"))
            assert no_role.status_code == 403
            german = await r.http.post(
                PREFIX + "/runs",
                json={"workflow": "hello"},
                headers=auth("flow-auditor", key="k") | {"Accept-Language": "de-DE,de;q=0.9"},
            )
            assert german.status_code == 403
            assert german.json()["title"] == "Ihre Rolle erlaubt diese Aktion nicht."
            assert german.json()["code"] == "FLOW-ACCESS-NO-ROLE"
            assert german.json()["next"]
            # An author may store a draft but not activate (ADR 0043).
            author = auth("flow-author", key="a1")
            denied = await r.http.post(
                PREFIX + "/workflows", json={"definition": HELLO}, headers=author
            )
            # Without an approved release an author cannot activate (SE-13).
            assert denied.json()["code"] == "FLOW-RELEASE-APPROVAL-REQUIRED"
            # A deployer service account submits drafts only.
            robot = auth("flow-deployer", sub="ci", person="", key="d1")
            ci = await r.http.post(PREFIX + "/workflows", json={"definition": HELLO}, headers=robot)
            assert ci.json()["code"] == "FLOW-ACCESS-NO-BINDING"  # groups never bind services
            await r.api.access.bind(SubjectKind.SERVICE, "ci", "/", FolderRole.EDITOR, "dev", "t")
            await ServiceAccountRights(r.env.pool).grant(
                "svc-flow-demo", "use", "service", "ci", "dev", actor="t"
            )
            robot = auth("flow-deployer", sub="ci", person="", key="d2")
            ci = await r.http.post(PREFIX + "/workflows", json={"definition": HELLO}, headers=robot)
            assert ci.json()["code"] == "FLOW-RELEASE-APPROVAL-REQUIRED"
            robot = auth("flow-deployer", sub="ci", person="", key="d3")
            ci = await r.http.post(
                PREFIX + "/workflows", json={"definition": HELLO, "state": "draft"}, headers=robot
            )
            assert ci.json()["state"] == "draft"
            draft = await r.http.post(
                PREFIX + "/workflows",
                json={"definition": HELLO, "state": "draft"},
                headers=auth("flow-author", key="a2"),
            )
            assert draft.json()["state"] == "draft"
            not_active = await r.http.post(
                PREFIX + "/runs", json={"workflow": "hello"}, headers=auth("flow-user", key="u1")
            )
            assert not_active.json()["code"] == "FLOW-API-NOT-ACTIVE"
            # A failed request leaves no key behind: the same key works later.
            await r.apply()
            ok = await r.http.post(
                PREFIX + "/runs", json={"workflow": "hello"}, headers=auth("flow-user", key="u1")
            )
            assert ok.status_code == 201
            # Keys are per caller.
            other = await r.http.post(
                PREFIX + "/runs",
                json={"workflow": "hello"},
                headers=auth("flow-user", sub="u-2", key="u1"),
            )
            assert other.status_code == 201
            assert other.json()["run_id"] != ok.json()["run_id"]

    run(body())


def test_a_run_started_over_the_api_continues_the_trace_of_the_request(
    dsn: str,  # noqa: F811
) -> None:
    """OP-29, B-20 (ADR 0081): the API span continues the caller's
    traceparent and the run keeps it for its steps."""
    trace = "4bf92f3577b34da6a3ce929d0e0e4736"

    async def body() -> None:
        async with api_rig(dsn) as r:
            await r.apply()
            traced = HttpTelemetry(r.api.app(), Telemetry("flow-api"))
            transport = httpx.ASGITransport(app=traced)
            async with httpx.AsyncClient(transport=transport, base_url="http://flow") as http:
                answer = await http.post(
                    PREFIX + "/runs",
                    json={"workflow": "hello"},
                    headers={
                        **auth("flow-user", key="trace-1"),
                        "traceparent": f"00-{trace}-00f067aa0ba902b7-01",
                    },
                )
            assert answer.status_code == 201, answer.text  # noqa: PLR2004
            view = await r.env.layer.run(answer.json()["run_id"])
            assert view.traceparent is not None
            assert view.traceparent.split("-")[1] == trace
            # Without a collector the answer is as before (ADR 0237); with one
            # it names the trace the collector knows, and never the field.
            path = f"{PREFIX}/runs/{view.run_id}"
            shown = (await r.http.get(path, headers=auth("flow-user"))).json()
            assert shown["traceparent"] == view.traceparent
            assert "own_trace" not in shown
            r.env.layer.own_traces = EveryTrace()
            own = await r.env.layer.run(await r.start())
            r.env.layer.own_traces = None
            path = f"{PREFIX}/runs/{own.run_id}"
            shown = (await r.http.get(path, headers=auth("flow-user"))).json()
            assert own.own_trace is not None
            assert shown["traceparent"] == own.own_trace
            assert "own_trace" not in shown
            # Without the middleware there is no span, and no trace is invented.
            plain = await r.env.layer.run(await r.start())
            assert plain.traceparent is None

    run(body())


def test_workflow_and_run_lifecycle(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with api_rig(dsn) as r:
            reader = auth("flow-auditor")
            invalid = await r.http.post(
                PREFIX + "/workflows",
                json={"definition": HELLO.replace("duration: 1h", "for: 1h")},
                headers=auth("flow-admin", key="bad"),
            )
            assert invalid.status_code == 422
            assert {i["code"] for i in invalid.json()["issues"]} >= {"FLOW-SCHEMA-UNKNOWN-FIELD"}
            first = await r.apply()
            assert first["state"] == "active"
            assert first["deployment_digest"].startswith("sha256:")
            changed = await r.http.post(
                PREFIX + "/workflows/plan",
                json={"definition": HELLO.replace("1h", "2h")},
                headers=auth("flow-author"),
            )
            assert changed.json()["diff"]["changed_components"] == ["definition"]
            second = await r.apply(HELLO.replace("1h", "2h"))
            listed = (await r.http.get(PREFIX + "/workflows", headers=reader)).json()["workflows"]
            assert [(w["workflow"], w["id"]) for w in listed] == [("hello", second["id"])]
            got = (await r.http.get(PREFIX + "/workflows/hello", headers=reader)).json()
            assert [d["state"] for d in got["history"]] == ["active", "superseded"]
            assert (await r.http.get(PREFIX + "/workflows/nope", headers=reader)).status_code == 404
            run_id = await r.start()
            view = (await r.http.get(f"{PREFIX}/runs/{run_id}", headers=reader)).json()
            assert view["workflow"] == "hello"
            # HELLO names no title: the console shows the name (FLOW-051).
            assert view["workflow_title"] is None
            assert (view["started_by"], view["run_mode"]) == ("P-u-1", "service")
            # The auditor sees metadata only; the starting person sees the payload (SE-17).
            assert (view["payload_view"], view["input"]) == ("withheld", None)
            own = (await r.http.get(f"{PREFIX}/runs/{run_id}", headers=auth("flow-user"))).json()
            assert own["payload_view"] == "full"
            assert own["input"]["data"] == {}
            assert own["input"]["source"] == "urn:papaia:flow:api"
            # The start event names the person by id (ADR 0104).
            assert own["input"]["started_by"] == "P-u-1"
            other = auth("flow-user", sub="u-2")
            assert (await r.http.get(f"{PREFIX}/runs/{run_id}", headers=other)).status_code == 404
            runs = (await r.http.get(PREFIX + "/runs?workflow=hello", headers=reader)).json()
            assert [x["run_id"] for x in runs["runs"]] == [run_id]
            assert [x["workflow_title"] for x in runs["runs"]] == [None]
            busy = await r.http.post(
                f"{PREFIX}/runs/{run_id}/retry", headers=auth("flow-operator", key="r0")
            )
            assert busy.json()["code"] == "FLOW-API-CONFLICT"
            cancel = await r.http.post(
                f"{PREFIX}/runs/{run_id}/cancel",
                json={"reason": "test"},
                headers=auth("flow-operator", key="c"),
            )
            assert cancel.json()["state"] == "cancelled"
            again = await r.http.post(
                f"{PREFIX}/runs/{run_id}/cancel",
                json={"reason": "again"},
                headers=auth("flow-operator", key="c2"),
            )
            assert again.json()["code"] == "FLOW-API-CONFLICT"
            logs = (await r.http.get(f"{PREFIX}/runs/{run_id}/logs", headers=reader)).json()
            assert logs["journal"][-1]["target"] == "cancelled"
            assert logs["audit"][0]["actor"] == "P-u-1"
            assert (await r.http.get(f"{PREFIX}/runs/999/logs", headers=reader)).status_code == 404
            assert (await r.http.get(f"{PREFIX}/runs/x", headers=reader)).status_code == 400
            bad = await r.http.post(
                f"{PREFIX}/runs/{run_id}/review",
                json={"decision": "maybe", "reason": "x"},
                headers=auth("flow-operator", key="rv"),
            )
            assert bad.json()["code"] == "FLOW-API-INVALID-REQUEST"
            not_json = await r.http.post(
                PREFIX + "/workflows/validate", content=b"{", headers=auth("flow-author")
            )
            assert not_json.json()["code"] == "FLOW-API-INVALID-REQUEST"

    run(body())


def test_providers_subscriptions_and_events(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with api_rig(dsn) as r:
            reader = auth("flow-auditor")
            dep = await r.apply()
            seq = await r.event(dep["deployment_digest"])
            names = [
                p["name"]
                for p in (await r.http.get(PREFIX + "/providers", headers=reader)).json()[
                    "providers"
                ]
            ]
            assert names == ["demo"]
            prov = (await r.http.get(PREFIX + "/providers/demo", headers=reader)).json()
            assert prov["manifest"]["metadata"]["name"] == "demo"
            check = (
                await r.http.get(PREFIX + "/providers/demo/verification", headers=reader)
            ).json()
            assert check["ok"] is True
            assert (await r.http.get(PREFIX + "/providers/x", headers=reader)).status_code == 404
            broken = await r.http.post(
                PREFIX + "/providers",
                json={"manifest": {"metadata": {}}},
                headers=auth("flow-admin", key="p"),
            )
            assert broken.json()["code"] == "FLOW-API-INVALID-REQUEST"
            subs = (
                await r.http.get(PREFIX + "/subscriptions?provider=demo", headers=reader)
            ).json()
            assert [s["id"] for s in subs["subscriptions"]] == ["s1"]
            sub = (await r.http.get(PREFIX + "/subscriptions/s1", headers=reader)).json()
            assert sub["position"] == "p1"
            events = (await r.http.get(PREFIX + "/events?subscription=s1", headers=reader)).json()
            assert [e["sequence"] for e in events["events"]] == [seq]
            event = (await r.http.get(f"{PREFIX}/events/{seq}", headers=reader)).json()
            # Trigger payloads belong to a service run: no payload for the auditor.
            assert (event["payload_view"], event["envelope"]["data"]) == ("withheld", None)
            replay = await r.http.post(
                f"{PREFIX}/events/{seq}/replay", headers=auth("flow-operator", key="e")
            )
            assert replay.status_code == 201
            view = (
                await r.http.get(f"{PREFIX}/runs/{replay.json()['run_id']}", headers=reader)
            ).json()
            assert (view["started_by"], view["run_mode"], view["input"]) == ("", "service", None)
            long = await r.http.post(
                PREFIX + "/subscriptions/s1/reset-position",
                json={"position": "x" * 5000},
                headers=auth("flow-operator", key="long"),
            )
            assert long.json()["code"] == "FLOW-API-INVALID-REQUEST"
            missing = await r.http.post(
                PREFIX + "/subscriptions/nope/reset-position",
                json={"position": None},
                headers=auth("flow-operator", key="nope"),
            )
            assert missing.status_code == 404
            assert (
                json.loads((await r.http.get(f"{PREFIX}/events/99999", headers=reader)).text)[
                    "code"
                ]
                == "FLOW-API-NOT-FOUND"
            )

    run(body())


def test_idempotency_keys_expire(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with api_rig(dsn) as r:
            await r.apply()
            assert await r.api.idempotency.purge() == 0
            # submit, three decisions (reviewer, data owner, service account)
            # and the activation
            assert await r.api.idempotency.purge(keep_s=0) == 5  # noqa: PLR2004
            assert await load_active(r.api.deployments, r.api.interpreter) == 1

    run(body())


TICKED = HELLO.replace(
    "    - id: start\n      type: manual@1\n",
    "    - id: start\n      type: manual@1\n    - id: tick\n      type: demo/tick@1\n"
    "      config: {every: 1}\n",
)


def test_activation_binds_provider_triggers(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with api_rig(dsn) as r:
            first = await r.apply(TICKED)
            assert first["subscriptions"] == {"active": ["hello.tick"], "deactivated": []}
            row = await r.env.pool.fetchrow(
                "SELECT provider, trigger, config, deployment_digest, active, source"
                " FROM flow_providers.subscriptions WHERE id = 'hello.tick'"
            )
            assert (row["provider"], row["trigger"], row["active"]) == ("demo", "tick", True)
            assert row["config"] == {"every": 1}
            assert row["deployment_digest"] == first["deployment_digest"]
            assert row["source"] == "urn:papaia:flow:hello:tick"
            await r.env.pool.execute(
                "UPDATE flow_providers.subscriptions SET position = 'p9' WHERE id = 'hello.tick'"
            )
            second = await r.apply(TICKED.replace("every: 1", "every: 2"))
            row = await r.env.pool.fetchrow(
                "SELECT config, deployment_digest, position FROM flow_providers.subscriptions"
                " WHERE id = 'hello.tick'"
            )
            assert row["deployment_digest"] == second["deployment_digest"]
            assert row["config"] == {"every": 2}
            assert row["position"] == "p9"  # same provider trigger: position kept
            draft = await r.apply(HELLO, state="draft")
            assert "subscriptions" not in draft
            third = await r.apply(HELLO)
            assert third["subscriptions"] == {"active": [], "deactivated": ["hello.tick"]}
            assert (
                await r.env.pool.fetchval(
                    "SELECT active FROM flow_providers.subscriptions WHERE id = 'hello.tick'"
                )
                is False
            )
            unknown = await r.http.post(
                PREFIX + "/workflows",
                json={"definition": TICKED.replace("demo/tick@1", "nobody/tick@1")},
                headers=auth("flow-admin", key="unknown"),
            )
            assert unknown.status_code >= 400
            assert unknown.json()["code"] in (
                "FLOW-API-DEFINITION-INVALID",
                "FLOW-API-NOT-RUNNABLE",
            )

    run(body())


def test_provider_registration_needs_a_second_person(dsn: str) -> None:  # noqa: F811
    """ADR 0050: registered over the API is proposed; a reviewer who is not
    the registering person approves or rejects it; every step is chained."""

    async def body() -> None:
        async with api_rig(dsn) as r:
            reg = await r.http.post(
                PREFIX + "/providers",
                json={"manifest": manifest("other")},
                headers=auth("flow-admin", "flow-reviewer", sub="adm1", key="r1"),
            )
            assert (reg.status_code, reg.json()["state"]) == (201, "proposed")
            got = (await r.http.get(PREFIX + "/providers/other", headers=auth("flow-user"))).json()
            assert (got["state"], got["registered_by"], got["decision"]) == (
                "proposed",
                "P-adm1",
                None,
            )

            def decide(sub: str, key: str, *roles: str, decision: str = "approve") -> Any:
                return r.http.post(
                    PREFIX + "/providers/other/decision",
                    json={"decision": decision, "reason": "checked"},
                    headers=auth(*roles, sub=sub, key=key),
                )

            same = await decide("adm1", "d1", "flow-reviewer")
            assert (same.status_code, same.json()["code"]) == (403, "FLOW-PROVIDER-SAME-PERSON")
            author = await decide("aut", "d2", "flow-author")
            assert author.status_code == 403
            ok = await decide("rev", "d3", "flow-reviewer")
            assert (ok.status_code, ok.json()["state"]) == (200, "accepted")
            again = await decide("rev2", "d4", "flow-reviewer", decision="reject")
            assert (again.status_code, again.json()["code"]) == (409, "FLOW-PROVIDER-NOT-PROPOSED")
            got = (await r.http.get(PREFIX + "/providers/other", headers=auth("flow-user"))).json()
            assert (got["state"], got["decision"]["by"]) == ("accepted", "P-rev")
            unknown = await r.http.post(
                PREFIX + "/providers/none/decision",
                json={"decision": "approve", "reason": "x"},
                headers=auth("flow-reviewer", sub="rev", key="d5"),
            )
            assert unknown.status_code == 404
            # A new registration of the same name starts again at proposed.
            reg = await r.http.post(
                PREFIX + "/providers",
                json={"manifest": manifest("other"), "endpoint": "https://elsewhere:1"},
                headers=auth("flow-admin", sub="adm2", key="r2"),
            )
            assert reg.json()["state"] == "proposed"
            chain = await r.env.pool.fetch(
                "SELECT body::jsonb->>'action' AS action, body::jsonb->>'object' AS object,"
                " body::jsonb->'detail'->>'phase' AS phase FROM flow_gov.chain ORDER BY seq"
            )
            decided = [
                (c["object"], c["phase"]) for c in chain if c["action"] == "provider.decided"
            ]
            assert ("other=approve", "done") in decided
            assert ("other=approve", "failed") in decided

    run(body())


def test_templates_are_offered_to_authors(dsn: str) -> None:  # noqa: F811
    # FA-29 (ADR 0093): the editor starts a draft from a shipped template.
    async def body() -> None:
        async with api_rig(dsn) as r:
            author = auth("flow-author")
            listing = (await r.http.get(PREFIX + "/templates", headers=author)).json()
            x1 = next(t for t in listing["templates"] if t["case"] == "X1")
            assert x1["name"] == "press-alarm-ticket" and x1["cases"] >= 2  # noqa: PLR2004
            got = await r.http.get(f"{PREFIX}/templates/{x1['template']}", headers=author)
            assert got.status_code == 200
            assert got.json()["definition"].startswith("# X1")
            assert got.json()["regression"]["format"] == "flow.regression/1"
            missing = await r.http.get(PREFIX + "/templates/none", headers=author)
            assert missing.status_code == 404
            user = await r.http.get(PREFIX + "/templates", headers=auth("flow-user"))
            assert user.status_code == 403

    run(body())


SIGNALLED = """\
apiVersion: flow.papaia/v1beta1
kind: Workflow
metadata: {name: NAME, folder: demo}
spec:
  data_class: internal
  run_as: {mode: service, identity: svc-flow-demo}
  triggers:
    - id: start
      type: manual@1
  steps:
    - id: answer
      type: wait_signal@1
      signal: reply
      correlation: "${trigger.data.key}"
    - {id: done, type: end@1, outcome: succeeded}
"""


def test_a_person_starts_only_a_workflow_with_a_start_by_a_person(dsn: str) -> None:  # noqa: F811
    """ADR 0202: POST /runs starts only a workflow that declares a start by
    a person, and a start by hand is checked against its manual trigger."""

    async def body() -> None:
        async with api_rig(dsn) as r:
            await r.apply(HELLO.replace("type: manual@1", "type: workflow@1"))
            refused = await r.http.post(
                PREFIX + "/runs",
                json={"workflow": "hello"},
                headers=auth("flow-user", key=str(uuid.uuid4())),
            )
            assert (refused.status_code, refused.json()["code"]) == (
                409,
                "FLOW-RUN-NO-START-TRIGGER",
            )
            assert await _runs(r) == 0
            schema = (
                "type: manual@1\n"
                "      input_schema: {type: object, required: [order],"
                " properties: {order: {type: integer}}}"
            )
            await r.apply(HELLO.replace("type: manual@1", schema))
            wrong = await r.http.post(
                PREFIX + "/runs",
                json={"workflow": "hello", "input": {"order": "x"}},
                headers=auth("flow-user", key=str(uuid.uuid4())),
            )
            assert (wrong.status_code, wrong.json()["code"]) == (422, "FLOW-RUN-INPUT-INVALID")
            assert await _runs(r) == 0
            fits = await r.http.post(
                PREFIX + "/runs",
                json={"workflow": "hello", "input": {"order": 7}},
                headers=auth("flow-user", key=str(uuid.uuid4())),
            )
            assert fits.status_code == 201, fits.text  # noqa: PLR2004

    run(body())


def test_a_signal_wakes_only_the_correlated_run_of_its_workflow(dsn: str) -> None:  # noqa: F811
    # FA-35, ADR 0095: the signals API of a workflow.
    async def body() -> None:
        async with api_rig(dsn) as r:
            for name in ("ask", "other"):
                await r.apply(SIGNALLED.replace("NAME", name))
            runs = {}
            for name, key in (("ask", "k-1"), ("ask", "k-2"), ("other", "k-1")):
                answer = await r.http.post(
                    PREFIX + "/runs",
                    json={"workflow": name, "input": {"key": key}},
                    headers=auth("flow-user", key=str(uuid.uuid4())),
                )
                runs[(name, key)] = answer.json()["run_id"]
            await r.env.layer.claim("w", 5)
            signal = {"signal": "reply", "correlation": "k-1", "payload": {"text": "yes"}}
            sent = await r.http.post(
                PREFIX + "/workflows/ask/signals",
                json=signal,
                headers=auth("flow-user", key=str(uuid.uuid4())),
            )
            assert sent.status_code == 200, sent.text
            assert sent.json()["woken"] == [runs[("ask", "k-1")]]
            states = {k: (await r.env.layer.run(v)).state for k, v in runs.items()}
            assert states == {
                ("ask", "k-1"): "succeeded",
                ("ask", "k-2"): "waiting",
                ("other", "k-1"): "waiting",
            }
            view = await r.env.layer.run(runs[("ask", "k-1")])
            assert view.steps[0].output == {"text": "yes"}
            refused = await r.http.post(
                PREFIX + "/workflows/ask/signals",
                json=signal,
                headers=auth("flow-auditor", key=str(uuid.uuid4())),
            )
            assert refused.status_code == 403
            chained = await r.env.pool.fetch(
                "SELECT body FROM flow_gov.chain WHERE body::jsonb ->> 'action' = 'run.signalled'"
            )
            bodies = [json.loads(c["body"]) for c in chained]
            # Requested and done; the correlation can name a person and stays out.
            assert [b["detail"]["phase"] for b in bodies] == ["requested", "done"]
            assert {b["object"] for b in bodies} == {"ask/reply"}
            assert all("k-1" not in c["body"] for c in chained)

    run(body())


@pytest.mark.parametrize("mode", FOUR_EYES_MODES)
def test_the_registering_person_approves_only_with_four_eyes_off(
    dsn: str,  # noqa: F811
    mode: str,
) -> None:
    """ADR 0205: the provider registration follows the four-eyes setting."""

    async def body() -> None:
        async with api_rig(dsn) as r:
            await follow_four_eyes(r, mode)
            reg = await r.http.post(
                PREFIX + "/providers",
                json={"manifest": manifest("other")},
                headers=auth("flow-admin", "flow-reviewer", sub="adm1", key="r1"),
            )
            assert reg.status_code == 201, reg.text  # noqa: PLR2004
            own = await r.http.post(
                PREFIX + "/providers/other/decision",
                json={"decision": "approve", "reason": "checked"},
                headers=auth("flow-reviewer", sub="adm1", key="d1"),
            )
            if mode != "off":
                assert (own.status_code, own.json()["code"]) == (403, "FLOW-PROVIDER-SAME-PERSON")
                return
            assert (own.status_code, own.json()["state"]) == (200, "accepted"), own.text
            assert own.json()["selbstfreigabe"] is True
            rows = await r.env.pool.fetch("SELECT body FROM flow_gov.chain ORDER BY seq")
            bodies = [json.loads(row["body"]) for row in rows]
            done = [
                b
                for b in bodies
                if "provider" in b["action"] and (b.get("detail") or {}).get("selbstfreigabe")
            ]
            assert done, "the outcome entry flags the self-approval"

    run(body())
