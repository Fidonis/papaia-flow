"""The shipped templates S1, S2 and S4 work with the parts they show
(ADR 0118, ADR 0123): a failed run starts the failure notice, which tells the
owners and the starter through the outbox with metadata only; the archive
templates plan once the links of their add-ons are approved, against the
event data the archive declares. The add-ons are stand-in directories; no
mail leaves. Needs ``FLOW_TEST_DSN``."""

from __future__ import annotations

import json
import uuid
from pathlib import Path
from typing import Any

from api_support import ApiRig, api_rig, auth
from engine_support import dsn, run  # noqa: F401 - fixture
from link_support import CRM, write_addon
from test_event_identity import MEDIAWIKI, PAPERLESS
from test_links import _decide, _links
from test_notifications import person
from test_recovery_api import SECRET, handlers

from papaia_flow_definition.templates import Template, templates
from papaia_flow_engine.retry import Outcome
from papaia_flow_interpreter.executors import Call
from papaia_flow_release.environment import ConnectionBinding, Environment
from papaia_flow_services.api import PREFIX
from papaia_flow_services.commands import LocalControl

ORDER = """\
apiVersion: flow.papaia/v1beta1
kind: Workflow
metadata: {name: order, folder: demo}
spec:
  data_class: internal
  run_as: {mode: service, identity: svc-flow-demo}
  on_failure: {workflow: failure-notice}
  triggers:
    - {id: start, type: manual@1}
  steps:
    - {id: ship, type: notify@1, to: {groups: [stock]}, text: "ship ${trigger.data.item}"}
"""


def _template(case: str) -> Template:
    return next(t for t in templates() if t.case == case)


async def _mine(r: ApiRig, sub: str) -> list[dict[str, Any]]:
    answer = await r.http.get(PREFIX + "/me/notifications", headers=auth("flow-user", sub=sub))
    assert answer.status_code == 200, answer.text
    items: list[dict[str, Any]] = answer.json()["notifications"]
    return items


