"""What waits for a channel when a run is restricted (Art. 18) leaves without
the title and the text of the step: mail, digest and event (ADR 0113)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from engine_support import dsn, run  # noqa: F401 - fixture
from services_support import Rig, rig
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
from papaia_flow_services.notifications import Notifications

TITLE, TEXT = "Offer 4711", "Huber"


async def _told(r: Rig, text: str) -> int:
    run_id = await r.start(text)
    worker = await r.worker(name=f"w-{run_id}")
    assert await r.until(worker, run_id, DONE) == "succeeded"
    return run_id


async def _restrict(r: Rig, run_id: int, on: bool) -> None:
    await r.env.layer.restrict_run(run_id, on, actor="dpo", reason="request")


async def _ready(r: Rig, clock: Clock, kind: str) -> Notifications:
    notifications = await _setup(r, Smtp(), clock)
    if kind == "webhook":
        await r.env.pool.execute("UPDATE flow_api.notification_channels SET enabled = false")
        await notifications.configure_channel("hook", kind="webhook", connection="hook")
    await person(r.env.pool, "P-anna", mail_to="anna@example.org")
    return notifications


@pytest.mark.parametrize("kind", ["mail", "webhook"])
def test_a_waiting_message_leaves_as_a_pointer_once_its_run_is_restricted(
    dsn: str,  # noqa: F811
    tmp_path: Path,
    evaluator: Evaluator,  # noqa: F811
    kind: str,
) -> None:
    async def body() -> None:
        async with rig(dsn, tmp_path, evaluator, connections=_in_force) as r:
            clock = Clock()
            notifications = await _ready(r, clock, kind)
            held, free = await _told(r, _tell()), await _told(r, _tell())
            modes = await r.env.pool.fetch(
                "SELECT mode FROM flow_api.notification_deliveries WHERE state = 'pending'"
            )
            assert [m["mode"] for m in modes] == ["full", "full"]
            await _restrict(r, held, True)
            jobs = {j["run_id"]: json.dumps(j) for j in await notifications.claim("w")}
            assert set(jobs) == {held, free}
            assert TITLE not in jobs[held] and TEXT not in jobs[held]
            assert "/notifications/" in jobs[held]
            assert TITLE in jobs[free]
            assert (TEXT in jobs[free]) is (kind == "mail")

    run(body())


@pytest.mark.parametrize("which", [0, 1])
def test_a_digest_names_a_restricted_run_without_its_title(
    dsn: str,  # noqa: F811
    tmp_path: Path,
    evaluator: Evaluator,  # noqa: F811
    which: int,
) -> None:
    """The first message leads the digest, the second joins it."""

    async def body() -> None:
        async with rig(dsn, tmp_path, evaluator, connections=_in_force) as r:
            clock = Clock()
            notifications = await _ready(r, clock, "mail")
            await notifications.set_preferences("P-anna", {"digest": "daily"})
            runs = [
                await _told(r, _tell()),
                await _told(r, _tell().replace("Offer 4711", "Offer 4712")),
            ]
            await _restrict(r, runs[which], True)
            clock.advance(7 * 24 * 3600)
            (job,) = await notifications.claim("w")
            sent = job["input"]["text"]
            titles = ("Offer 4711", "Offer 4712")
            assert titles[which] not in sent and TEXT not in sent
            assert titles[1 - which] in sent
            assert sent.count("/notifications/") == 2  # noqa: PLR2004

    run(body())


def test_a_restriction_that_ended_gives_the_text_back(
    dsn: str,  # noqa: F811
    tmp_path: Path,
    evaluator: Evaluator,  # noqa: F811
) -> None:
    async def body() -> None:
        async with rig(dsn, tmp_path, evaluator, connections=_in_force) as r:
            notifications = await _ready(r, Clock(), "mail")
            run_id = await _told(r, _tell())
            await _restrict(r, run_id, True)
            await _restrict(r, run_id, False)
            (job,) = await notifications.claim("w")
            assert job["input"]["subject"] == TITLE
            assert TEXT in job["input"]["text"]

    run(body())
