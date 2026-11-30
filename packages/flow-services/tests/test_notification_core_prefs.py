"""Deliveries after the preference from the core (FL-25, FLO-38, PLT-84; ADR 0153).

Needs ``FLOW_TEST_DSN`` (``make test-db``). ``prefs`` is a stand-in: an
``httpx.MockTransport`` that answers per person like the core service. Mail
goes through the shipped provider ``mail`` to a function of the test in
place of the SMTP server; the assistant channel is a channel row only, its
receiver is not started, and steps run on a worker that delivers nothing.
The clock is the test's.
"""

from __future__ import annotations

import datetime as dt
import json
from email.message import EmailMessage
from pathlib import Path
from typing import Any

import httpx
from engine_support import dsn, run  # noqa: F401
from services_support import Rig, rig
from test_notifications import DONE, Clock, _in_force, _setup, _tell, evaluator, person  # noqa: F401

from papaia_flow_interpreter.evaluator import Evaluator
from papaia_flow_services.core_prefs import PrefsReader
from papaia_flow_services.notifications import MAIL_TEMPLATE, NO_REACTION, REACTED, Notifications
from papaia_flow_services.worker import RemoteWorker

# Tuesday, 24 November 2026, 21:00 in Berlin.
TUESDAY_21 = dt.datetime(2026, 11, 24, 20, 0, tzinfo=dt.UTC)
WEDNESDAY_07 = dt.datetime(2026, 11, 25, 6, 0, tzinfo=dt.UTC)
NOON = dt.datetime(2026, 11, 24, 11, 0, tzinfo=dt.UTC)
ROWS = (
    "SELECT d.id, d.person_id, d.channel, d.state, d.not_before, d.error, d.fallback_of,"
    " d.fallback_reason FROM flow_api.notification_deliveries d ORDER BY d.id"
)
QUIET = {"enabled": True, "start": "20:00", "end": "07:00", "days": ["mo", "di", "mi", "do", "fr"]}


def _pref(preferred: str, fallback: str = "none", quiet: bool = False) -> dict[str, Any]:
    off = {"enabled": False, "start": "20:00", "end": "07:00", "days": []}
    return {
        "preferred_channel": preferred,
        "fallback_channel": fallback,
        "fallback_after": 10,
        "quiet_hours": QUIET if quiet else off,
        "time_zone": "Europe/Berlin",
    }


def _reader(prefs: dict[str, dict[str, Any]]) -> PrefsReader:
    def answer(request: httpx.Request) -> httpx.Response:
        sub = request.url.path.rsplit("/", 1)[-1]
        if sub not in prefs:
            return httpx.Response(403, json={"code": "forbidden_or_not_found"})
        return httpx.Response(200, json=prefs[sub])

    async def token() -> str:
        return "service-token"

    http = httpx.AsyncClient(transport=httpx.MockTransport(answer))
    return PrefsReader("http://prefs:8080", token, http)


class Inbox:
    """Stand-in of the SMTP server: keeps subject and the plain part."""

    def __init__(self) -> None:
        self.sent: list[tuple[list[str], str, str]] = []

    def __call__(self, *, msg: EmailMessage, rcpts: list[str], **_: Any) -> list[str]:
        plain = msg.get_body(("plain",))
        assert plain is not None
        self.sent.append((list(rcpts), str(msg["Subject"]), str(plain.get_content())))
        return list(rcpts)


async def _stack(r: Rig, inbox: Inbox, clock: Clock, prefs: dict[str, Any]) -> Notifications:
    notifications = await _setup(
        r,
        inbox,  # type: ignore[arg-type]
        clock,
        prefs=_reader(prefs),
        conversation_channel="assistant",
        installation="Musterfirma",
        notifications_url="https://me.example.org/notifications",
    )
    await notifications.configure_channel("assistant", kind="webhook", connection="notify-hook")
    return notifications


async def _rounds(worker: RemoteWorker, rounds: int = 2) -> None:
    for _ in range(rounds):
        await worker.round()
        await worker.idle()


async def _rows(r: Rig) -> list[dict[str, Any]]:
    return [dict(row) for row in await r.env.pool.fetch(ROWS)]


