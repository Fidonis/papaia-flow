"""The notice of debug and who was told (TEL-16; ADR 0246).

What a person enters may leave content only if their page had shown the notice
before. The tests need ``FLOW_TEST_DSN``.
"""

from __future__ import annotations

import dataclasses
import json
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

import pytest
from api_support import HELLO, ApiRig, api_rig, approvals_of, auth
from engine_support import dsn, run  # noqa: F401 - fixture
from test_approvals import CLERKS, CONSOLE, DECIDE, _waiting_offer, berlin
from test_subflows import CHILD, parent, start_step
from test_trace_debug import REASON, Debug
from test_trace_debug import rigged as debug_rig

from papaia_flow_access.model import FolderRole, SubjectKind
from papaia_flow_engine.interface import NOBODY_ENTERED
from papaia_flow_engine.run_lines import lines
from papaia_flow_services import recovery, trace_debug, trace_notice
from papaia_flow_services.api import PREFIX
from papaia_flow_services.run_delegation import migrate_delegations
from papaia_flow_services.stack_restore import PostRestored, post_restore
from papaia_flow_services.subflows import Subflows

HEADER = "X-Flow-Debug-Notice"


@pytest.fixture(autouse=True)
def notice(monkeypatch: pytest.MonkeyPatch) -> None:
    """As it is once the notice is delivered."""
    monkeypatch.setattr(trace_debug, "NOTICE_SHOWN", True)


@asynccontextmanager
async def rigged(dsn: str, mode: str = "off") -> AsyncIterator[Debug]:  # noqa: F811
    """With a receiver of traces: only then a run keeps the state."""
    async with debug_rig(dsn, mode) as d:
        d.r.env.layer.own_traces = d.modes
        yield d


async def _post_restore(r: ApiRig, *, collector: bool = False) -> PostRestored:
    async with r.env.pool.acquire() as con:
        await con.execute(
            "DROP SCHEMA IF EXISTS flow_delegation CASCADE;"
            " DROP TABLE IF EXISTS public.flow_delegation_migrations"
        )
        await migrate_delegations(con)
    return await post_restore(r.env.pool, r.env.layer, None, collector=collector)


async def _release(d: Debug, workflow: str = "hello") -> int:
    """Debug of ``workflow``, asked for by one person and released by another."""
    debug = d.control.trace_debug
    number = (await debug.request(workflow, "find a fault", "P-adm"))["id"]
    await debug.approve(workflow, number, "P-adm2", admin=True)
    return int(number)


async def _end(d: Debug, number: int, workflow: str = "hello") -> None:
    await d.control.trace_debug.end(workflow, number, "P-adm", released=True)


async def _notice(r: ApiRig, **query: Any) -> Any:
    answer = await r.http.get(PREFIX + "/debug-notice", params=query, headers=auth("flow-admin"))
    assert answer.status_code == 200, answer.text
    return answer.json()


async def _start(
    r: ApiRig, shown: str | None, *, workflow: str = "hello", azp: str | None = CONSOLE
) -> int:
    headers = auth("flow-user", key=str(uuid.uuid4()), azp=azp)
    if shown is not None:
        headers[HEADER] = shown
    answer = await r.http.post(
        PREFIX + "/runs", json={"workflow": workflow, "input": {}}, headers=headers
    )
    assert answer.status_code == 201, answer.text
    return int(answer.json()["run_id"])


async def _told(r: ApiRig, run_id: int) -> bool:
    return run_id in await trace_notice.told(r.env.pool, [run_id])


# --- the order (TEL-16) -----------------------------------------------------


def test_tel_16_content_only_when_the_page_had_shown_the_notice_before(
    dsn: str,  # noqa: F811
) -> None:
    async def body() -> None:
        async with rigged(dsn) as d:
            r = d.r
            assert (await _notice(r, workflow="hello"))["notice"] is None
            before = await _start(r, None)
            number = await _release(d)
            said = (await _notice(r, workflow="hello"))["notice"]
            assert said["ids"] == [number]
            assert 6 * 86400 < said["seconds_left"] <= 7 * 86400
            # A run from before, a page that was open already, an old notice and a
            # made-up value: measurements only.
            assert not await _told(r, before)
            for shown in (None, "", str(number + 1), "x", f"{number};1"):
                assert not await _told(r, await _start(r, shown))
            # No page of Flow: whatever they send.
            for azp in (None, "papaia-studio", "flow-cli"):
                assert not await _told(r, await _start(r, str(number), azp=azp))
            assert await _told(r, await _start(r, str(number)))
            assert await _told(r, await _start(r, f"7,{number}"))

    run(body())


