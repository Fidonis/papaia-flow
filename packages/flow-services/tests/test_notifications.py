"""Notifications to persons: outbox, channels, recipients, pointer mode and
the cap per run (FA-39; ADR 0113).

Needs ``FLOW_TEST_DSN`` (``make test-db``). The mail channel is checked
against a stand-in: the shipped provider ``mail`` runs over mTLS, the SMTP
server behind it is a function of the test. Time is a clock of the test.
"""

from __future__ import annotations

import dataclasses
import datetime as dt
import json
import smtplib
from collections.abc import Iterator
from email.message import EmailMessage
from pathlib import Path
from typing import Any

import pytest
from api_support import classed, reset_access, reset_api
from engine_support import dsn, require_dsn, run  # noqa: F401
from interpreter_support import definition
from services_support import Rig, rig

from papaia_flow_contract.metrics import Registry
from papaia_flow_interpreter.evaluator import Evaluator
from papaia_flow_interpreter.executors import Call
from papaia_flow_providers import mail
from papaia_flow_release.environment import ConnectionBinding
from papaia_flow_services import erasure, governance, wiring
from papaia_flow_services.notifications import Notifications
from papaia_flow_services.ops_metrics import ControlMetrics
from papaia_flow_services.worker import ControlError, RemoteWorker

NOW = dt.datetime(2026, 11, 20, 9, 0, tzinfo=dt.UTC)
BASE = "https://flow.example"
DELIVERIES = (
    "SELECT d.person_id, d.channel, d.state, d.mode, d.attempts, d.error"
    " FROM flow_api.notification_deliveries d ORDER BY d.channel, d.person_id"
)
DONE = {"succeeded", "failed"}


class Clock:
    def __init__(self) -> None:
        self.now = NOW

    def __call__(self) -> dt.datetime:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += dt.timedelta(seconds=seconds)


class Smtp:
    """Stand-in of the SMTP server behind the provider ``mail``: refuses the
    connection ``failures`` times, then accepts or raises ``error``."""

    def __init__(self, failures: int = 0, error: Exception | None = None) -> None:
        self.failures = failures
        self.error = error
        self.calls = 0
        self.sent: list[tuple[list[str], str, str]] = []

    def __call__(self, *, msg: EmailMessage, rcpts: list[str], **_: Any) -> list[str]:
        self.calls += 1
        if self.calls <= self.failures:
            raise ConnectionRefusedError("down")
        if self.error is not None:
            raise self.error
        self.sent.append((list(rcpts), str(msg["Subject"]), str(msg.get_content())))
        return list(rcpts)


@pytest.fixture(scope="module")
def evaluator() -> Iterator[Evaluator]:
    require_dsn()
    ev = Evaluator()
    try:
        yield ev
    finally:
        ev.close()


async def person(
    pool: Any,
    person_id: str,
    *,
    mail_to: str = "",
    groups: tuple[str, ...] = (),
    roles: tuple[str, ...] | None = None,
) -> None:
    """A person of the directory, with the address, the groups and the
    roles the directory reported (``None``: roles not recorded)."""
    await pool.execute(
        "INSERT INTO flow_directory.persons (person_id, external_id, user_name, active, source,"
        " roles) VALUES ($1, $1, $1, true, 'idp', $2)",
        person_id,
        None if roles is None else list(roles),
    )
    for group in groups:
        await pool.execute(
            "INSERT INTO flow_directory.memberships (person_id, group_name) VALUES ($1, $2)",
            person_id,
            group,
        )
    if mail_to:
        await Notifications(pool).set_address(person_id, mail_to)


async def _in_force() -> dict[str, ConnectionBinding]:
    return {"notify-mail": ConnectionBinding("notify-mail", "mail@1", provider="mail")}


async def _settings(_name: str) -> dict[str, Any]:
    return {"host": "smtp.example", "from": "flow@example.org"}


