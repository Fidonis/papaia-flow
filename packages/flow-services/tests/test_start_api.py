"""Guided start, gallery and administration pages over the API (FL-02, FL-10;
FLO-11-A2/A3/A4, FLO-12-A2/A3/A5).

The first part needs no database; the API part needs ``FLOW_TEST_DSN``.
"""

from __future__ import annotations

import json
import uuid
from typing import Any

from api_support import ApiRig, api_rig, auth
from engine_support import dsn, run  # noqa: F401 - fixture

from papaia_flow_services import start_api
from papaia_flow_services.api import OPERATIONS, PREFIX
from papaia_flow_services.service_accounts import ServiceAccountRights

ACCOUNT = "svc-flow-demo"
LEAVE = {
    "trigger": "form",
    "fields": [
        {"key": "from", "label": "Von", "type": "date", "required": True},
        {"key": "to", "label": "Bis", "type": "date", "required": True},
    ],
    "approver": {"kind": "person", "subject": "P-ben"},
    "result": {"kind": "group", "subject": "hr"},
}
WHO = {
    "team-lead": {"kind": "person", "subject": "P-ben"},
    "hr": {"kind": "group", "subject": "hr"},
}
START = {"name": "leave", "folder": "demo", "title": "Urlaubsantrag", "service_account": ACCOUNT}


def _definition(workflow: str, account: str | None) -> str:
    run_as = f"{{mode: service, identity: {account}}}" if account else "{mode: caller}"
    return (
        "apiVersion: flow.papaia/v1beta1\nkind: Workflow\n"
        f"metadata: {{name: {workflow}, folder: demo}}\n"
        f"spec:\n  data_class: internal\n  run_as: {run_as}\n"
        "  triggers: [{id: start, type: manual@1}]\n"
        "  steps: [{id: done, type: end@1, outcome: succeeded}]\n"
    )


def test_the_overview_names_purpose_responsible_targets_and_workflows() -> None:
    """FLO-12-A2."""
    rights = [
        {"account": "svc-flow-hr", "right": "assign", "kind": "person", "subject": "P-dana"},
        {"account": "svc-flow-hr", "right": "use", "kind": "group", "subject": "/flow/hr"},
        {"account": "svc-flow-hr", "right": "assign", "kind": "person", "subject": "P-dana"},
    ]
    targets = [
        {"connection": "payroll", "subject": "svc-flow-hr"},
        {"connection": "archive", "subject": "svc-flow-hr"},
        {"connection": "crm", "subject": "svc-flow-sales"},
    ]
    library = [
        {"workflow": "leave", "folder": "hr", "definition": _definition("leave", "svc-flow-hr")},
        {"workflow": "mine", "folder": "demo", "definition": _definition("mine", None)},
        {"workflow": "broken", "folder": "demo", "definition": "spec: ["},
    ]
    assert start_api.overview(rights, targets, library) == [
        {
            "account": "svc-flow-hr",
            "purpose": "hr",
            "responsible": ["P-dana"],
            "users": [{"kind": "group", "subject": "/flow/hr"}],
            "targets": ["archive", "payroll"],
            "workflows": [{"workflow": "leave", "folder": "hr"}],
        },
        {
            "account": "svc-flow-sales",
            "purpose": "sales",
            "responsible": [],
            "users": [],
            "targets": ["crm"],
            "workflows": [],
        },
    ]


def test_the_pages_are_operations_with_their_rights() -> None:
    ops = {op.name: op for op in OPERATIONS}
    assert ops["list_start_templates"].action == ops["create_start_draft"].action
    assert ops["create_start_draft"].writes
    assert ops["create_start_draft"].body is not None
    assert ops["create_start_draft"].body["additionalProperties"] is False
    for name in ("admin_service_accounts", "admin_settings"):
        assert ops[name].action == ops["list_service_account_rights"].action  # flow-admin only
        assert not ops[name].writes


# -- over the API ---------------------------------------------------------------------


async def get(r: ApiRig, path: str, *roles: str, sub: str = "anna") -> Any:
    return await r.http.get(PREFIX + path, headers=auth(*roles, sub=sub))


async def post(r: ApiRig, path: str, body: Any, *roles: str, sub: str = "anna") -> Any:
    return await r.http.post(
        PREFIX + path, json=body, headers=auth(*roles, sub=sub, key=str(uuid.uuid4()))
    )


