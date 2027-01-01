"""Requests for workflows (issue 290, ADR 0235).

The first part needs no database. The API part needs ``FLOW_TEST_DSN``
(``make test-db``); flow-api runs there with its own database role and
reaches flow-control over its command interface, as in the bundle.
"""

from __future__ import annotations

import json
import uuid
from pathlib import Path
from typing import Any

import pytest
from api_support import add_folders, auth
from engine_support import dsn, run  # noqa: F401 - fixture
from services_support import PSEUDONYMS
from test_api_process import Separate, separate

from papaia_flow_access.model import FolderRole, SubjectKind
from papaia_flow_services import relay_routes, workflow_requests
from papaia_flow_services.api import OPERATIONS, PREFIX
from papaia_flow_services.problems import ApiError
from papaia_flow_services.relay_routes import STUDIO
from papaia_flow_services.subject_rights import SubjectRights

ORIGIN = {"X-Papaia-Origin-Label": "Studio / Einkauf"}


# -- without a database ----------------------------------------------------------------


def test_a_submission_is_checked_at_the_boundary() -> None:
    assert workflow_requests.submission(
        {"title": "  Invoice\tcheck ", "description": "Line 1\nLine 2", "app_ref": "purchase-app"}
    ) == {"title": "Invoice check", "description": "Line 1\nLine 2", "app_ref": "purchase-app"}
    assert workflow_requests.submission({"title": "x"})["description"] == ""
    for bad in (
        {},
        {"title": ""},
        {"title": "   "},
        {"title": "a\nb"},
        {"title": "x" * 201},
        {"title": "x", "description": "x" * 4001},
        {"title": "x", "description": "bell\x07"},
        {"title": "x", "app_ref": "a/b"},
        {"title": "x", "requested_by": "P-other"},
    ):
        with pytest.raises(ApiError) as refused:
            workflow_requests.submission(bad)
        assert refused.value.code == "FLOW-REQUEST-INVALID", bad


def test_a_decision_needs_a_reason_to_decline_and_a_workflow_to_link() -> None:
    assert workflow_requests.decision({"decision": "accept"}) == {
        "decision": "accept",
        "reason": None,
        "workflow": None,
    }
    assert workflow_requests.decision({"decision": "decline", "reason": " Exists already "}) == {
        "decision": "decline",
        "reason": "Exists already",
        "workflow": None,
    }
    assert workflow_requests.decision({"decision": "link", "workflow": "invoice-check"})[
        "workflow"
    ] == ("invoice-check")
    for bad in (
        {"decision": "approve"},
        {"decision": "decline"},
        {"decision": "decline", "reason": "  "},
        {"decision": "decline", "reason": "x" * 501},
        {"decision": "link"},
        {"decision": "link", "workflow": "Not A Name"},
        {"decision": "accept", "workflow": "invoice-check"},
        {"decision": "accept", "extra": 1},
    ):
        with pytest.raises(ApiError) as refused:
            workflow_requests.decision(bad)
        assert refused.value.code == "FLOW-REQUEST-INVALID", bad


def test_the_routes_write_only_where_they_decide() -> None:
    ops = {op.name: op for op in OPERATIONS}
    assert ops["submit_workflow_request"].writes and ops["decide_workflow_request"].writes
    for name in ("list_my_workflow_requests", "list_workflow_requests", "get_workflow_request"):
        assert not ops[name].writes
    routes = {(r.method, r.path): r for r in relay_routes.ROUTES}
    for key in (
        ("POST", "/workflow-requests"),
        ("GET", "/me/workflow-requests"),
        ("GET", "/workflow-requests/{request}"),
    ):
        assert routes[key].callers == {STUDIO}
    # The inbox and the decision are Flow's console only.
    assert ("GET", "/workflow-requests") not in routes
    assert ("POST", "/workflow-requests/{request}/decision") not in routes


