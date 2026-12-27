"""The author's scratch copy of a draft that is not valid yet (ADR 0215).

The first part needs no database; the API part needs ``FLOW_TEST_DSN``.
"""

from __future__ import annotations

import uuid
from typing import Any

from api_support import ApiRig, api_rig, auth
from engine_support import dsn, run  # noqa: F401 - fixture

from papaia_flow_services.api import OPERATIONS, PREFIX
from papaia_flow_services.drafts import purge_draft_scratch

ANNA = "anna"
BEN = "ben"

VALID = (
    "apiVersion: flow.papaia/v1beta1\nkind: Workflow\n"
    "metadata: {name: leave, folder: demo, title: Urlaubsantrag}\n"
    "spec:\n  data_class: internal\n  run_as: {mode: caller}\n"
    "  triggers: [{id: start, type: manual@1}]\n"
    "  steps: [{id: done, type: end@1, outcome: succeeded}]\n"
)
# No trigger yet: not a valid definition, so no draft.
INCOMPLETE = (
    "apiVersion: flow.papaia/v1beta1\nkind: Workflow\n"
    "metadata: {name: leave, folder: demo, title: Urlaubsantrag}\n"
    "spec:\n  data_class: internal\n  run_as: {mode: caller}\n"
    "  triggers: []\n  steps: [{id: done, type: end@1, outcome: succeeded}]\n"
)


def test_the_scratch_routes_are_operations_of_the_draft_right() -> None:
    ops = {op.name: op for op in OPERATIONS}
    for name in (
        "save_draft_scratch",
        "get_draft_scratch",
        "delete_draft_scratch",
        "list_my_draft_scratch",
    ):
        assert ops[name].action == ops["save_draft"].action  # edit_draft
    assert ops["save_draft_scratch"].writes and ops["delete_draft_scratch"].writes
    assert not ops["get_draft_scratch"].writes
    assert (ops["save_draft_scratch"].method, ops["save_draft_scratch"].path) == (
        "PUT",
        "/workflows/{name}/draft/scratch",
    )


def _headers(sub: str, extra: dict[str, str] | None = None) -> dict[str, str]:
    return auth("flow-author", sub=sub, key=str(uuid.uuid4())) | (extra or {})


async def keep(r: ApiRig, sub: str, text: str, revision: str = "", name: str = "leave") -> Any:
    return await r.http.put(
        f"{PREFIX}/workflows/{name}/draft/scratch",
        json={"definition": text, "revision": revision},
        headers=_headers(sub),
    )


async def scratch(r: ApiRig, sub: str, name: str = "leave") -> Any:
    return await r.http.get(f"{PREFIX}/workflows/{name}/draft/scratch", headers=_headers(sub))


def test_an_incomplete_new_draft_is_kept_for_its_author_only(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with api_rig(dsn) as r:
            refused = await r.http.put(
                f"{PREFIX}/workflows/leave/draft",
                json={"definition": INCOMPLETE},
                headers=_headers(ANNA, {"If-None-Match": "*"}),
            )
            assert refused.status_code == 422  # noqa: PLR2004 - not valid yet
            kept = await keep(r, ANNA, INCOMPLETE)
            assert kept.status_code == 200, kept.text  # noqa: PLR2004
            back = await scratch(r, ANNA)
            assert back.json()["definition"] == INCOMPLETE
            assert back.json()["base_revision"] == ""
            assert back.json()["document"]["metadata"]["title"] == "Urlaubsantrag"
            listed = await r.http.get(f"{PREFIX}/me/draft-scratch", headers=_headers(ANNA))
            assert [(s["workflow"], s["title"], s["stored"]) for s in listed.json()["scratch"]] == [
                ("leave", "Urlaubsantrag", False)
            ]
            # Nobody else reads it, not even who may edit the folder.
            assert (await scratch(r, BEN)).status_code == 404  # noqa: PLR2004
            others = await r.http.get(f"{PREFIX}/me/draft-scratch", headers=_headers(BEN))
            assert others.json()["scratch"] == []
            # Another name than the path, or a text of no document, is refused.
            wrong = await keep(r, ANNA, INCOMPLETE, name="other")
            assert wrong.json()["code"] == "FLOW-API-INVALID-REQUEST"
            unread = await keep(r, ANNA, "a: [")
            assert unread.json()["code"] == "FLOW-API-INVALID-REQUEST"

            # The first valid save stores the draft and ends the scratch copy.
            saved = await r.http.put(
                f"{PREFIX}/workflows/leave/draft",
                json={"definition": VALID},
                headers=_headers(ANNA, {"If-None-Match": "*"}),
            )
            assert saved.status_code == 200, saved.text  # noqa: PLR2004
            assert (await scratch(r, ANNA)).status_code == 404  # noqa: PLR2004
            revision = saved.json()["revision"]

            # Broken again: kept under the revision it started from, named by the draft.
            await keep(r, ANNA, INCOMPLETE, revision)
            draft = await r.http.get(f"{PREFIX}/workflows/leave/draft", headers=_headers(ANNA))
            assert draft.json()["scratch"]["base_revision"] == revision
            seen = await r.http.get(f"{PREFIX}/workflows/leave/draft", headers=_headers(BEN))
            assert seen.json()["scratch"] is None
            # Ben cannot keep one while Anna holds the lock.
            blocked = await keep(r, BEN, INCOMPLETE, revision)
            assert blocked.json()["code"] == "FLOW-DRAFT-LOCKED"

            discarded = await r.http.delete(
                f"{PREFIX}/workflows/leave/draft/scratch", headers=_headers(ANNA)
            )
            assert discarded.json()["deleted"] is True
            assert (await scratch(r, ANNA)).status_code == 404  # noqa: PLR2004

    run(body())


def test_old_scratch_copies_and_those_of_inactive_persons_are_purged(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with api_rig(dsn) as r:
            await keep(r, ANNA, INCOMPLETE)
            assert await purge_draft_scratch(r.env.pool) == 0
            await r.env.pool.execute(
                "UPDATE flow_api.draft_scratch SET saved_at = saved_at - interval '31 days'"
            )
            assert await purge_draft_scratch(r.env.pool) == 1
            await keep(r, ANNA, INCOMPLETE)
            await r.env.pool.execute(
                "INSERT INTO flow_directory.persons (person_id, external_id, user_name, active,"
                " source) VALUES ('P-anna', 'P-anna', 'anna', false, 'idp')"
                " ON CONFLICT (person_id) DO UPDATE SET active = false"
            )
            assert await purge_draft_scratch(r.env.pool) == 1

    run(body())