async def _setup(r: Rig, smtp: Smtp, clock: Clock, **kw: Any) -> Notifications:
    """flow-control with the outbox and a mail channel over the provider."""
    await reset_api(r.env.dsn)
    await reset_access(r.env.dsn)
    notifications = Notifications(r.env.pool, base_url=BASE, clock=clock, **kw)
    r.protocol.notifications = notifications
    # The pool of the worker the tests deliver with.
    r.protocol.notification_pools = frozenset({"default"})
    r.protocol.connection_config = _settings
    url = await r.provider("mail", mail.create_app(send=smtp))
    await r.registry.register(mail.MANIFEST, endpoint=url, trust="platform")
    await notifications.configure_channel("mail", kind="mail", connection="notify-mail")
    return notifications


async def _deliver(worker: RemoteWorker, clock: Clock, rounds: int = 3) -> None:
    for _ in range(rounds):
        await worker.round()
        await worker.idle()
        clock.advance(3600)


def _tell(extra: str = "", to: str = "{persons: [P-anna]}") -> str:
    return definition(
        f"""
- id: tell
  type: notify@1
  to: {to}
  subject: Offer 4711
  text: Salary sheet of Ms Huber waits.
{extra}"""
    )


def test_a_transient_channel_failure_is_retried_and_one_message_arrives(
    dsn: str,  # noqa: F811
    tmp_path: Path,
    evaluator: Evaluator,
) -> None:
    async def body() -> None:
        async with rig(dsn, tmp_path, evaluator, connections=_in_force) as r:
            smtp, clock = Smtp(failures=2), Clock()
            notifications = await _setup(r, smtp, clock)
            await person(r.env.pool, "P-anna", mail_to="anna@example.org")
            run_id = await r.start(_tell())
            worker = await r.worker(notifications=True)
            assert await r.until(worker, run_id, DONE) == "succeeded"
            view = await r.env.layer.run(run_id)
            out = view.steps[0].output
            assert out == {
                "notification": out["notification"],
                "recipients": 1,
                "accepted": True,
                "delivered": False,
            }
            # The step is over; the outbox delivers on its own.
            await _deliver(worker, clock)
            assert smtp.calls == 3
            link = f"{BASE}/notifications/{out['notification']}"
            assert smtp.sent == [
                (
                    ["anna@example.org"],
                    "Offer 4711",
                    f"Salary sheet of Ms Huber waits.\n\n{link}\n",
                )
            ]
            rows = [tuple(d) for d in await r.env.pool.fetch(DELIVERIES)]
            assert rows == [
                ("P-anna", "mail", "sent", "full", 3, None),
                ("P-anna", "tasklist", "sent", "full", 0, None),
            ]
            await _deliver(worker, clock)
            assert smtp.calls == 3
            # The step ran once, and a repeated attempt of it adds nothing.
            assert await r.env.marks(run_id) == 1
            workflow = await r.interp.workflow(view.deployment_digest)
            plan = workflow.data["spec"]["steps"][0]
            again = Call(
                run_id=run_id,
                step_id="tell",
                type="notify@1",
                config={k: plan[k] for k in ("to", "subject", "text")},
                idempotency_key=f"{run_id}:tell:0",
                attempt=2,
                data_class="internal",
                run_as={},
            )
            result = await notifications.execute(again, workflow, position=0, started_by="")
            assert result.output == out
            assert len(await r.env.pool.fetch(DELIVERIES)) == 2
            # OP-27: counts per channel and state, no series names a person.
            registry = Registry()
            ControlMetrics(r.env.pool, registry)
            exposed = await registry.render()
            assert 'flow_notification_deliveries{kind="mail",state="sent"} 1' in exposed
            assert "P-anna" not in exposed
            # Sent and failed deliveries are in the chain, without any text.
            chain = await r.env.pool.fetch("SELECT body FROM flow_gov.chain ORDER BY seq")
            sent = [c["body"] for c in chain if '"notification.sent"' in c["body"]]
            assert len(sent) == 1
            assert "Salary" not in sent[0]
            assert "anna@example.org" not in sent[0]

    run(body())