# -- over the API (FLOW_TEST_DSN) -----------------------------------------------------


def _studio(sub: str, *, key: bool = False) -> dict[str, str]:
    return auth("flow-user", sub=sub, azp=STUDIO, groups=(), key=str(uuid.uuid4()) if key else None)


def _author(sub: str = "aut", *, key: bool = False) -> dict[str, str]:
    return auth("flow-author", sub=sub, groups=(), key=str(uuid.uuid4()) if key else None)


async def _submit(s: Separate, sub: str = "anna", **body: Any) -> Any:
    return await s.api.http.post(
        PREFIX + "/workflow-requests",
        json={"title": "Check incoming invoices", **body},
        headers=_studio(sub, key=True) | ORIGIN,
    )


async def _decide(s: Separate, request: int, body: dict[str, Any], sub: str = "aut") -> Any:
    return await s.api.http.post(
        f"{PREFIX}/workflow-requests/{request}/decision", json=body, headers=_author(sub, key=True)
    )


async def _chain(s: Separate) -> list[dict[str, Any]]:
    rows = await s.owner.env.pool.fetch("SELECT body FROM flow_gov.chain ORDER BY seq")
    return [json.loads(r["body"]) for r in rows if '"workflow_request.' in r["body"]]


def test_a_request_is_submitted_seen_and_declined_with_a_reason(  # noqa: PLR0915
    dsn: str,  # noqa: F811
    tmp_path: Path,
) -> None:
    async def body() -> None:
        async with separate(dsn, tmp_path) as s:
            http = s.api.http
            submitted = await _submit(
                s, description="Every invoice from suppliers.", app_ref="purchase-app"
            )
            assert submitted.status_code == 201, submitted.text  # noqa: PLR2004
            request = submitted.json()["id"]
            assert submitted.json()["state"] == "open"

            # The requester sees her own request, without who decides.
            mine = await http.get(PREFIX + "/me/workflow-requests", headers=_studio("anna"))
            assert mine.status_code == 200, mine.text  # noqa: PLR2004
            (own,) = mine.json()["requests"]
            assert {k: own[k] for k in ("id", "title", "app_ref", "origin", "state")} == {
                "id": request,
                "title": "Check incoming invoices",
                "app_ref": "purchase-app",
                "origin": "Studio / Einkauf",
                "state": "open",
            }
            assert "requested_by" not in own and "decided_by_name" not in own
            one = await http.get(f"{PREFIX}/workflow-requests/{request}", headers=_studio("anna"))
            assert one.json()["description"] == "Every invoice from suppliers."

            # Somebody else sees neither the inbox nor her request.
            refused = await http.get(PREFIX + "/workflow-requests", headers=_studio("ben"))
            assert (refused.status_code, refused.json()["code"]) == (403, "FLOW-ACCESS-NO-ROLE")
            hidden = await http.get(f"{PREFIX}/workflow-requests/{request}", headers=_studio("ben"))
            assert hidden.status_code == 404  # noqa: PLR2004
            # Through the relay even an author reads only her own requests.
            relayed = auth("flow-author", sub="aut", azp=STUDIO, groups=())
            hidden = await http.get(f"{PREFIX}/workflow-requests/{request}", headers=relayed)
            assert hidden.status_code == 404  # noqa: PLR2004
            assert (
                await http.get(PREFIX + "/me/workflow-requests", headers=_studio("ben"))
            ).json()["requests"] == []
            await s.owner.env.pool.execute(
                "INSERT INTO flow_directory.persons (person_id, external_id, user_name, active,"
                " source, display_name) VALUES ('P-anna', 'P-anna', 'anna', true, 'idp',"
                " 'Anna Berger')"
            )

            # The people who build workflows see it with the requester's name.
            inbox = await http.get(PREFIX + "/workflow-requests", headers=_author())
            assert inbox.status_code == 200, inbox.text  # noqa: PLR2004
            assert inbox.json()["open"] == 1
            (item,) = inbox.json()["requests"]
            assert (item["requested_by"], item["requested_by_name"]) == ("P-anna", "Anna Berger")

            # A decline needs a reason; a decider other than the realm roles is refused.
            missing = await _decide(s, request, {"decision": "decline"})
            assert (missing.status_code, missing.json()["code"]) == (400, "FLOW-REQUEST-INVALID")
            user = await http.post(
                f"{PREFIX}/workflow-requests/{request}/decision",
                json={"decision": "accept"},
                headers=_studio("ben", key=True),
            )
            assert (user.status_code, user.json()["code"]) == (403, "FLOW-ACCESS-NO-ROLE")
            declined = await _decide(
                s, request, {"decision": "decline", "reason": "The workflow invoice-in does it."}
            )
            assert declined.status_code == 200, declined.text  # noqa: PLR2004
            assert declined.json() == {"id": request, "state": "declined"}
            again = await _decide(s, request, {"decision": "accept"})
            assert (again.status_code, again.json()["code"]) == (409, "FLOW-REQUEST-CLOSED")

            (own,) = (
                await http.get(PREFIX + "/me/workflow-requests", headers=_studio("anna"))
            ).json()["requests"]
            assert (own["state"], own["reason"]) == ("declined", "The workflow invoice-in does it.")
            assert own["decided_at"] is not None
            closed = await http.get(PREFIX + "/workflow-requests", headers=_author())
            assert closed.json() == {"requests": [], "open": 0}
            everything = await http.get(PREFIX + "/workflow-requests?state=all", headers=_author())
            assert [r["state"] for r in everything.json()["requests"]] == ["declined"]

            # Audited: one entry per step, ids and states, never the texts.
            chain = await _chain(s)
            assert [e["action"] for e in chain] == [
                "workflow_request.submitted",
                "workflow_request.declined",
            ]
            assert chain[0]["actor"] == "P-anna" and chain[1]["actor"] == "P-aut"
            assert chain[1]["detail"]["requester"] == "P-anna"
            text = json.dumps(chain)
            assert "invoice-in does it" not in text and "Every invoice" not in text
            assert "Check incoming invoices" not in text

    run(body())