def test_quiet_hours_hold_the_mail_and_the_task_is_listed_at_once(
    dsn: str,  # noqa: F811
    tmp_path: Path,
    evaluator: Evaluator,  # noqa: F811
) -> None:
    """FLO-38-A1, FLO-38-A4, PLT-84-A5, PLT-78 (Ä-32)."""

    async def body() -> None:
        async with rig(dsn, tmp_path, evaluator, connections=_in_force) as r:
            inbox, clock = Inbox(), Clock()
            clock.now = TUESDAY_21
            notifications = await _stack(r, inbox, clock, {"P-anna": _pref("mail", quiet=True)})
            await person(r.env.pool, "P-anna", mail_to="anna@example.org")
            steps = await r.worker(name="w0")
            worker = await r.worker(notifications=True)
            run_id = await r.start(_tell("  urgency: action\n"))
            assert await r.until(steps, run_id, DONE) == "succeeded"
            rows = await _rows(r)
            assert [(d["channel"], d["state"]) for d in rows] == [
                ("tasklist", "sent"),
                ("mail", "pending"),
            ]
            assert rows[1]["not_before"] == WEDNESDAY_07
            # Nothing of Flow's own choice: no other channel is used.
            assert len(await notifications.mine("P-anna")) == 1
            await _rounds(worker)
            assert inbox.sent == []
            clock.now = WEDNESDAY_07 + dt.timedelta(minutes=5)
            await _rounds(worker)
            ((to, subject, text),) = inbox.sent
            assert to == ["anna@example.org"]
            assert subject.startswith("Aufgabe: Nachricht im Ablauf ")
            assert text.splitlines()[0] == "Aus Flow"
            assert "/notifications/" in text and "https://me.example.org/notifications" in text
            # No value of the run in the channel (FLO-38-A6).
            assert "4711" not in subject + text and "Huber" not in text

    run(body())


def test_the_fallback_follows_after_the_delay_unless_the_task_was_opened(
    dsn: str,  # noqa: F811
    tmp_path: Path,
    evaluator: Evaluator,  # noqa: F811
) -> None:
    """PLT-84 (Ä-13): mail first, the assistant 10 minutes later."""

    async def body() -> None:
        async with rig(dsn, tmp_path, evaluator, connections=_in_force) as r:
            inbox, clock = Inbox(), Clock()
            clock.now = NOON
            both = _pref("mail", "chat_window")
            notifications = await _stack(r, inbox, clock, {"P-anna": both, "P-ben": both})
            await person(r.env.pool, "P-anna", mail_to="anna@example.org")
            await person(r.env.pool, "P-ben", mail_to="ben@example.org")
            steps = await r.worker(name="w0")
            worker = await r.worker(notifications=True)
            run_id = await r.start(_tell("  urgency: action\n", to="{persons: [P-anna, P-ben]}"))
            assert await r.until(steps, run_id, DONE) == "succeeded"
            await _rounds(worker)
            assert sorted(s[0][0] for s in inbox.sent) == ["anna@example.org", "ben@example.org"]
            rows = {(d["person_id"], d["channel"]): d for d in await _rows(r)}
            for who in ("P-anna", "P-ben"):
                later = rows[(who, "assistant")]
                assert later["state"] == "pending"
                assert later["not_before"] == NOON + dt.timedelta(minutes=10)
                assert later["fallback_of"] == rows[(who, "mail")]["id"]
                assert later["fallback_reason"] == NO_REACTION
            (anna,) = await notifications.mine("P-anna")
            assert await notifications.mark_read("P-anna", anna["id"])
            clock.now = NOON + dt.timedelta(minutes=11)
            jobs = await notifications.claim("w-test")
            assert [(j["channel"], j["input"]["data"]["person"]) for j in jobs] == [
                ("assistant", "P-ben")
            ]
            rows = {(d["person_id"], d["channel"]): d for d in await _rows(r)}
            assert (
                rows[("P-anna", "assistant")]["state"],
                rows[("P-anna", "assistant")]["error"],
            ) == (
                "suppressed",
                REACTED,
            )

    run(body())


def test_a_preferred_channel_that_fails_hands_over_at_once(
    dsn: str,  # noqa: F811
    tmp_path: Path,
    evaluator: Evaluator,  # noqa: F811
) -> None:
    """FLO-38-A3: the assistant is down; mail at once, the way is logged."""

    async def body() -> None:
        async with rig(dsn, tmp_path, evaluator, connections=_in_force) as r:
            inbox, clock = Inbox(), Clock()
            clock.now = NOON
            prefs = {"P-ben": _pref("chat_window", "mail")}
            notifications = await _stack(r, inbox, clock, prefs)
            await person(r.env.pool, "P-ben", mail_to="ben@example.org")
            steps = await r.worker(name="w0")
            worker = await r.worker(notifications=True)
            run_id = await r.start(_tell("  urgency: action\n", to="{persons: [P-ben]}"))
            assert await r.until(steps, run_id, DONE) == "succeeded"
            (job,) = [j for j in await notifications.claim("w-test") if j["channel"] == "assistant"]
            assert await notifications.report(job["id"], job["token"], "not_sent", "unreachable")
            rows = {d["channel"]: d for d in await _rows(r)}
            assert (rows["assistant"]["state"], rows["assistant"]["error"]) == (
                "failed",
                "unreachable",
            )
            assert rows["mail"]["fallback_reason"] == "unreachable"
            assert rows["mail"]["not_before"] == NOON
            await _rounds(worker)
            assert [s[0] for s in inbox.sent] == [["ben@example.org"]]
            # The task list has it in any case; the delivery log names the way.
            assert len(await notifications.mine("P-ben")) == 1
            logged = {d["channel"]: d for d in await notifications.listing("sent")}
            assert logged["mail"]["fallback_reason"] == "unreachable"

    run(body())


