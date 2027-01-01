"""A stored message is not a delivered one (ADR 0113, amendment 2): without a
channel for a person the step says so, fails where it asks to, and the run and
the check of the draft name it."""

from __future__ import annotations

import dataclasses
import uuid
from pathlib import Path
from typing import Any

import pytest
from api_support import ApiRig, api_rig, auth
from engine_support import dsn, run  # noqa: F401 - fixture
from services_support import rig
from test_notifications import (  # noqa: F401 - fixture
    DONE,
    Clock,
    Smtp,
    _in_force,
    _setup,
    _tell,
    evaluator,
    person,
)

from papaia_flow_interpreter.evaluator import Evaluator
from papaia_flow_services.api import PREFIX
from papaia_flow_services.assignee_check import without_channel
from papaia_flow_services.notifications import Notifications

FAIL = "  on_undeliverable: fail\n"
LISTED = "  channel: tasklist\n"


@pytest.mark.parametrize(
    ("extra", "channel", "mute", "state", "reasons"),
    [
        # Nothing brings the message to the person: said, and a failure on request.
        ("", False, False, "succeeded", ["no_channel"]),
        (FAIL, False, False, "failed", ["no_channel"]),
        # A channel and an address: the message goes out.
        (FAIL, True, False, "succeeded", None),
        # The person chose not to be told of information: no gap of the installation.
        (FAIL, True, True, "succeeded", None),
        (FAIL, False, True, "failed", ["no_channel"]),
        # The author asks for the entry in Flow and nothing else.
        (LISTED + FAIL, False, False, "succeeded", None),
    ],
)
def test_a_message_without_a_channel_is_not_taken_for_delivered(  # noqa: PLR0913, PLR0917
    dsn: str,  # noqa: F811
    tmp_path: Path,
    evaluator: Evaluator,  # noqa: F811
    extra: str,
    channel: bool,
    mute: bool,
    state: str,
    reasons: list[str] | None,
) -> None:
    async def body() -> None:
        async with rig(dsn, tmp_path, evaluator, connections=_in_force) as r:
            notifications = await _setup(r, Smtp(), Clock())
            await r.env.pool.execute(
                "UPDATE flow_api.notification_channels SET enabled = $1", channel
            )
            await person(r.env.pool, "P-anna", mail_to="anna@example.org")
            if mute:
                await notifications.set_preferences("P-anna", {"mute_info": True})
            run_id = await r.start(_tell(extra))
            worker = await r.worker(notifications=True)
            assert await r.until(worker, run_id, DONE) == state
            expected = [] if reasons is None else [{"step": "tell", "reasons": reasons}]
            assert await notifications.unreached(run_id) == expected
            # Stored for the person either way, and never called sent.
            (mine,) = await notifications.mine("P-anna")
            assert mine["text"].startswith("Salary")
            (listed,) = await notifications.listing("listed")
            assert (listed["channel"], listed["state"]) == ("tasklist", "listed")
            assert all(d["channel"] != "tasklist" for d in await notifications.listing("sent"))

    run(body())


def test_a_person_without_an_address_is_named_as_such(
    dsn: str,  # noqa: F811
    tmp_path: Path,
    evaluator: Evaluator,  # noqa: F811
) -> None:
    async def body() -> None:
        async with rig(dsn, tmp_path, evaluator, connections=_in_force) as r:
            notifications = await _setup(r, Smtp(), Clock())
            await person(r.env.pool, "P-anna")
            run_id = await r.start(_tell(to="{persons: [P-anna, P-nobody]}"))
            worker = await r.worker(notifications=True)
            assert await r.until(worker, run_id, DONE) == "succeeded"
            (found,) = await notifications.unreached(run_id)
            assert set(found) == {"step", "reasons"}
            assert sorted(found["reasons"]) == ["no_address", "unresolved"]
            assert "P-" not in str(found)

    run(body())


@pytest.mark.parametrize("sees", [True, False])
def test_the_starter_reads_a_message_that_reached_nobody_only_with_a_view_of_the_run(
    dsn: str,  # noqa: F811
    tmp_path: Path,
    evaluator: Evaluator,  # noqa: F811
    sees: bool,
) -> None:
    async def body() -> None:
        async with rig(dsn, tmp_path, evaluator, connections=_in_force) as r:
            notifications = await _setup(r, Smtp(), Clock())
            await person(r.env.pool, "P-starter")
            loaded = r.interp.load(_tell(to="{roles: [meter-team]}"))
            start = r.interp.run_start(loaded, {"id": "e-1", "data": {}}, trigger="manual")
            run_id = await r.env.layer.start(dataclasses.replace(start, started_by="P-starter"))
            worker = await r.worker(notifications=True)
            assert await r.until(worker, run_id, DONE) == "succeeded"
            (found,) = await notifications.unreached(run_id)
            assert found["reasons"] == ["no_recipient"]

            async def sees_run(asked: int) -> bool:
                assert asked == run_id
                return sees

            (mine,) = await notifications.mine("P-starter", sees_run=sees_run)
            assert (mine["nobody_reached"], mine["withheld"]) == (True, not sees)
            assert ("Huber" in mine["text"]) is sees
            assert ("4711" in mine["title"]) is sees

    run(body())


