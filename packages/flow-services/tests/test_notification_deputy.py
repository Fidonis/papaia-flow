"""A person who named a deputy is absent for Flow: what is told to them is
told to the deputy too, one hop and never in a circle (ADR 0119).

Needs ``FLOW_TEST_DSN`` (``make test-db``). The deputy record is the
delegation of ADR 0058 and ADR 0086; no mail leaves in these tests.
"""

from __future__ import annotations

import datetime as dt
from typing import Any

from api_support import ApiRig, api_rig, approvals_of
from engine_support import dsn, run  # noqa: F401 - fixture
from test_approvals import _waiting_offer, berlin
from test_notification_api import _outbox, _people, _vote
from test_notifications import person

from papaia_flow_interpreter.executors import Call
from papaia_flow_services.commands import LocalControl

ROWS = (
    "SELECT n.kind, d.person_id, d.channel, d.mode, d.state"
    " FROM flow_api.notification_deliveries d"
    " JOIN flow_api.notifications n ON n.id = d.notification_id"
    " ORDER BY n.id, d.channel, d.person_id"
)


async def _deputy(r: ApiRig, delegator: str, delegate: str, folder: str = "/", **kw: Any) -> None:
    """A deputy record as the delegation API stores it."""
    until = kw.get("until", dt.datetime.now(dt.UTC) + dt.timedelta(days=60))
    await r.env.pool.execute(
        "INSERT INTO flow_access.delegations (delegator, delegate, folder, environment, reason,"
        " created_by, until, ended_by, ended_at)"
        " VALUES ($1, $2, $3, 'dev', 'leave', $1, $4, $5, $6)",
        delegator,
        delegate,
        folder,
        until,
        kw.get("ended_by"),
        kw.get("ended_at"),
    )


async def _rows(r: ApiRig) -> list[tuple[Any, ...]]:
    return [tuple(x) for x in await r.env.pool.fetch(ROWS)]


def test_an_approval_reaches_the_deputy_one_hop_and_no_circle(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with api_rig(dsn) as r:
            await _people(r)
            for name in ("ben", "dora", "zed"):
                await person(r.env.pool, f"P-{name}", mail_to=f"{name}@example.org")
            # Anna is away and names Ben; Ben names Anna back and the clerk
            # names Dora, whose own deputy is not asked (one hop).
            await _deputy(r, "P-anna", "P-ben")
            await _deputy(r, "P-ben", "P-anna")
            await _deputy(r, "P-c-1", "P-dora")
            await _deputy(r, "P-dora", "P-zed")
            await _waiting_offer(r, quorum=1)
            await approvals_of(r).sync(now=berlin(18, 15))
            told = [(p, c, m) for k, p, c, m, s in await _rows(r) if k == "approval"]
            assert told == [
                ("P-anna", "mail", "pointer"),
                ("P-ben", "mail", "pointer"),
                ("P-c-1", "mail", "pointer"),
                ("P-dora", "mail", "pointer"),
                ("P-anna", "tasklist", "full"),
                ("P-ben", "tasklist", "full"),
                ("P-c-1", "tasklist", "full"),
                ("P-dora", "tasklist", "full"),
            ]
            mine = await _outbox(r).mine("P-ben")
            assert mine[0]["href"].startswith("/tasks/approvals/")
            # The task is decided: nobody is asked any more, the deputies neither.
            assert (await _vote(r, "anna", person="P-anna")).json()["decided"] is True
            assert {s for k, p, c, m, s in await _rows(r) if k == "approval"} == {"suppressed"}

    run(body())


def test_a_message_of_a_step_reaches_the_deputy_as_a_pointer_only(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with api_rig(dsn) as r:
            await _people(r)
            await person(r.env.pool, "P-ben", mail_to="ben@example.org")
            await person(r.env.pool, "P-old", mail_to="old@example.org")
            await person(r.env.pool, "P-far", mail_to="far@example.org")
            await _deputy(r, "P-anna", "P-ben", folder="/")
            # A record that ended, and one for another folder, tell nobody.
            await r.api.access.create_folder("/plant", actor="rig")
            await _deputy(r, "P-lead", "P-far", folder="/plant")
            await _deputy(r, "P-c-1", "P-old", ended_by="P-c-1", ended_at=dt.datetime.now(dt.UTC))
            dep = await r.apply()
            control = r.api.control
            assert isinstance(control, LocalControl)
            workflow = await control.interpreter.workflow(dep["deployment_digest"])
            call = Call(
                run_id=5,
                step_id="tell",
                type="notify@1",
                config={
                    "to": {"persons": ["P-anna", "P-lead", "P-c-1"]},
                    "subject": "Offer 4711",
                    "text": "Salary sheet of Ms Huber waits.",
                },
                idempotency_key="5/tell/0",
                attempt=1,
                data_class="internal",
                run_as={},
            )
            outbox = _outbox(r)
            result = await outbox.execute(call, workflow, position=0, started_by="")
            # The step counts whom it named; the deputy is told on top.
            assert result.output["recipients"] == 3
            modes = {(p, c): m for k, p, c, m, s in await _rows(r)}
            assert modes == {
                ("P-anna", "mail"): "full",
                ("P-anna", "tasklist"): "full",
                ("P-c-1", "mail"): "full",
                ("P-c-1", "tasklist"): "full",
                ("P-lead", "mail"): "full",
                ("P-lead", "tasklist"): "full",
                ("P-ben", "mail"): "pointer",
                ("P-ben", "tasklist"): "pointer",
            }
            (seen,) = await outbox.mine("P-ben")
            assert "Salary" not in seen["title"] + seen["text"]
            assert "4711" not in seen["title"] + seen["text"]
            assert seen["warnings"] == ["deputy"]
            (own,) = await outbox.mine("P-anna")
            assert own["text"] == "Salary sheet of Ms Huber waits."

    run(body())