def test_a_request_is_accepted_and_linked_to_the_workflow_that_answers_it(
    dsn: str,  # noqa: F811
    tmp_path: Path,
) -> None:
    async def body() -> None:
        async with separate(dsn, tmp_path) as s:
            owner = s.owner
            await add_folders(owner.env.pool, ("/a", "/c"))
            access = owner.api.access
            for folder, people in (("/a", ("P-aut", "P-o2")), ("/c", ("P-o3", "P-o4"))):
                for person in people:
                    await access.bind(
                        SubjectKind.PERSON, person, folder, FolderRole.OWNER, "dev", "rig"
                    )
            await access.bind(SubjectKind.PERSON, "P-anna", "/a", FolderRole.RUNNER, "dev", "rig")
            text = (
                "apiVersion: flow.papaia/v1beta1\nkind: Workflow\n"
                "metadata: {name: invoice-in, folder: a, title: Incoming invoices}\n"
                "spec:\n  data_class: internal\n"
                "  run_as: {mode: service, identity: svc-flow-demo}\n"
                "  triggers:\n    - {id: start, type: manual@1}\n"
                "  steps:\n    - {id: done, type: end@1, outcome: succeeded}\n"
            )
            await owner.apply(text, state="draft")
            await owner.apply(text.replace("invoice-in, folder: a", "secret, folder: c"), "draft")
            request = (await _submit(s)).json()["id"]
            other = (await _submit(s, sub="ben")).json()["id"]

            accepted = await _decide(s, request, {"decision": "accept", "reason": "Next week"})
            assert accepted.json() == {"id": request, "state": "accepted"}
            twice = await _decide(s, request, {"decision": "accept"})
            assert twice.json()["code"] == "FLOW-REQUEST-CLOSED"
            # A workflow the decider may not see cannot be linked.
            unseen = await _decide(s, request, {"decision": "link", "workflow": "secret"})
            assert unseen.status_code == 404  # noqa: PLR2004
            unknown = await _decide(s, request, {"decision": "link", "workflow": "nothing"})
            assert unknown.status_code == 404  # noqa: PLR2004
            linked = await _decide(s, request, {"decision": "link", "workflow": "invoice-in"})
            assert linked.json() == {"id": request, "state": "done"}

            # Anna may see the workflow: she sees its name and title.
            (own,) = (
                await s.api.http.get(PREFIX + "/me/workflow-requests", headers=_studio("anna"))
            ).json()["requests"]
            assert own["state"] == "done"
            assert own["workflow"] == {"name": "invoice-in", "title": "Incoming invoices"}
            # Ben may not: his request linked to it says done, without the name.
            await _decide(s, other, {"decision": "link", "workflow": "invoice-in"})
            (his,) = (
                await s.api.http.get(PREFIX + "/me/workflow-requests", headers=_studio("ben"))
            ).json()["requests"]
            assert (his["state"], his["workflow"]) == ("done", None)
            actions = [e["action"] for e in await _chain(s)]
            assert actions.count("workflow_request.linked") == 2  # noqa: PLR2004
            assert "workflow_request.accepted" in actions

    run(body())