def test_the_failure_notice_tells_owners_and_starter_with_metadata_only(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with api_rig(dsn) as r:
            control = r.api.control
            assert isinstance(control, LocalControl)
            # flow-api knows the installation's address the run link points to
            # (FLOW_PUBLIC_URL), so the task list keeps the link (ADR 0159).
            r.api.own_urls = ("https://flow.example",)
            await r.apply(_template("S1").workflow)
            await r.apply(ORDER)
            # The directory is the source of the groups and roles of a person
            # it knows; the notice for the role flow-operator reaches its persons.
            await person(r.env.pool, "P-ops", groups=("/flow/all",), roles=("flow-operator",))
            await person(r.env.pool, "P-u-1", groups=("/flow/all",))
            started = await r.http.post(
                PREFIX + "/runs",
                json={"workflow": "order", "input": {"item": SECRET}},
                headers=auth("flow-user", key=str(uuid.uuid4())),
            )
            assert started.status_code == 201, started.text
            failed = started.json()["run_id"]
            (claim,) = await r.env.layer.claim("w1", 1)
            await r.env.layer.mark(claim)
            await r.env.layer.report(
                claim, Outcome.PERMANENT, {"code": "E-STOCK", "message": f"none of {SECRET}"}
            )
            assert await handlers(r).round() == 1
            (handler,) = await r.env.layer.runs(workflow="failure-notice")
            workflow = await r.api.interpreter.workflow(handler.deployment_digest)
            for _ in range(2):
                (claim,) = await r.env.layer.claim("w1", 1)
                assert claim.plan is not None
                call = Call(
                    run_id=claim.run_id,
                    step_id=claim.step_id,
                    type="notify@1",
                    config=claim.plan.config,
                    idempotency_key=f"{claim.run_id}/{claim.step_id}",
                    attempt=1,
                    data_class="internal",
                    run_as={},
                )
                await r.env.layer.mark(claim)
                result = await control.notifications.execute(
                    call, workflow, position=claim.idx, started_by=""
                )
                assert result.outcome is Outcome.OK, result.output
                await r.env.layer.report(claim, result.outcome, result.output)
            assert (await r.env.layer.run(handler.run_id)).state == "succeeded"
            (owner,) = await _mine(r, "ops")
            (starter,) = await _mine(r, "u-1")
            told = json.dumps([owner, starter])
            assert f"Run {failed} of order failed" in told
            assert "Error class: permanent" in told
            assert f"https://flow.example/api/v1/runs/{failed}" in told
            assert f"Your run {failed} of order did not finish" in told
            # Metadata only: nothing of the input or of the error text.
            assert SECRET not in told and "none of" not in told

    run(body())


# The link name the platform gives the archive's catalog entry
# `paperless.documents` (papaia-addons paperless): types `paperless_documents/...`.
ARCHIVE_LINK = "paperless-documents"
# The archive's declaration names the add-on it comes from.
ARCHIVE = {**PAPERLESS, "source": f"urn:papaia:addon:{ARCHIVE_LINK}"}


def test_the_archive_template_plans_once_both_links_are_approved(
    dsn: str,  # noqa: F811
    tmp_path: Path,
) -> None:
    async def body() -> None:
        archive = ARCHIVE
        crm = {**CRM, "source": "urn:papaia:addon:crm"}
        text = _template("S2").workflow
        author = auth("flow-author")
        bound = {"crm": ConnectionBinding("crm", "crm@1", provider="crm")}
        async with api_rig(dsn, Environment("dev", connections=bound)) as r:

            async def plan() -> dict[str, Any]:
                answer = await r.http.post(
                    PREFIX + "/workflows/plan", json={"definition": text}, headers=author
                )
                planned: dict[str, Any] = answer.json()
                return planned

            write_addon(tmp_path, ARCHIVE_LINK, archive)
            write_addon(tmp_path, "crm", crm)
            await _links(r).scan(tmp_path)
            before = await plan()
            # The template tells its clerks; the rig has no channel (ADR 0113).
            assert {i["code"] for i in before["issues"]} == {
                "FLOW-REL-UNKNOWN-CAPABILITY",
                "FLOW-NOTIFY-NO-CHANNEL",
            }
            for addon in (ARCHIVE_LINK, "crm"):
                assert (await _decide(r, addon)).status_code == 200
            after = await plan()
            assert after["ok"], after["issues"]
            assert {
                "tool:paperless_documents/document_added:read",
                "tool:paperless_documents/get_document:read",
                "tool:crm/find_customer:read",
                "tool:crm/add_note:write",
                "workflow:failure-notice:on_failure",
            } <= set(after["capabilities"])
            assert sorted(after["settings"]) == ["archive_url", "clerk_role", "note_prefix"]

    run(body())


def test_the_wiki_template_plans_once_both_links_are_approved(
    dsn: str,  # noqa: F811
    tmp_path: Path,
) -> None:
    async def body() -> None:
        text = _template("S4").workflow
        author = auth("flow-author")
        bound = {"wiki": ConnectionBinding("wiki", "wiki@1", provider="mediawiki")}
        async with api_rig(dsn, Environment("dev", connections=bound)) as r:

            async def plan() -> dict[str, Any]:
                answer = await r.http.post(
                    PREFIX + "/workflows/plan", json={"definition": text}, headers=author
                )
                planned: dict[str, Any] = answer.json()
                return planned

            write_addon(tmp_path, ARCHIVE_LINK, ARCHIVE)
            write_addon(tmp_path, "mediawiki", MEDIAWIKI)
            await _links(r).scan(tmp_path)
            assert {i["code"] for i in (await plan())["issues"]} == {"FLOW-REL-UNKNOWN-CAPABILITY"}
            for addon in (ARCHIVE_LINK, "mediawiki"):
                assert (await _decide(r, addon)).status_code == 200  # noqa: PLR2004
            after = await plan()
            assert after["ok"], after["issues"]
            assert {
                "tool:paperless_documents/document_added:read",
                "tool:mediawiki/create_page:write",
                "workflow:failure-notice:on_failure",
            } <= set(after["capabilities"])
            # The event names the document only: the run reads it in the archive.
            assert "tool:paperless_documents/get_document:read" in after["capabilities"]
            # Above the data class the wiki accepts, the release refuses.
            personal = text.replace("data_class: internal", "data_class: personal")
            answer = await r.http.post(
                PREFIX + "/workflows/plan", json={"definition": personal}, headers=author
            )
            assert "FLOW-REL-LINK-DATA-CLASS" in {i["code"] for i in answer.json()["issues"]}

    run(body())
