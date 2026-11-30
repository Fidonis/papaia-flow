"""Quiet hours, the daily digest and what a failed channel leaves behind
(FA-39; ADR 0119).

Needs ``FLOW_TEST_DSN`` (``make test-db``). The mail channel is checked
against a stand-in as in ``test_notifications``: the shipped provider
``mail`` over mTLS, a function of the test in place of the SMTP server, and
a clock of the test.
"""

from __future__ import annotations

import datetime as dt
import smtplib
from pathlib import Path
from typing import Any

from api_support import classed
from engine_support import dsn, run  # noqa: F401
from services_support import Rig, rig
from test_notifications import (
    BASE,
    DONE,
    Clock,
    Smtp,
    _in_force,
    _setup,
    _tell,
    evaluator,  # noqa: F401
    person,
)

from papaia_flow_interpreter.evaluator import Evaluator
from papaia_flow_services.notifications import Notifications, NotifyError
from papaia_flow_services.worker import RemoteWorker

# A Friday evening in Berlin; the default calendar works Monday to Friday
# from 08:00 to 17:00.
EVENING = dt.datetime(2026, 11, 20, 20, 0, tzinfo=dt.UTC)
MONDAY = dt.datetime(2026, 11, 23, 7, 0, tzinfo=dt.UTC)
DUE = (
    "SELECT d.person_id, d.state, d.not_before FROM flow_api.notification_deliveries d"
    " JOIN flow_api.notifications n ON n.id = d.notification_id"
    " WHERE d.channel = 'mail' ORDER BY n.id, d.person_id"
)


async def _send(worker: RemoteWorker, rounds: int = 2) -> None:
    for _ in range(rounds):
        await worker.round()
        await worker.idle()


async def _told(r: Rig, worker: RemoteWorker, text: str) -> int:
    run_id = await r.start(text)
    assert await r.until(worker, run_id, DONE) == "succeeded"
    notification: int = (await r.env.layer.run(run_id)).steps[0].output["notification"]
    return notification


def test_outside_working_time_a_message_waits_unless_it_is_urgent(
    dsn: str,  # noqa: F811
    tmp_path: Path,
    evaluator: Evaluator,  # noqa: F811
) -> None:
    async def body() -> None:
        async with rig(dsn, tmp_path, evaluator, connections=_in_force) as r:
            smtp, clock = Smtp(), Clock()
            clock.now = EVENING
            notifications = await _setup(r, smtp, clock)
            await person(r.env.pool, "P-anna", mail_to="anna@example.org")
            await person(r.env.pool, "P-ben", mail_to="ben@example.org")
            stored = await notifications.set_preferences("P-anna", {"quiet_hours": True})
            assert (stored["quiet_hours"], stored["digest"]) == (True, "off")
            worker = await r.worker(notifications=True)
            both = "{persons: [P-anna, P-ben]}"
            await _told(r, worker, _tell(to=both))
            await _told(r, worker, _tell("  urgency: action\n", to=both))
            await _told(r, worker, _tell("  urgency: urgent\n", to=both))
            rows = [(d["person_id"], d["not_before"]) for d in await r.env.pool.fetch(DUE)]
            assert rows == [
                ("P-anna", MONDAY),
                ("P-ben", EVENING),
                # A call for action waits too ...
                ("P-anna", MONDAY),
                ("P-ben", EVENING),
                # ... unless the step says it is urgent.
                ("P-anna", EVENING),
                ("P-ben", EVENING),
            ]
            await _send(worker)
            assert sorted(s[0][0] for s in smtp.sent) == [
                "anna@example.org",
                "ben@example.org",
                "ben@example.org",
                "ben@example.org",
            ]
            # The task list has every message at once, also at night.
            assert len(await notifications.mine("P-anna")) == 3
            clock.now = MONDAY
            await _send(worker)
            assert len(smtp.sent) == 6
            assert {d["state"] for d in await r.env.pool.fetch(DUE)} == {"sent"}

    run(body())


def test_the_calendar_of_the_folder_decides_what_working_time_is(
    dsn: str,  # noqa: F811
    tmp_path: Path,
    evaluator: Evaluator,  # noqa: F811
) -> None:
    async def body() -> None:
        async with rig(dsn, tmp_path, evaluator, connections=_in_force) as r:
            smtp, clock = Smtp(), Clock()
            clock.now = EVENING
            notifications = await _setup(r, smtp, clock)
            await person(r.env.pool, "P-anna", mail_to="anna@example.org")
            await notifications.set_preferences("P-anna", {"quiet_hours": True})
            # The folder of the workflow works on Saturday from 10:00.
            await r.env.pool.execute(
                "INSERT INTO flow_api.calendars (folder, spec, updated_by) VALUES ('ops', $1, 'x')",
                {"timezone": "Europe/Berlin", "week": {"sat": ["10:00-14:00"]}},
            )
            worker = await r.worker(notifications=True)
            await _told(r, worker, _tell())
            ((_, _, due),) = [tuple(d) for d in await r.env.pool.fetch(DUE)]
            assert due == dt.datetime(2026, 11, 21, 9, 0, tzinfo=dt.UTC)

    run(body())