def test_a_delivery_to_a_provider_that_asks_for_the_run_is_not_sent(
    dsn: str,  # noqa: F811
    tmp_path: Path,
    evaluator: Evaluator,
) -> None:
    """A message goes as the identity of the notifications, not as the run, so
    there is no context of a run to state (ADR 0230)."""

    async def body() -> None:
        async with rig(dsn, tmp_path, evaluator, connections=_in_force) as r:
            smtp, clock = Smtp(), Clock()
            await _setup(r, smtp, clock)
            declared = {**mail.MANIFEST, "spec": {**mail.MANIFEST["spec"], "run_context": True}}
            await r.registry.register(declared, endpoint="https://127.0.0.1:9", trust="platform")
            await person(r.env.pool, "P-anna", mail_to="anna@example.org")
            run_id = await r.start(_tell())
            worker = await r.worker(notifications=True)
            assert await r.until(worker, run_id, DONE) == "succeeded"
            await _deliver(worker, clock)
            assert smtp.calls == 0
            rows = {d["channel"]: d["error"] for d in await r.env.pool.fetch(DELIVERIES)}
            assert rows == {"mail": "run_context", "tasklist": None}

    run(body())


def test_an_undeliverable_message_stays_on_the_task_list_and_is_listed_as_failed(
    dsn: str,  # noqa: F811
    tmp_path: Path,
    evaluator: Evaluator,
) -> None:
    async def body() -> None:
        async with rig(dsn, tmp_path, evaluator, connections=_in_force) as r:
            smtp, clock = Smtp(error=smtplib.SMTPResponseException(550, b"no")), Clock()
            notifications = await _setup(r, smtp, clock)
            await person(r.env.pool, "P-anna")  # the directory has no address
            await person(r.env.pool, "P-ben", mail_to="ben@example.org")
            run_id = await r.start(_tell(to="{persons: [P-anna, P-ben]}"))
            worker = await r.worker(notifications=True)
            # on_undeliverable defaults to continue: the run goes on.
            assert await r.until(worker, run_id, DONE) == "succeeded"
            await _deliver(worker, clock)
            assert smtp.sent == []
            rows = [tuple(d)[:3] + (d["error"],) for d in await r.env.pool.fetch(DELIVERIES)]
            assert rows == [
                ("P-anna", "mail", "failed", "no_address"),
                ("P-ben", "mail", "failed", "permanent"),
                ("P-anna", "tasklist", "sent", None),
                ("P-ben", "tasklist", "sent", None),
            ]
            failed = await notifications.listing("failed")
            assert [(f["person"], f["channel"], f["error"]) for f in failed] == [
                ("P-anna", "mail", "no_address"),
                ("P-ben", "mail", "permanent"),
            ]
            assert all("text" not in f and "subject" not in f for f in failed)
            # An operator sends a failed delivery again; it is due at once.
            smtp.error = None
            ben = next(f["id"] for f in failed if f["person"] == "P-ben")
            assert (await notifications.redeliver(ben, actor="P-op"))["state"] == "pending"
            await _deliver(worker, clock, rounds=1)
            assert [s[0] for s in smtp.sent] == [["ben@example.org"]]

            # The step may ask to fail instead: known when the message is recorded.
            run_id = await r.start(_tell("  on_undeliverable: fail\n"))
            assert await r.until(worker, run_id, DONE) == "failed"
            error = (await r.env.layer.run(run_id)).steps[0].error
            assert error["detail"]["code"] == "FLOW-NOTIFY-UNDELIVERABLE"

    run(body())