def test_an_author_takes_a_template_and_follows_the_guided_way(dsn: str) -> None:  # noqa: F811
    """FLO-11-A2/A3: a valid draft from either way, recorded in the chain."""

    async def body() -> None:
        async with api_rig(dsn) as r:
            listed = await get(r, "/start/templates", "flow-author")
            assert listed.status_code == 200, listed.text  # noqa: PLR2004
            gallery = {t["template"]: t for t in listed.json()["templates"]}
            assert len(gallery) >= 5  # noqa: PLR2004
            assert "locked" in gallery["weekly-overview"]  # no schedule provider in the rig
            assert "locked" not in gallery["leave-request"]
            taken = await post(
                r,
                "/start/drafts",
                {"template": "leave-request", "who": WHO} | START | {"name": "from-template"},
                "flow-author",
            )
            assert taken.status_code == 201, taken.text  # noqa: PLR2004
            assert (taken.json()["state"], taken.json()["start"]) == ("draft", "template")
            guided = await post(r, "/start/drafts", {"guided": LEAVE} | START, "flow-author")
            assert guided.status_code == 201, guided.text  # noqa: PLR2004
            assert (guided.json()["workflow"], guided.json()["start"]) == ("leave", "guided")
            # A start never becomes the newest version of a workflow that has the name.
            for again in ({"guided": LEAVE}, {"template": "leave-request", "who": WHO}):
                taken_name = await post(r, "/start/drafts", again | START, "flow-author")
                assert taken_name.status_code == 409, taken_name.text  # noqa: PLR2004
                assert taken_name.json()["code"] == "FLOW-CLONE-NAME-TAKEN"
            rows = await r.env.pool.fetch("SELECT body FROM flow_gov.chain ORDER BY seq")
            entries = [json.loads(row["body"]) for row in rows]
            saved = [e for e in entries if e["action"] == "workflow.draft_saved"]
            assert [e["object"] for e in saved] == ["from-template", "leave"]
            assert all(e["actor"] for e in saved)

    run(body())


def test_a_start_is_refused_without_rights_or_with_bad_answers(dsn: str) -> None:  # noqa: F811
    """FLO-11-A4: no new workflow for a person without the right of an author."""

    async def body() -> None:
        async with api_rig(dsn) as r:
            for path in ("/start/templates",):
                answer = await get(r, path, "flow-user")
                assert answer.status_code == 403, answer.text  # noqa: PLR2004
            refused = await post(r, "/start/drafts", {"guided": LEAVE} | START, "flow-user")
            assert refused.status_code == 403  # noqa: PLR2004
            cases: list[tuple[dict[str, Any], str]] = [
                ({"guided": LEAVE} | START | {"extra": 1}, "FLOW-API-INVALID-REQUEST"),
                ({"guided": {**LEAVE, "trigger": "event"}} | START, "FLOW-API-INVALID-REQUEST"),
                ({"template": "nope"} | START, "FLOW-API-NOT-FOUND"),
                (
                    {"guided": LEAVE} | START | {"service_account": "svc-flow-not-mine"},
                    "FLOW-SERVICE-ACCOUNT-NOT-ALLOWED",
                ),
            ]
            for request, code in cases:
                answer = await post(r, "/start/drafts", request, "flow-author")
                assert answer.json()["code"] == code, answer.text
            drafts = await r.env.pool.fetchval(
                "SELECT count(*) FROM flow_api.deployments WHERE state = 'draft'"
            )
            assert drafts == 0

    run(body())


def test_only_an_administrator_reads_the_administration_pages(dsn: str) -> None:  # noqa: F811
    """FLO-12-A2/A3/A5."""

    async def body() -> None:
        async with api_rig(dsn) as r:
            await ServiceAccountRights(r.env.pool).grant(
                "svc-flow-payroll", "assign", "person", "P-dana", "dev", actor="P-adm"
            )
            for path in ("/admin/service-accounts", "/admin/settings"):
                for role in ("flow-user", "flow-author", "flow-reviewer", "flow-operator"):
                    answer = await get(r, path, role, sub="cem")
                    assert answer.status_code == 403, (path, role, answer.text)  # noqa: PLR2004
                answer = await get(r, path + "?x=1", "flow-admin", sub="dana")
                assert answer.json()["code"] == "FLOW-API-INVALID-REQUEST"
            accounts = await get(r, "/admin/service-accounts", "flow-admin", sub="dana")
            assert accounts.status_code == 200, accounts.text  # noqa: PLR2004
            found = {a["account"]: a for a in accounts.json()["service_accounts"]}
            assert found["svc-flow-payroll"]["responsible"] == ["P-dana"]
            assert found["svc-flow-payroll"]["purpose"] == "payroll"
            settings = await get(r, "/admin/settings", "flow-admin", sub="dana")
            assert settings.status_code == 200, settings.text  # noqa: PLR2004
            report = settings.json()["connected_services"]
            assert report["mode"] == "standalone"
            assert {s["id"] for s in report["services"]} >= {"catalog", "model_gateway"}

    run(body())