def test_a_daily_digest_is_one_message_of_titles_and_links(
    dsn: str,  # noqa: F811
    tmp_path: Path,
    evaluator: Evaluator,  # noqa: F811
) -> None:
    async def body() -> None:
        async with rig(dsn, tmp_path, evaluator, connections=_in_force) as r:
            smtp, clock = Smtp(), Clock()
            notifications = await _setup(r, smtp, clock)
            await person(r.env.pool, "P-anna", mail_to="anna@example.org")
            stored = await notifications.set_preferences(
                "P-anna", {"digest": "daily", "locale": "en"}
            )
            assert stored["digest"] == "daily"
            worker = await r.worker(notifications=True)
            first = await _told(r, worker, _tell())
            second = await _told(r, worker, _tell().replace("Offer 4711", "Offer 4712"))
            # Above the ceiling of the channel the digest names the workflow only.
            secret = await _told(
                r, worker, classed(_tell().replace("Offer 4711", "Wage of Ms Huber"), "personal")
            )
            # A call for action is not kept for the digest.
            await _told(r, worker, _tell("  urgency: action\n").replace("4711", "4713"))
            await _send(worker)
            await _send(worker)
            assert [s[1] for s in smtp.sent] == ["Offer 4713"]
            # Kept until the next working start: Monday 08:00 in Berlin.
            held = [tuple(d)[1:] for d in await r.env.pool.fetch(DUE)]
            assert held[:3] == [("pending", MONDAY)] * 3
            clock.now = MONDAY
            await _send(worker)
            assert len(smtp.sent) == 2
            rcpts, subject, text = smtp.sent[1]
            assert rcpts == ["anna@example.org"]
            assert subject == "3 messages from workflows"
            assert text == (
                f"- Offer 4711\n  {BASE}/notifications/{first}\n\n"
                f"- Offer 4712\n  {BASE}/notifications/{second}\n\n"
                f"- Message from workflow “probe”\n  {BASE}/notifications/{secret}\n"
            )
            # Titles and links only: no text of a step, nothing above the ceiling.
            assert "Salary" not in text
            assert "Huber" not in text
            assert {d["state"] for d in await r.env.pool.fetch(DUE)} == {"sent"}
            await _send(worker)
            assert len(smtp.sent) == 2

    run(body())


def test_a_refused_digest_is_retried_as_one_and_a_failed_channel_is_never_silent(
    dsn: str,  # noqa: F811
    tmp_path: Path,
    evaluator: Evaluator,  # noqa: F811
) -> None:
    async def body() -> None:
        async with rig(dsn, tmp_path, evaluator, connections=_in_force) as r:
            smtp, clock = Smtp(failures=1), Clock()
            notifications = await _setup(r, smtp, clock)
            await person(r.env.pool, "P-anna", mail_to="anna@example.org")
            await notifications.set_preferences("P-anna", {"digest": "daily"})
            worker = await r.worker(notifications=True)
            await _told(r, worker, _tell())
            await _told(r, worker, _tell())
            clock.now = MONDAY
            await _send(worker)
            assert smtp.sent == []
            states = [(d["state"], d["not_before"]) for d in await r.env.pool.fetch(DUE)]
            # Both wait for the same later attempt.
            assert states == [("pending", MONDAY + dt.timedelta(seconds=30))] * 2
            smtp.error = smtplib.SMTPResponseException(550, b"no")
            clock.advance(60)
            await _send(worker)
            assert smtp.sent == []
            rows = await r.env.pool.fetch(
                "SELECT state, error FROM flow_api.notification_deliveries WHERE channel = 'mail'"
            )
            assert [tuple(x) for x in rows] == [("failed", "permanent")] * 2
            # The task list keeps both entries and says which channel failed.
            mine = await notifications.mine("P-anna")
            assert [(m["read"], m["failed_channels"]) for m in mine] == [(False, ["mail"])] * 2
            # The operator finds both among the failed deliveries.
            assert len(await notifications.listing("failed")) == 2
            chain = await r.env.pool.fetch("SELECT body FROM flow_gov.chain ORDER BY seq")
            assert sum('"notification.failed"' in c["body"] for c in chain) == 2

    run(body())


def test_preferences_refuse_what_is_not_a_flag_or_a_known_digest(
    dsn: str,  # noqa: F811
    tmp_path: Path,
    evaluator: Evaluator,  # noqa: F811
) -> None:
    async def body() -> None:
        async with rig(dsn, tmp_path, evaluator, connections=_in_force) as r:
            notifications = await _setup(r, Smtp(), Clock())
            first = await notifications.preferences("P-anna")
            assert (first["quiet_hours"], first["digest"]) == (False, "off")
            bad: list[dict[str, Any]] = [{"digest": "hourly"}, {"quiet_hours": "yes"}]
            for prefs in bad:
                try:
                    await notifications.set_preferences("P-anna", prefs)
                except NotifyError as exc:
                    assert exc.code == "FLOW-API-INVALID-REQUEST"
                else:
                    raise AssertionError(prefs)
            # The request replaces the preferences: what it leaves out is off again.
            await notifications.set_preferences("P-anna", {"quiet_hours": True, "digest": "daily"})
            again = await Notifications(r.env.pool).set_preferences("P-anna", {})
            assert (again["quiet_hours"], again["digest"]) == (False, "off")

    run(body())