def test_above_the_ceiling_of_a_channel_only_a_pointer_leaves(
    dsn: str,  # noqa: F811
    tmp_path: Path,
    evaluator: Evaluator,
) -> None:
    async def body() -> None:
        async with rig(dsn, tmp_path, evaluator, connections=_in_force) as r:
            smtp, clock = Smtp(), Clock()
            await _setup(r, smtp, clock)
            await person(r.env.pool, "P-anna", mail_to="anna@example.org")
            run_id = await r.start(classed(_tell(), "personal"))
            worker = await r.worker(notifications=True)
            assert await r.until(worker, run_id, DONE) == "succeeded"
            await _deliver(worker, clock, rounds=1)
            ((rcpts, subject, text),) = smtp.sent
            assert rcpts == ["anna@example.org"]
            for part in ("Salary", "Huber", "4711"):
                assert part not in subject + text
            notification = (await r.env.layer.run(run_id)).steps[0].output["notification"]
            assert "probe" in subject
            assert "probe" in text
            assert f"{BASE}/notifications/{notification}" in text
            modes = {d["channel"]: d["mode"] for d in await r.env.pool.fetch(DELIVERIES)}
            # The task list is read after sign-in in Flow; mail leaves the installation.
            assert modes == {"mail": "pointer", "tasklist": "full"}

    run(body())


def test_a_free_address_from_event_data_is_never_a_recipient(
    dsn: str,  # noqa: F811
    tmp_path: Path,
    evaluator: Evaluator,
) -> None:
    async def body() -> None:
        async with rig(dsn, tmp_path, evaluator, connections=_in_force) as r:
            smtp, clock = Smtp(), Clock()
            await _setup(r, smtp, clock)
            await person(r.env.pool, "P-owner", mail_to="owner@example.org")
            text = _tell(to='{expression: "${trigger.data.reply_to}"}')
            workflow = r.interp.load(text)
            event = {"id": "e-1", "data": {"reply_to": "eve@elsewhere.example"}}
            start = dataclasses.replace(
                r.interp.run_start(workflow, event, trigger="manual"), started_by="P-owner"
            )
            run_id = await r.env.layer.start(start)
            worker = await r.worker(notifications=True)
            assert await r.until(worker, run_id, DONE) == "succeeded"
            await _deliver(worker, clock, rounds=1)
            # Nothing goes to the address; the starter is told on the task list.
            assert smtp.sent == []
            rows = [tuple(d)[:3] for d in await r.env.pool.fetch(DELIVERIES)]
            assert rows == [("P-owner", "tasklist", "sent")]
            row = await r.env.pool.fetchrow(
                "SELECT warnings::text AS warnings FROM flow_api.notifications"
            )
            assert '"unresolved"' in row["warnings"]
            everything = await r.env.pool.fetchval(
                "SELECT (SELECT coalesce(string_agg(n::text, ''), '') FROM flow_api.notifications n"
                " WHERE n.run_id = $1) || (SELECT coalesce(string_agg(d::text, ''), '')"
                " FROM flow_api.notification_deliveries d)",
                run_id,
            )
            assert "elsewhere" not in everything
            assert (await r.env.layer.run(run_id)).steps[0].output["recipients"] == 0

    run(body())


def test_the_cap_per_run_stops_a_flood(
    dsn: str,  # noqa: F811
    tmp_path: Path,
    evaluator: Evaluator,
) -> None:
    flood = definition(
        """
- id: each
  type: for@1
  items: "${[1, 2, 3, 4]}"
  max_parallel: 1
  steps:
    - id: tell
      type: notify@1
      to: {persons: [P-anna]}
      text: Row done.
"""
    )

    async def body() -> None:
        async with rig(dsn, tmp_path, evaluator, connections=_in_force) as r:
            smtp, clock = Smtp(), Clock()
            await _setup(r, smtp, clock, run_cap=2)
            await person(r.env.pool, "P-anna", mail_to="anna@example.org")
            run_id = await r.start(flood)
            worker = await r.worker(notifications=True)
            assert await r.until(worker, run_id, DONE) == "failed"
            view = await r.env.layer.run(run_id)
            errors = [s.error for s in view.steps if s.error]
            assert errors[0]["detail"]["code"] == "FLOW-NOTIFY-RUN-CAP"
            assert await r.env.pool.fetchval("SELECT count(*) FROM flow_api.notifications") == 2
            await _deliver(worker, clock, rounds=1)
            assert smtp.calls == 2

    run(body())


