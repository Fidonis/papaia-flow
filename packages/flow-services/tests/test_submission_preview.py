"""The read-only preview of a submission in the plan answer and the submit
state of the library rows (FL-06, FLO-07-A1, FLO-27-A4, FL-36; ADR 0163).

``POST /workflows/plan`` answers a block ``submission`` computed by the same
``prepare`` as ``POST /releases``: risk level, reasons, slots, whether a
deputy is needed, whether the caller may submit and, if not, one reason code
of a closed list. The preview writes nothing, sends no command and names no
person or value of a version the caller may not see. Library rows carry
``may_submit`` with the same reason codes. Needs ``FLOW_TEST_DSN``.
"""

from __future__ import annotations

import json
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import pytest
from api_support import ALL, HELLO, ApiRig, api_rig, auth, classed
from engine_support import dsn, run  # noqa: F401 - fixture

from papaia_flow_access.model import FolderRole, SubjectKind
from papaia_flow_release.environment import ConnectionBinding, Environment
from papaia_flow_services import four_eyes, submission_preview
from papaia_flow_services.api import PREFIX
from papaia_flow_services.connections import UseRights
from papaia_flow_services.responsibility import ceilings_from

# Level T: the shared folder of the rig, run as the caller, no writing step.
T_TEXT = HELLO.replace("{mode: service, identity: svc-flow-demo}", "{mode: caller}").replace(
    "type: wait@1\n      duration: 1h", "type: set@1\n      values: {n: 1}"
)
# Level G: the same in a folder that only Anna reaches.
G_TEXT = T_TEXT.replace("folder: demo", "folder: mine")
# Level H with the slot of the service account (FLO-27-A4).
H_TEXT = HELLO
# Level K: data of employees.
K_TEXT = classed(T_TEXT, "employee")
# A5 moves files (``write``): a deputy is required (FL-36, EXI-P01).
A5 = (
    (Path(__file__).resolve().parents[3] / "deploy/reference/a5-continuous.yaml")
    .read_text(encoding="utf-8")
    .replace("folder: reference", "folder: demo")
)
FILES = {"dev-files": ConnectionBinding("dev-files", "files@1", "provider-files.internal")}
ANNA = ("flow-author", "flow-reviewer")
FIELDS = (
    "allowed",
    "reason",
    "risk_level",
    "risk_reasons",
    "slots",
    "deputy_required",
    "deputy",
    "four_eyes",
    "change_class",
    "changes",
    "compare",
    "refused",
)


def test_reason_codes_are_a_closed_list() -> None:
    assert submission_preview.REASONS == (
        "no_edit_right",
        "deputy_missing",
        "class_outside_role",
        "service_account_not_selectable",
        "already_in_review",
        "definition_invalid",
        "review_not_needed",
        "no_draft",
    )


@asynccontextmanager
async def rig(url: str) -> AsyncIterator[ApiRig]:
    """The rig with the files provider; Anna owns ``/mine`` alone, Anna and
    Bert are active persons of the directory."""
    async with api_rig(url, Environment("dev", connections=dict(FILES)), ("files",)) as r:
        for person in ("P-anna", "P-bert"):
            await r.env.pool.execute(
                "INSERT INTO flow_directory.persons (person_id, external_id, user_name, active,"
                " source) VALUES ($1, $1, $1, true, 'idp')",
                person,
            )
            await r.env.pool.execute(
                "INSERT INTO flow_directory.memberships (person_id, group_name) VALUES ($1, $2)",
                person,
                ALL,
            )
        await UseRights(r.env.pool).grant("dev-files", "group", ALL, "dev", actor="rig")
        await r.api.access.create_folder("/mine", actor="t")
        await r.api.access.bind(SubjectKind.PERSON, "P-anna", "/mine", FolderRole.OWNER, "dev", "t")
        yield r


async def _folder(r: ApiRig, path: str, *bindings: tuple[str, FolderRole]) -> None:
    """A folder with two owners of its own and ``bindings``."""
    await r.api.access.create_folder(path, actor="t")
    for owner in ("P-o1", "P-o2"):
        await r.api.access.bind(SubjectKind.PERSON, owner, path, FolderRole.OWNER, "dev", "t")
    for person, role in bindings:
        await r.api.access.bind(SubjectKind.PERSON, person, path, role, "dev", "t")


async def _post(r: ApiRig, path: str, body: Any, *roles: str, sub: str, **kw: Any) -> Any:
    headers = auth(*roles, sub=sub, key=str(uuid.uuid4()), **kw)
    return await r.http.post(PREFIX + path, json=body, headers=headers)


async def _preview(r: ApiRig, text: str, *roles: str, sub: str = "anna", **kw: Any) -> Any:
    answer = await _post(
        r, "/workflows/plan", {"definition": text}, *(roles or ANNA), sub=sub, **kw
    )
    assert answer.status_code == 200, answer.text  # noqa: PLR2004
    block: dict[str, Any] = answer.json()["submission"]
    assert set(block) == set(FIELDS), block
    return block


async def _submit(r: ApiRig, text: str, sub: str = "anna", **extra: Any) -> Any:
    return await _post(r, "/releases", {"definition": text, **extra}, *ANNA, sub=sub)