STEP = {"id": "tell", "type": "notify@1", "title": "Tell", "to": {"roles": ["x"]}, "text": "t"}


def test_the_draft_check_names_every_message_step_without_a_channel() -> None:
    steps = [STEP, {"id": "a", "type": "if@1", "steps": [{**STEP, "id": "in", "title": ""}]}]
    steps.append({**STEP, "id": "kept", "channel": "tasklist"})
    found = without_channel({"spec": {"steps": steps}})
    assert [(f["step"], f["path"], f["severity"]) for f in found] == [
        ("tell", "/spec/steps/0/to", "warning"),
        ("in", "/spec/steps/1/steps/0/to", "warning"),
    ]
    assert without_channel({"spec": {"steps": "x"}}) == without_channel(None) == []


async def _checked(r: ApiRig, text: str) -> list[str]:
    answer = await r.http.post(
        PREFIX + "/workflows/assignees",
        json={"definition": text},
        headers=auth("flow-admin", sub="adm", key=str(uuid.uuid4())),
    )
    assert answer.status_code == 200, answer.text  # noqa: PLR2004
    return [i["code"] for i in answer.json()["issues"]]


def test_the_finding_goes_once_a_channel_is_on_and_blocks_nothing(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with api_rig(dsn) as r:
            assert await _checked(r, _tell()) == ["FLOW-NOTIFY-NO-CHANNEL"]
            planned = await r.http.post(
                PREFIX + "/workflows/plan",
                json={"definition": _tell()},
                headers=auth("flow-admin", sub="adm", key=str(uuid.uuid4())),
            )
            (issue,) = [
                i for i in planned.json()["issues"] if i["code"] == "FLOW-NOTIFY-NO-CHANNEL"
            ]
            assert issue["severity"] == "warning"
            assert all(i["severity"] != "error" for i in planned.json()["issues"])
            outbox = Notifications(r.env.pool)
            await outbox.configure_channel("mail", kind="mail", connection="notify-mail")
            assert await _checked(r, _tell()) == []

    run(body())


def test_one_notice_is_read_by_its_person_only(
    dsn: str,  # noqa: F811
) -> None:
    async def body() -> None:
        async with api_rig(dsn) as r:
            await person(r.env.pool, "P-anna", groups=("/flow/all",))
            await person(r.env.pool, "P-ben", groups=("/flow/all",))
            number: int = await r.env.pool.fetchval(
                "INSERT INTO flow_api.notifications (dedup_key, kind, run_id, step, workflow,"
                " folder, started_by, data_class, urgency, body, recipients, created_at)"
                " VALUES ('k', 'step', 1, 's', 'meter', '', '', 'employee', 'info', 'Meter 12',"
                " 1, now()) RETURNING id"
            )
            await r.env.pool.execute(
                "INSERT INTO flow_api.notification_deliveries (notification_id, person_id,"
                " channel, mode, state, not_before, created_at, updated_at) SELECT $1, v.*,"
                " now(), now(), now() FROM (VALUES ('P-anna', 'tasklist', 'full', 'sent'),"
                " ('P-ben', 'mail', 'pointer', 'sent')) v",
                number,
            )

            async def get(sub: str, which: object) -> Any:
                return await r.http.get(
                    f"{PREFIX}/me/notifications/{which}", headers=auth("flow-user", sub=sub)
                )

            own = await get("anna", number)
            # The page shows the text a mail holds back (class employee).
            assert (own.status_code, own.json()["text"]) == (200, "Meter 12")
            assert (own.json()["nobody_reached"], own.json()["withheld"]) == (False, False)
            listed = await r.http.get(
                f"{PREFIX}/me/notifications", headers=auth("flow-user", sub="anna")
            )
            for answer in (own, listed):
                assert answer.headers["cache-control"] == "no-store"
            others = (("ben", number), ("anna", number + 1), ("anna", "x"), ("anna", "9" * 30))
            for sub, which in others:
                assert (await get(sub, which)).status_code == 404, which  # noqa: PLR2004

    run(body())