def test_preferences_mute_information_but_never_a_call_for_action(
    dsn: str,  # noqa: F811
    tmp_path: Path,
    evaluator: Evaluator,
) -> None:
    async def body() -> None:
        async with rig(dsn, tmp_path, evaluator, connections=_in_force) as r:
            smtp, clock = Smtp(), Clock()
            notifications = await _setup(r, smtp, clock)
            await person(r.env.pool, "P-anna", mail_to="anna@example.org")
            await notifications.set_preferences(
                "P-anna", {"channels": [], "mute_info": True, "locale": "en"}
            )
            worker = await r.worker(notifications=True)
            for urgency in ("info", "action"):
                run_id = await r.start(_tell(f"  urgency: {urgency}\n"))
                assert await r.until(worker, run_id, DONE) == "succeeded"
            rows = await r.env.pool.fetch(
                "SELECT n.urgency, d.channel FROM flow_api.notification_deliveries d"
                " JOIN flow_api.notifications n ON n.id = d.notification_id"
                " ORDER BY n.id, d.channel"
            )
            assert [tuple(x) for x in rows] == [
                ("info", "tasklist"),
                ("action", "mail"),
                ("action", "tasklist"),
            ]

    run(body())


def test_a_lost_send_is_never_repeated_on_its_own(
    dsn: str,  # noqa: F811
    tmp_path: Path,
    evaluator: Evaluator,
) -> None:
    # mail/send is at most once: a delivery whose answer never came ends as
    # failed with unknown_outcome; only an operator sends it again.
    async def body() -> None:
        async with rig(dsn, tmp_path, evaluator, connections=_in_force) as r:
            smtp, clock = Smtp(), Clock()
            notifications = await _setup(r, smtp, clock)
            await person(r.env.pool, "P-anna", mail_to="anna@example.org")
            run_id = await r.start(_tell())
            worker = await r.worker()  # this worker takes no deliveries
            assert await r.until(worker, run_id, DONE) == "succeeded"
            (job,) = await notifications.claim("worker/default/w9", 5)
            assert job["input"]["to"] == ["anna@example.org"]
            assert await notifications.claim("worker/default/w8", 5) == []
            clock.advance(3600)
            assert await notifications.sweep() == {"expired": 1}
            (row,) = [d for d in await r.env.pool.fetch(DELIVERIES) if d["channel"] == "mail"]
            assert (row["state"], row["error"]) == ("failed", "unknown_outcome")
            # The late answer of the first worker changes nothing.
            assert not await notifications.report(job["id"], job["token"], "ok")
            assert await notifications.claim("worker/default/w8", 5) == []
            # A person locked after the message was recorded gets no mail (SE-26).
            await notifications.redeliver(job["id"], actor="P-op")
            await r.env.pool.execute("UPDATE flow_directory.persons SET active = false")
            assert await notifications.claim("worker/default/w8", 5) == []
            (row,) = [d for d in await r.env.pool.fetch(DELIVERIES) if d["channel"] == "mail"]
            assert (row["state"], row["error"]) == ("failed", "person_inactive")

    run(body())


def test_notifications_go_with_the_data_of_their_run(
    dsn: str,  # noqa: F811
    tmp_path: Path,
    evaluator: Evaluator,
) -> None:
    async def body() -> None:
        async with rig(dsn, tmp_path, evaluator, connections=_in_force) as r:
            await _setup(r, Smtp(), Clock())
            await person(r.env.pool, "P-anna", mail_to="anna@example.org")
            run_id = await r.start(_tell())
            worker = await r.worker()
            assert await r.until(worker, run_id, DONE) == "succeeded"
            await erasure.erase_side_tables(r.env.pool, run_id)
            row = await r.env.pool.fetchrow("SELECT subject, body FROM flow_api.notifications")
            assert (row["subject"], row["body"]) == (None, None)
            # Nothing of an erased run is sent any more.
            states = {d["channel"]: d["state"] for d in await r.env.pool.fetch(DELIVERIES)}
            assert states["mail"] == "suppressed"
            await erasure.drop_side_rows(r.env.pool, [run_id])
            assert await r.env.pool.fetchval("SELECT count(*) FROM flow_api.notifications") == 0
            assert await r.env.pool.fetch(DELIVERIES) == []

    run(body())