def _same(block: dict[str, Any], release: dict[str, Any]) -> None:
    """The preview names what the following submission writes."""
    assert (block["risk_level"], block["risk_reasons"], block["slots"]) == (
        release["risk_level"],
        release["risk_reasons"],
        release["slots"],
    )
    assert block["change_class"] == release["change_class"]


@pytest.mark.parametrize(
    ("text", "level", "slots"),
    [
        (T_TEXT, "T", ["reviewer"]),
        (H_TEXT, "H", ["reviewer", "data_owner", "service_account"]),
        (K_TEXT, "K", ["reviewer", "data_owner", "dpo"]),
    ],
)
def test_the_preview_is_the_release_of_a_following_submission(
    dsn: str,  # noqa: F811
    text: str,
    level: str,
    slots: list[str],
) -> None:
    async def body() -> None:
        async with rig(dsn) as r:
            block = await _preview(r, text)
            assert (block["allowed"], block["reason"]) == (True, None)
            assert (block["risk_level"], block["slots"]) == (level, slots)
            assert block["deputy_required"] is False
            # A first version: everything is new, the text compare is the text.
            assert block["changes"] == [{"kind": "first_version"}]
            assert all(line["op"] == "+" for line in block["compare"]["lines"])
            sent = await _submit(r, text)
            assert sent.status_code == 201, sent.text  # noqa: PLR2004
            _same(block, sent.json())

    run(body())