def test_without_an_answer_of_prefs_the_defaults_apply(
    dsn: str,  # noqa: F811
    tmp_path: Path,
    evaluator: Evaluator,  # noqa: F811
) -> None:
    """``prefs`` refuses: the assistant first, mail after 10 minutes."""

    async def body() -> None:
        async with rig(dsn, tmp_path, evaluator, connections=_in_force) as r:
            inbox, clock = Inbox(), Clock()
            clock.now = NOON
            await _stack(r, inbox, clock, {})
            await person(r.env.pool, "P-cem", mail_to="cem@example.org")
            await r.env.pool.execute(
                "INSERT INTO flow_api.notification_preferences (person_id, channels)"
                " VALUES ('P-cem', ARRAY['mail'])"
            )
            steps = await r.worker(name="w0")
            run_id = await r.start(_tell("  urgency: action\n", to="{persons: [P-cem]}"))
            assert await r.until(steps, run_id, DONE) == "succeeded"
            rows = {d["channel"]: d for d in await _rows(r)}
            # Flow's own choice (mail only) is not read in the stack (FLO-38-A5).
            assert rows["mail"]["fallback_of"] == rows["assistant"]["id"]
            assert rows["mail"]["not_before"] == NOON + dt.timedelta(minutes=10)

    run(body())


async def _failed_chained(r: Rig) -> list[tuple[str, str]]:
    """Channel and reason of every ``notification.failed`` in the chain."""
    rows = await r.env.pool.fetch("SELECT body FROM flow_gov.chain ORDER BY seq")
    bodies = [json.loads(row["body"]) for row in rows]
    return [
        (b["detail"]["channel"], b["detail"]["error"])
        for b in bodies
        if b["action"] == "notification.failed"
    ]


def test_every_failure_of_a_preferred_delivery_leaves_one_entry(
    dsn: str,  # noqa: F811
    tmp_path: Path,
    evaluator: Evaluator,  # noqa: F811
) -> None:
    """Security condition (one audit row per send or failure): a mail the
    kit refuses to build, an address gone before the claim and a person
    without an address each leave ``notification.failed``; the fallback
    channel takes over."""

    async def body() -> None:
        async with rig(dsn, tmp_path, evaluator, connections=_in_force) as r:
            inbox, clock = Inbox(), Clock()
            clock.now = NOON
            both = _pref("mail", "chat_window")
            notifications = await _stack(
                r, inbox, clock, {"P-anna": both, "P-ben": both, "P-cem": both}
            )
            await person(r.env.pool, "P-anna", mail_to="anna@example.org")
            await person(r.env.pool, "P-ben", mail_to="ben@example.org")
            await person(r.env.pool, "P-cem")
            steps = await r.worker(name="w0")
            to = "{persons: [P-anna, P-ben, P-cem]}"
            run_id = await r.start(_tell("  urgency: action\n", to=to))
            assert await r.until(steps, run_id, DONE) == "succeeded"
            # Cem has no address: failed when recorded, the assistant at once.
            assert await _failed_chained(r) == [("mail", "no_address")]
            # Ben's address is gone before the claim.
            await r.env.pool.execute(
                "DELETE FROM flow_api.notification_addresses WHERE person_id = 'P-ben'"
            )
            # The kit refuses the name of the installation now (a line break).
            notifications.installation = "Muster\nfirma"
            jobs = await notifications.claim("w-test")
            assert [(j["channel"], j["input"]["data"]["person"]) for j in jobs] == [
                ("assistant", "P-cem")
            ]
            # The fallback of Anna and Ben is due now, not 10 minutes later.
            jobs = await notifications.claim("w-test")
            assert sorted((j["channel"], j["input"]["data"]["person"]) for j in jobs) == [
                ("assistant", "P-anna"),
                ("assistant", "P-ben"),
            ]
            assert sorted(await _failed_chained(r)) == [
                ("mail", MAIL_TEMPLATE),
                ("mail", "no_address"),
                ("mail", "no_address"),
            ]
            rows = {(d["person_id"], d["channel"]): d for d in await _rows(r)}
            assert (rows[("P-anna", "mail")]["state"], rows[("P-anna", "mail")]["error"]) == (
                "failed",
                MAIL_TEMPLATE,
            )
            assert rows[("P-anna", "assistant")]["fallback_reason"] == MAIL_TEMPLATE
            assert rows[("P-anna", "assistant")]["not_before"] == NOON
            assert inbox.sent == []

    run(body())