def test_a_person_has_a_limited_number_of_undecided_requests(
    dsn: str,  # noqa: F811
    tmp_path: Path,
) -> None:
    async def body() -> None:
        async with separate(dsn, tmp_path) as s:
            for _ in range(workflow_requests.OPEN_MAX):
                assert (await _submit(s)).status_code == 201  # noqa: PLR2004
            over = await _submit(s)
            assert (over.status_code, over.json()["code"]) == (409, "FLOW-REQUEST-LIMIT")
            # Another person is not held by Anna's requests.
            assert (await _submit(s, sub="ben")).status_code == 201  # noqa: PLR2004
            # A service account and a label from outside the platform's modules.
            service = auth("flow-user", sub="svc-x", person="", key=str(uuid.uuid4()))
            refused = await s.api.http.post(
                PREFIX + "/workflow-requests", json={"title": "x"}, headers=service
            )
            assert refused.status_code == 403  # noqa: PLR2004
            console = auth("flow-user", sub="cem", groups=(), key=str(uuid.uuid4()))
            plain = await s.api.http.post(
                PREFIX + "/workflow-requests", json={"title": "x"}, headers=console | ORIGIN
            )
            assert plain.status_code == 201, plain.text  # noqa: PLR2004
            (own,) = (
                await s.api.http.get(
                    PREFIX + "/me/workflow-requests",
                    headers=auth("flow-user", sub="cem", groups=()),
                )
            ).json()["requests"]
            assert own["origin"] is None
            # The officer's answer to a request of access lists them (Art. 15).
            pool = s.owner.env.pool
            rights = SubjectRights(pool, s.owner.env.layer, PSEUDONYMS)
            asked = await rights.handle(
                {"kind": "access", "reference": "DS-8", "person_id": "P-anna"}, "P-dpo"
            )
            answer = await rights.export(asked["id"])
            assert len(answer["workflow_requests"]) == workflow_requests.OPEN_MAX
            assert answer["workflow_requests"][0]["title"] == "Check incoming invoices"
            # Erasure (Art. 17) takes the person's requests with their texts.
            await rights.handle(
                {"kind": "erasure", "reference": "DS-9", "person_id": "P-anna"}, "P-dpo"
            )
            left = await pool.fetch(
                "SELECT requested_by FROM flow_api.workflow_requests ORDER BY id"
            )
            assert [r["requested_by"] for r in left] == ["P-ben", "P-cem"]

    run(body())
