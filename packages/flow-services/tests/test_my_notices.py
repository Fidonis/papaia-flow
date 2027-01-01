"""The page "Meine Benachrichtigungen" (ADR 0113, amendment 4): the messages of
the person without those of tasks, page by page, and the count of the unread
ones in the navigation, which never keeps a page waiting."""

from __future__ import annotations

import asyncio
import uuid
from pathlib import Path
from typing import Any

import pytest
from api_support import ApiRig, api_rig, auth
from engine_support import dsn  # noqa: F401 - fixture
from engine_support import run as run_db
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import Route
from test_console import Rig
from test_console import run as run_console

from papaia_flow_services import console, console_shell
from papaia_flow_services.api import PREFIX
from papaia_flow_services.notifications import UNREAD_MAX


async def _store(r: ApiRig, person: str, kind: str, text: str) -> int:
    number: int = await r.env.pool.fetchval(
        "INSERT INTO flow_api.notifications (dedup_key, kind, run_id, step, workflow, folder,"
        " started_by, data_class, urgency, body, recipients, created_at)"
        " VALUES ($1, $2, 1, 's', 'meter', '', '', 'employee', 'info', $3, 1, now()) RETURNING id",
        str(uuid.uuid4()),
        kind,
        text,
    )
    await r.env.pool.execute(
        "INSERT INTO flow_api.notification_deliveries (notification_id, person_id, channel, mode,"
        " state, not_before, created_at, updated_at)"
        " VALUES ($1, $2, 'tasklist', 'full', 'sent', now(), now(), now())",
        number,
        person,
    )
    return number


def test_the_list_holds_the_own_messages_and_leaves_tasks_out(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with api_rig(dsn) as r:

            async def get(path: str, sub: str = "anna") -> Any:
                return await r.http.get(PREFIX + path, headers=auth("flow-user", sub=sub))

            first = await _store(r, "P-anna", "step", "one")
            await _store(r, "P-anna", "approval", "task")
            second = await _store(r, "P-anna", "step", "two")
            await _store(r, "P-ben", "step", "of Ben")

            async def ids(query: str) -> list[int]:
                answer = await get(f"/me/notifications?{query}")
                return [n["id"] for n in answer.json()["notifications"]]

            assert await ids("tasks=false") == [second, first]
            assert await ids(f"tasks=false&before={second}") == [first]
            assert len(await ids("")) == 3  # noqa: PLR2004 - as before, with the task
            assert (await get("/me/notifications?before=x")).status_code == 400  # noqa: PLR2004
            counted = await get("/me/notifications/summary")
            assert (counted.json(), counted.headers["cache-control"]) == (
                {"unread": 2},
                "no-store",
            )
            read = await r.http.post(
                f"{PREFIX}/me/notifications/{first}/read",
                json={},
                headers=auth("flow-user", sub="anna", key=str(uuid.uuid4())),
            )
            assert read.status_code == 200, read.text  # noqa: PLR2004
            assert (await get("/me/notifications/summary")).json() == {"unread": 1}
            assert (await get("/me/notifications/summary", "ben")).json() == {"unread": 1}
            assert (await get("/me/notifications/summary", "cem")).json() == {"unread": 0}

    run_db(body())


def test_a_message_of_a_restricted_run_is_shown_without_its_text(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with api_rig(dsn) as r:
            await r.apply()
            run_id = await r.start()
            number = await _store(r, "P-anna", "step", "Meter 12")
            await r.env.pool.execute("UPDATE flow_api.notifications SET run_id = $1", run_id)

            async def text() -> tuple[str, bool]:
                path = f"{PREFIX}/me/notifications/{number}"
                found = await r.http.get(path, headers=auth("flow-user", sub="anna"))
                listed = await r.http.get(
                    f"{PREFIX}/me/notifications", headers=auth("flow-user", sub="anna")
                )
                assert found.json() == listed.json()["notifications"][0]
                return found.json()["text"], found.json()["withheld"]

            assert await text() == ("Meter 12", False)
            await r.env.layer.cancel(run_id)
            await r.env.layer.restrict_run(run_id, True, actor="dpo", reason="t")
            shown, withheld = await text()
            assert ("Meter 12" in shown, withheld) == (False, True)
            await r.env.layer.restrict_run(run_id, False, actor="dpo", reason="t")
            assert await text() == ("Meter 12", False)

    run_db(body())


@pytest.mark.parametrize(
    ("answer", "label"),
    [
        ({"unread": 0}, "Meine Benachrichtigungen<"),
        ({"unread": 3}, "Meine Benachrichtigungen (3)<"),
        ({"unread": UNREAD_MAX}, "Meine Benachrichtigungen (99+)<"),
        ({"unread": "3"}, "Meine Benachrichtigungen<"),
        ([], "Meine Benachrichtigungen<"),
        (None, "Meine Benachrichtigungen<"),
        (RuntimeError("down"), "Meine Benachrichtigungen<"),
    ],
)
def test_the_navigation_counts_what_is_unread_and_waits_for_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, answer: Any, label: str
) -> None:
    monkeypatch.setattr(console, "UNREAD_S", 0.05)

    async def summary(request: Request) -> Response:
        assert request.headers["authorization"].startswith("Bearer ")
        if isinstance(answer, Exception):
            raise answer
        if answer is None:
            await asyncio.sleep(5)
        return JSONResponse(answer)

    async def scenario(r: Rig) -> None:
        r.api.router.routes.append(Route("/api/v1/me/notifications/summary", summary))
        await r.sign_in(return_to="/")
        page = await r.browser.get("/notifications", headers={"accept-language": "de"})
        assert page.status_code == 200  # noqa: PLR2004
        assert label in page.text
        # The heading and the title of the page stay without the count.
        assert "<h1>Meine Benachrichtigungen</h1>" in page.text

    run_console(tmp_path, scenario)


def test_one_message_belongs_to_the_entry_of_the_list() -> None:
    assert console_shell.nav_current("/notifications/7") == "/notifications"
    assert console_shell.title_key("/notifications/7") == "notice_title"
    assert console_shell.UNREAD_MAX == UNREAD_MAX