def test_level_g_alone_needs_no_review_and_names_the_self_approval(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with rig(dsn) as r:
            await four_eyes.record(r.env.pool, on=False)
            block = await _preview(r, G_TEXT)
            assert (block["allowed"], block["reason"]) == (False, "review_not_needed")
            assert (block["risk_level"], block["slots"], block["four_eyes"]) == (
                "G",
                ["self"],
                False,
            )
            refused = await _submit(r, G_TEXT)
            assert refused.json()["code"] == "FLOW-RELEASE-NOT-NEEDED"
            await four_eyes.record(r.env.pool, on=True)
            assert (await _preview(r, G_TEXT))["four_eyes"] is True

    run(body())


def test_an_imported_draft_at_level_g_gets_the_reviewer_slot(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with rig(dsn) as r:
            saved = await _post(
                r, "/workflows", {"definition": G_TEXT, "state": "draft"}, *ANNA, sub="anna"
            )
            assert saved.status_code == 201, saved.text  # noqa: PLR2004
            dep = await r.api.deployments.history("hello")
            await r.env.pool.execute(
                "INSERT INTO flow_api.deployment_origins (deployment_id, workflow,"
                " definition_digest, kind, bundle_digest, untrusted, imported_by)"
                " VALUES ($1, 'hello', $2, 'import', 'sha256:x', true, 'P-adm')",
                dep[0]["id"],
                dep[0]["definition_digest"],
            )
            block = await _preview(r, G_TEXT)
            assert (block["allowed"], block["risk_level"], block["slots"]) == (
                True,
                "G",
                ["reviewer"],
            )
            sent = await _submit(r, G_TEXT)
            assert sent.status_code == 201, sent.text  # noqa: PLR2004
            _same(block, sent.json())

    run(body())


def test_a_writing_workflow_needs_a_deputy_and_shows_the_stored_one(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with rig(dsn) as r:
            block = await _preview(r, A5)
            assert (block["allowed"], block["reason"]) == (False, "deputy_missing")
            assert (block["deputy_required"], block["deputy"]) == (True, None)
            sent = await _submit(r, A5, deputy="P-bert")
            assert sent.status_code == 201, sent.text  # noqa: PLR2004
            _same(block, sent.json())
            # Rejected: the stored deputy is the default of the next submission.
            release = sent.json()
            decided = await _post(
                r,
                f"/releases/{release['id']}/decision",
                {"slot": "reviewer", "decision": "reject", "reason": "Bitte Ziel prüfen"},
                "flow-reviewer",
                sub="rev",
            )
            assert decided.status_code == 200, decided.text  # noqa: PLR2004
            again = await _preview(r, A5)
            assert (again["allowed"], again["reason"]) == (True, None)
            assert again["deputy"] == "P-bert"

    run(body())


def test_each_reason_code_has_its_cause(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with rig(dsn) as r:
            # A definition that does not plan.
            broken = await _preview(r, T_TEXT.replace("type: set@1", "type: nothing@9"))
            assert (broken["allowed"], broken["reason"]) == (False, "definition_invalid")
            assert (broken["risk_level"], broken["slots"]) == (None, [])
            # The console names why: the codes of the refused check.
            assert broken["refused"], broken
            assert all(f["code"].startswith("FLOW-") for f in broken["refused"]), broken
            # A class above every build role of the caller (GV-20).
            ceilings = r.api.build_ceilings
            r.api.build_ceilings = ceilings_from("flow-author=internal")
            above = await _preview(r, K_TEXT, "flow-author", sub="anna")
            assert above["reason"] == "class_outside_role"
            r.api.build_ceilings = ceilings
            # A service account the caller may not name (FLO-27-A5).
            account = await _preview(
                r, H_TEXT.replace("svc-flow-demo", "svc-flow-unknown"), sub="anna"
            )
            assert account["reason"] == "service_account_not_selectable"
            # A pending release of the workflow.
            assert (await _submit(r, T_TEXT)).status_code == 201  # noqa: PLR2004
            pending = await _preview(r, T_TEXT.replace("n: 1", "n: 2"))
            assert (pending["allowed"], pending["reason"]) == (False, "already_in_review")
            # No right to store drafts in the folder: a person with the run right only.
            await _folder(r, "/runs", ("P-rita", FolderRole.RUNNER))
            runner = await _preview(
                r,
                T_TEXT.replace("folder: demo", "folder: runs"),
                "flow-author",
                sub="rita",
                groups=(),
            )
            assert (runner["allowed"], runner["reason"]) == (False, "no_edit_right")

    run(body())


def test_the_preview_writes_nothing_and_sends_no_command(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with rig(dsn) as r:

            async def no_command(*args: Any, **kwargs: Any) -> Any:
                raise AssertionError("the preview sent a command")

            async def counts() -> tuple[int, int, int, int]:
                return (
                    await r.env.val("SELECT count(*) FROM flow_api.releases"),
                    await r.env.val("SELECT count(*) FROM flow_gov.chain"),
                    await r.env.val("SELECT count(*) FROM flow_api.deployments"),
                    await r.env.val("SELECT count(*) FROM flow_api.workflow_deputies"),
                )

            before = await counts()
            sent = r.api.control.send
            r.api.control.send = no_command  # type: ignore[method-assign]
            try:
                for text in (T_TEXT, H_TEXT, K_TEXT, A5, G_TEXT):
                    await _preview(r, text)
            finally:
                r.api.control.send = sent  # type: ignore[method-assign]
            assert await counts() == before

    run(body())


def test_a_caller_without_sight_of_the_active_version_gets_no_diff_and_no_names(
    dsn: str,  # noqa: F811
) -> None:
    async def body() -> None:
        async with rig(dsn) as r:
            await r.apply(A5.replace("folder: demo", "folder: mine"), state="draft")
            await r.apply(T_TEXT)  # active in demo, by P-adm
            await _folder(r, "/other", ("P-eve", FolderRole.EDITOR))
            moved = T_TEXT.replace("folder: demo", "folder: other").replace("n: 1", "n: 9")
            answer = await _post(
                r, "/workflows/plan", {"definition": moved}, "flow-author", sub="eve", groups=()
            )
            assert answer.status_code == 200, answer.text  # noqa: PLR2004
            out = answer.json()
            block = out["submission"]
            assert (block["allowed"], block["reason"]) == (False, "no_edit_right")
            assert (block["changes"], block["compare"], block["deputy"]) == (None, None, None)
            assert (block["risk_level"], block["risk_reasons"], block["slots"]) == (None, [], [])
            assert out["diff"] is None
            shown = json.dumps(out)
            assert "P-adm" not in shown and "n: 1" not in shown

    run(body())


# -- library rows ------------------------------------------------------------------


async def _rows(r: ApiRig, path: str, sub: str, *roles: str, **kw: Any) -> dict[str, Any]:
    answer = await r.http.get(PREFIX + path, headers=auth(*roles, sub=sub, **kw))
    assert answer.status_code == 200, answer.text  # noqa: PLR2004
    return {w["workflow"]: w for w in answer.json()["workflows"]}


def _state(row: dict[str, Any]) -> tuple[bool, str | None]:
    return row["may_submit"], row["reason"]


def test_library_rows_say_whether_the_caller_may_submit(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with rig(dsn) as r:
            await _folder(
                r,
                "/lib",
                ("P-anna", FolderRole.OWNER),
                ("P-rita", FolderRole.RUNNER),
                ("P-rex", FolderRole.REVIEWER),
            )
            draft = T_TEXT.replace("folder: demo", "folder: lib")
            saved = await _post(
                r,
                "/workflows",
                {"definition": draft, "state": "draft"},
                *ANNA,
                sub="anna",
                groups=(),
            )
            assert saved.status_code == 201, saved.text  # noqa: PLR2004
            await r.apply(T_TEXT.replace("name: hello", "name: done"))  # active, no draft
            for path in ("/library", "/workflows"):
                rows = await _rows(r, path, "anna", *ANNA, groups=())
                assert _state(rows["hello"]) == (True, None)
                for sub in ("rita", "rex"):
                    other = await _rows(r, path, sub, "flow-author", "flow-reviewer", groups=())
                    assert _state(other["hello"]) == (False, "no_edit_right")
                admin = await _rows(r, path, "adm", "flow-admin")
                assert _state(admin["done"]) == (False, "no_draft")
            sent = await _post(r, "/releases", {"definition": draft}, *ANNA, sub="anna", groups=())
            assert sent.status_code == 201, sent.text  # noqa: PLR2004
            for path in ("/library", "/workflows"):
                rows = await _rows(r, path, "anna", *ANNA, groups=())
                assert _state(rows["hello"]) == (False, "already_in_review")

    run(body())