def test_only_the_pools_named_for_it_claim_deliveries(
    dsn: str,  # noqa: F811
    tmp_path: Path,
    evaluator: Evaluator,
) -> None:
    """Review finding 4: a delivery carries the address of a person and a
    reference to the secret of the mail connection; a worker of a pool that
    was separated for other work gets none, and its try is on the chain."""

    async def body() -> None:
        async with rig(dsn, tmp_path, evaluator, connections=_in_force) as r:
            smtp, clock = Smtp(), Clock()
            await _setup(r, smtp, clock)
            await person(r.env.pool, "P-anna", mail_to="anna@example.org")
            run_id = await r.start(_tell())
            # The step is recorded by flow-control at the claim of any worker.
            assert await r.until(await r.worker(name="w0"), run_id, DONE) == "succeeded"
            other = await r.worker(pool="partner", name="w9", notifications=True)
            with pytest.raises(ControlError) as refused:
                await other.control.post("notifications/claim", {"slots": 5})
            assert (refused.value.status, refused.value.reason) == (403, "pool_not_allowed")
            with pytest.raises(ControlError) as refused:
                await other.control.post(
                    "notifications/report", {"id": 1, "token": "t", "outcome": "ok"}
                )
            assert (refused.value.status, refused.value.reason) == (403, "pool_not_allowed")
            # The worker itself stops asking instead of failing its rounds.
            await _deliver(other, clock)
            assert other.notifications is False
            assert smtp.calls == 0
            rows = await r.env.pool.fetch(DELIVERIES)
            assert [(x["channel"], x["state"], x["attempts"]) for x in rows] == [
                ("mail", "pending", 0),
                ("tasklist", "sent", 0),
            ]
            entries, _ = await governance.load(r.env.pool)
            bodies = [json.loads(e.body) for e in entries]
            assert [
                (b["object"], b["actor"], b["detail"])
                for b in bodies
                if b["action"] == "notification.claim_refused"
            ] == [("worker/partner/w9", "worker/partner/w9", {"pool": "partner"})]
            # No pool is named: nobody claims, also not the default pool.
            r.protocol.notification_pools = frozenset()
            worker = await r.worker(notifications=True)
            with pytest.raises(ControlError):
                await worker.control.post("notifications/claim", {"slots": 5})
            r.protocol.notification_pools = frozenset({"default"})
            await _deliver(worker, clock)
            assert smtp.calls == 1

    run(body())


def test_the_pools_that_deliver_come_from_the_setting_of_the_installation() -> None:
    pools = wiring.notification_pools
    # Without an outbound channel there is nothing to hand out.
    assert pools({}) == frozenset()
    # The mail channel alone: the pool every installation has.
    assert pools({"FLOW_NOTIFY_MAIL_CONNECTION": "notify-mail"}) == {"default"}
    # The webhook channel (ADR 0119) is delivered by workers the same way.
    assert pools({"FLOW_NOTIFY_WEBHOOK_CONNECTION": "notify-hook"}) == {"default"}
    assert pools({"FLOW_NOTIFY_WEBHOOK_CONNECTION": ""}) == frozenset()
    named = {"FLOW_NOTIFY_MAIL_CONNECTION": "notify-mail", "FLOW_NOTIFY_WORKER_POOLS": "mail, ops"}
    assert pools(named) == {"mail", "ops"}
    assert pools({"FLOW_NOTIFY_WORKER_POOLS": "mail"}) == {"mail"}
    for bad in ("poller", "Mail", "a b"):
        with pytest.raises(ValueError, match="FLOW_NOTIFY_WORKER_POOLS"):
            pools({"FLOW_NOTIFY_WORKER_POOLS": bad})