def test_tel_16_a_start_cannot_say_itself_that_it_was_told(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with rigged(dsn) as d:
            await _release(d)
            run_id = await _start(d.r, None)
            view = await d.r.env.layer.run(run_id)
            start = dataclasses.asdict(recovery.retry_start(view, "P-u-1")) | {"data_of": None}
            start["told_at"] = NOBODY_ENTERED
            made = await d.control.send("start", {"start": start}, uuid.uuid4().hex * 2)
            assert not await _told(d.r, made["run_id"])

    run(body())


def test_tel_16_a_release_given_later_needs_a_new_notice(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with rigged(dsn) as d:
            first = await _release(d)
            run_id = await _start(d.r, str(first))
            assert await _told(d.r, run_id)
            await _end(d, first)
            assert not await _told(d.r, run_id)
            second = await _release(d)
            assert not await _told(d.r, run_id)
            assert not await _told(d.r, await _start(d.r, str(first)))
            assert await _told(d.r, await _start(d.r, str(second)))

    run(body())


def test_tel_16_a_repeated_run_has_the_state_of_the_one_its_data_is_from(
    dsn: str,  # noqa: F811
) -> None:
    async def body() -> None:
        async with rigged(dsn) as d:
            number = await _release(d)
            for shown in (str(number), None):
                run_id = await _start(d.r, shown)
                await d.r.env.layer.cancel(run_id, actor="t", reason="t")
                # Whoever repeats it sees the notice; who entered the data counts.
                headers = auth("flow-user", key=str(uuid.uuid4()), azp=CONSOLE)
                answer = await d.r.http.post(
                    f"{PREFIX}/runs/{run_id}/retry",
                    json={},
                    headers=headers | {HEADER: str(number)},
                )
                assert answer.status_code == 201, answer.text
                assert await _told(d.r, answer.json()["run_id"]) is (shown is not None)

    run(body())


@pytest.mark.parametrize("told", [True, False])
def test_tel_16_a_later_input_without_the_notice_ends_the_content_for_good(
    dsn: str,  # noqa: F811
    told: bool,
) -> None:
    async def body() -> None:
        async with rigged(dsn) as d:
            r = d.r
            first = await _waiting_offer(r)
            await r.env.layer.cancel(first, actor="t", reason="t")
            number = await _release(d, "offer")
            run_id = await _start_offer(r, number)
            assert await r.env.layer.claim("w1", 5) == []
            await approvals_of(r).sync()
            task = await r.env.pool.fetchrow(
                "SELECT id, parameter_hash FROM flow_api.approval_tasks WHERE run_id = $1", run_id
            )
            clerk: dict[str, Any] = {"sub": "c-1", "groups": CLERKS}
            asked = await r.http.get(
                PREFIX + "/debug-notice",
                params={"task": task["id"]},
                headers=auth("flow-user", **clerk),
            )
            assert asked.json()["notice"]["ids"] == [number]
            assert asked.json()["content"] is True
            headers = auth("flow-user", key=str(uuid.uuid4()), scope=DECIDE, azp=CONSOLE, **clerk)
            vote = {"outcome": "approved", "parameter_hash": task["parameter_hash"]}
            taken: list[bool] = []
            signal = r.env.layer.signal

            async def taking(*args: Any, **kw: Any) -> None:
                taken.append(await _told(r, run_id))
                await signal(*args, **kw)

            r.env.layer.signal = taking  # type: ignore[method-assign]
            vote["form"] = {"draft": "what I think"}
            decided = await r.http.post(
                f"{PREFIX}/approvals/{task['id']}/decision",
                json=vote,
                headers=headers | ({HEADER: str(number)} if told else {}),
            )
            assert decided.status_code == 200, decided.text
            # Settled before the run takes the input.
            assert taken == [told]
            assert await _told(r, run_id) is told
            shown = await _notice(r, run=run_id)
            assert shown["content"] is told

    run(body())


async def _start_offer(r: ApiRig, number: int) -> int:
    headers = auth("flow-user", key=str(uuid.uuid4()), azp=CONSOLE) | {HEADER: str(number)}
    body = {"workflow": "offer", "input": {"kunde": "Muster GmbH"}}
    answer = await r.http.post(PREFIX + "/runs", json=body, headers=headers)
    assert answer.status_code == 201, answer.text
    return int(answer.json()["run_id"])


def test_tel_16_a_signal_from_outside_ends_the_content(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with rigged(dsn) as d:
            waits = HELLO.replace("type: wait@1", "type: wait_signal@1").replace(
                "duration: 1h", "signal: go, correlation: c1".replace(", ", "\n      ")
            )
            await d.r.apply(waits)
            run_id = await _start(d.r, str(await _release(d)))
            assert await d.r.env.layer.claim("w1", 5) == []
            assert await _told(d.r, run_id)
            args = {"workflow": "hello", "signal": "go", "correlation": "c1", "payload": {"a": 1}}
            assert (await d.control.signal(args))["woken"] == [run_id]
            assert not await _told(d.r, run_id)

    run(body())


# --- a workflow as a part of another one ------------------------------------


@pytest.mark.parametrize("told", [True, False])
def test_tel_16_the_people_of_the_workflow_above_are_told_of_debug_below(
    dsn: str,  # noqa: F811
    told: bool,
) -> None:
    async def body() -> None:
        async with rigged(dsn) as d:
            r = d.r
            await r.apply(parent((await r.apply(CHILD))["deployment_digest"]))
            number = await _release(d, "child")
            assert (await _notice(r, workflow="parent"))["notice"]["ids"] == [number]
            assert (await _notice(r, workflow="hello"))["notice"] is None
            above = await _start(r, str(number) if told else None, workflow="parent")
            _, result = await start_step(
                r, Subflows(r.env.pool, r.env.layer, r.api.deployments, r.api.interpreter)
            )
            below = result.output["run_id"]
            assert await _told(r, below) is told
            # The run above has no release of its own.
            assert not await _told(r, above)

    run(body())


# --- what the notice says ---------------------------------------------------


def test_tel_16_the_notice_goes_with_every_end(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with rigged(dsn) as d:
            number = await _release(d)
            run_id = await _start(d.r, str(number))
            assert (await _notice(d.r, run=run_id)) | {"notice": None} == {
                "notice": None,
                "content": True,
                "again_s": trace_notice.ASK_AGAIN_S,
            }
            await _end(d, number)
            gone = await _notice(d.r, workflow="hello")
            assert gone == {
                "notice": None,
                "content": None,
                "again_s": trace_notice.ASK_AGAIN_S,
            }
            d.r.api.collector = False
            assert (await _notice(d.r, workflow="hello"))["again_s"] is None

    run(body())


def test_tel_16_only_who_may_see_it_learns_of_the_notice(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with rigged(dsn) as d:
            number = await _release(d)
            run_id = await _start(d.r, str(number))
            stranger = auth("flow-user", sub="stranger", groups=())
            url = PREFIX + "/debug-notice"
            asked: tuple[dict[str, Any], ...] = (
                {"workflow": "hello"},
                {"run": run_id},
                {"task": 1},
            )
            for query in asked:
                answer = await d.r.http.get(url, params=query, headers=stranger)
                assert answer.status_code in (403, 404), query
                assert str(number) not in answer.json().get("detail", "")
            both: dict[str, Any] = {"workflow": "hello", "run": run_id}
            for query in ({}, both):
                answer = await d.r.http.get(url, params=query, headers=auth("flow-admin"))
                assert answer.status_code == 400

    run(body())


# --- the second person ------------------------------------------------------


async def _person(r: ApiRig, person: str, *roles: str) -> None:
    await r.env.sql(
        "INSERT INTO flow_directory.persons (person_id, external_id, user_name, active, source,"
        " roles) VALUES ($1, $1, $1, true, 'idp', $2)"
        " ON CONFLICT (person_id) DO UPDATE SET roles = EXCLUDED.roles",
        person,
        list(roles),
    )


async def _notified(r: ApiRig) -> set[str]:
    rows = await r.env.rows(
        "SELECT DISTINCT d.person_id FROM flow_api.notification_deliveries d"
        " JOIN flow_api.notifications n ON n.id = d.notification_id WHERE n.kind = 'trace_debug'"
    )
    return {x["person_id"] for x in rows}


def test_tel_16_a_request_reaches_exactly_who_can_release_it(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with rigged(dsn, "on") as d:
            r = d.r
            for person in ("P-adm", "P-adm2", "P-far"):
                await _person(r, person, "flow-admin")
            for person in ("P-dpo", "P-own-dpo", "P-plain", "P-sub"):
                await _person(r, person, "flow-user")
            for person in ("P-adm", "P-adm2", "P-plain"):
                await r.api.access.bind(
                    SubjectKind.PERSON, person, "/demo", FolderRole.OWNER, "dev", "rig"
                )
            # Somebody the person who asks has made data protection officer.
            await r.api.access.designate("dpo", "P-own-dpo", "/", actor="P-adm")
            assert (await d.ask()).status_code == 201
            assert await _notified(r) == {"P-adm2", "P-dpo"}
            text = json.dumps(
                [dict(x) for x in await r.env.rows("SELECT * FROM flow_api.notifications")],
                default=str,
            )
            assert REASON.split(maxsplit=1)[0] not in text
            assert 'P-adm"' not in text

    run(body())


@pytest.mark.parametrize("how", ["released", "declined", "lapsed"])
def test_tel_16_the_message_about_a_request_goes_once_it_is_decided(
    dsn: str,  # noqa: F811
    how: str,
) -> None:
    async def body() -> None:
        async with rigged(dsn, "on") as d:
            r, outbox = d.r, d.control.notifications
            await _person(r, "P-dpo", "flow-user")
            number = (await d.ask()).json()["id"]
            (shown,) = await outbox.mine("P-dpo")
            # A message links to itself; one press more leads to the release.
            assert (shown["kind"], shown["workflow"]) == ("trace_debug", "hello")
            assert shown["href"] == f"/notifications/{shown['id']}"
            assert await outbox.settle() == 0
            assert await outbox.unread("P-dpo") == 1
            if how == "released":
                officer: dict[str, Any] = {"sub": "dpo", "groups": ()}
                done = await d.approve(number, "flow-user", **officer)
                assert done.status_code == 200, done.text
            elif how == "declined":
                assert (await d.end(number, False)).status_code == 200
            else:
                d.later(days=8)
                assert await d.control.trace_debug.settle() == 1
            assert await outbox.settle() == 1
            assert await outbox.mine("P-dpo") == []
            assert await outbox.unread("P-dpo") == 0

    run(body())


def test_tel_16_who_stands_behind_a_deputy_is_not_told_of_their_request(
    dsn: str,  # noqa: F811
) -> None:
    """Neither who named the deputy, nor an officer that person designated."""

    async def body() -> None:
        async with rigged(dsn, "on") as d:
            r = d.r
            for person in ("P-adm2", "P-adm3"):
                await _person(r, person, "flow-admin")
                await r.api.access.bind(
                    SubjectKind.PERSON, person, "/demo", FolderRole.OWNER, "dev", "rig"
                )
            for person in ("P-dep", "P-own-dpo", "P-dpo"):
                await _person(r, person, "flow-user")
            await r.api.access.designate("dpo", "P-own-dpo", "/", actor="P-adm2")
            await r.env.sql("DELETE FROM flow_api.workflow_deputies WHERE workflow = 'hello'")
            await r.env.sql(
                "INSERT INTO flow_api.workflow_deputies (workflow, deputy, set_by)"
                " VALUES ('hello', 'P-dep', 'P-adm2')"
            )
            debug = d.control.trace_debug
            number = (await debug.request("hello", "x", "P-dep", deputy=True))["id"]
            await trace_notice.tell(debug, d.control.notifications, number)
            assert await _notified(r) == {"P-adm3", "P-dpo"}

    run(body())


def test_tel_16_nobody_is_told_when_the_person_who_asks_releases_it_alone(
    dsn: str,  # noqa: F811
) -> None:
    async def body() -> None:
        async with rigged(dsn, "off") as d:
            for person in ("P-adm", "P-adm2"):
                await _person(d.r, person, "flow-admin")
                await d.r.api.access.bind(
                    SubjectKind.PERSON, person, "/demo", FolderRole.OWNER, "dev", "rig"
                )
            assert (await d.ask()).status_code == 201
            assert await _notified(d.r) == set()

    run(body())


@pytest.mark.parametrize("way", ["page", "api", "nobody"])
def test_tel_16_a_subflow_started_again_by_hand_has_the_state_of_its_line(
    dsn: str,  # noqa: F811
    way: str,
) -> None:
    async def body() -> None:
        async with rigged(dsn) as d:
            r = d.r
            # One that waits, so that it can be cancelled and started again.
            child = HELLO.replace("name: hello", "name: child")
            await r.apply(parent((await r.apply(child))["deployment_digest"]))
            number = await _release(d, "child")
            if way == "nobody":
                above = await _start(r, None, workflow="parent")
                view = await r.env.layer.run(above)
                start = dataclasses.replace(
                    recovery.retry_start(view, "P-u-1"), data_of=None, told_at=NOBODY_ENTERED
                )
                await r.env.layer.cancel(above, actor="t", reason="t")
                await r.env.layer.start(start)
            else:
                azp = CONSOLE if way == "page" else None
                await _start(r, str(number), workflow="parent", azp=azp)
            _, result = await start_step(
                r, Subflows(r.env.pool, r.env.layer, r.api.deployments, r.api.interpreter)
            )
            below = result.output["run_id"]
            await r.env.layer.cancel(below, actor="t", reason="t")
            # Whoever starts it again sees the notice; that does not help.
            answer = await r.http.post(
                f"{PREFIX}/runs/{below}/retry",
                json={},
                headers=auth("flow-operator", key=str(uuid.uuid4()), azp=CONSOLE)
                | {HEADER: str(number)},
            )
            assert answer.status_code == 201, answer.text
            assert await _told(r, answer.json()["run_id"]) is (way != "api")

    run(body())


def test_tel_16_without_a_receiver_nothing_is_kept_and_every_input_works(
    dsn: str,  # noqa: F811
) -> None:
    async def body() -> None:
        async with api_rig(dsn) as r:
            run_id = await _waiting_offer(r)
            await approvals_of(r).sync(now=berlin(18, 15))
            task = await r.env.pool.fetchrow(
                "SELECT id, parameter_hash FROM flow_api.approval_tasks"
            )
            clerk: dict[str, Any] = {"sub": "c-1", "groups": CLERKS}
            decided = await r.http.post(
                f"{PREFIX}/approvals/{task['id']}/decision",
                json={"outcome": "approved", "parameter_hash": task["parameter_hash"]},
                headers=auth(
                    "flow-user", key=str(uuid.uuid4()), scope=DECIDE, azp=CONSOLE, **clerk
                ),
            )
            assert decided.status_code == 200, decided.text
            assert (await r.env.layer.run(run_id)).state == "succeeded"
            open_run = await r.start("offer", {"kunde": "Muster GmbH"})
            restored = await _post_restore(r)
            assert restored.traces.switched_off is False
            assert (await r.env.layer.run(open_run)).finished is False
            line = await lines(r.env.pool, [run_id, open_run])
            assert [x.told_at for x in line.values()] == [None, None]
            shown = (await _notice(r, run=open_run))["again_s"]
            assert shown is None

    run(body())


def test_tel_16_a_restore_works_with_ended_and_open_runs(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with rigged(dsn) as d:
            number = await _release(d)
            ended, goes_on = [await _start(d.r, str(number)) for _ in range(2)]
            await d.r.env.layer.cancel(ended, actor="t", reason="t")
            await _post_restore(d.r, collector=True)
            line = await lines(d.r.env.pool, [ended, goes_on])
            assert [x.told_at for x in line.values()] == [None, None]

    run(body())
