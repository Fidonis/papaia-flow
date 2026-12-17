"""Start from a conversation and the notices to the assistant against the
database (FL-26, FLO-39-A1/A2/A4, ADR 0150).

Needs ``FLOW_TEST_DSN`` (``make test-db``). Checked against stand-ins: the
assistant is the caller of the API with a person's token (no running
assistant module); its answer ``404`` is reported to the outbox the way the
worker reports the provider's outcome.
"""

from __future__ import annotations

import datetime as dt
import json
import uuid
from typing import Any

from api_support import ApiRig, api_rig, auth
from engine_support import dsn, run  # noqa: F401
from test_notifications import person
from test_oidc import token

from papaia_flow_access.model import FolderRole, SubjectKind
from papaia_flow_definition import conversation
from papaia_flow_interpreter.executors import Call
from papaia_flow_services.api import PREFIX
from papaia_flow_services.notifications import Message, Notifications

WORKFLOW = """\
apiVersion: flow.papaia/v1beta1
kind: Workflow
metadata: {{name: {name}, folder: {folder}, title: {name}}}
spec:
  data_class: internal
  run_as: {{mode: caller}}
{block}  triggers:
    - id: start
      type: manual@1
  steps:
    - id: note
      type: set@1
      values: {{n: 1}}
"""
STARTABLE = "  conversation:\n    startable: true\n    reply: {text: done}\n"
LISTING = f"{PREFIX}/workflows?startable=true&channel=conversation"
ASSIST = "papaia-assist"


def _anna(key: str | None = None) -> dict[str, str]:
    """Anna's exchanged token as the assistant presents it: no group that
    reaches every folder, the assistant's client as authorized party."""
    headers = {
        "Authorization": "Bearer "
        + token(
            sub="anna",
            person_id="P-anna",
            azp=ASSIST,
            realm_access={"roles": ["flow-user"]},
            kc_groups=[],
        )
    }
    if key is not None:
        headers["Idempotency-Key"] = key
    return headers


async def _setup(r: ApiRig) -> None:
    for folder in ("/sales", "/hr"):
        await r.api.access.create_folder(folder, actor="rig")
        for owner in ("P-own", "P-own2"):
            await r.api.access.bind(
                SubjectKind.PERSON, owner, folder, FolderRole.OWNER, "dev", "rig"
            )
    await r.api.access.bind(SubjectKind.PERSON, "P-anna", "/sales", FolderRole.RUNNER, "dev", "rig")
    # X is shared with Anna and startable; Z is shared but not startable
    # from a conversation; Y is startable but not shared with Anna.
    await r.apply(WORKFLOW.format(name="x-order", folder="sales", block=STARTABLE))
    await r.apply(WORKFLOW.format(name="z-report", folder="sales", block=""))
    await r.apply(WORKFLOW.format(name="y-salary", folder="hr", block=STARTABLE))


async def _start(r: ApiRig, workflow: str, key: str) -> Any:
    return await r.http.post(
        f"{PREFIX}/runs",
        json={"workflow": workflow, "input": {}, "channel": "conversation"},
        headers=_anna(key),
    )


def test_anna_sees_and_starts_only_shared_startable_workflows_once_per_key(
    dsn: str,  # noqa: F811
) -> None:
    async def body() -> None:
        async with api_rig(dsn) as r:
            await _setup(r)
            listed = await r.http.get(LISTING, headers=_anna())
            assert listed.status_code == 200, listed.text  # noqa: PLR2004
            names = [w["workflow"] for w in listed.json()["workflows"]]
            # FLO-39-A2: Y is not named; Z is not offered for the conversation.
            assert names == ["x-order"]
            assert listed.json()["workflows"][0]["reply"] is True

            refused = await _start(r, "y-salary", "k-y")
            assert refused.status_code == 403, refused.text  # noqa: PLR2004
            # The same answer as for a name that does not exist: nothing is told.
            missing = await _start(r, "no-such-flow", "k-n")
            assert missing.json() == refused.json()
            closed = await _start(r, "z-report", "k-z")
            assert closed.status_code == 403  # noqa: PLR2004
            assert closed.json()["code"] == "FLOW-CONVERSATION-NOT-STARTABLE"

            # FLO-39-A1: a run with Anna as identity and origin "assistant".
            key = str(uuid.uuid4())
            first = await _start(r, "x-order", key)
            assert first.status_code == 201, first.text  # noqa: PLR2004
            again = await _start(r, "x-order", key)
            assert again.status_code == 201  # noqa: PLR2004
            assert again.headers["Idempotency-Replayed"] == "true"
            assert again.json()["run_id"] == first.json()["run_id"]
            view = await r.env.layer.run(first.json()["run_id"])
            assert view.identity == {
                "trigger": "assistant",
                "identity_kind": "person",
                "subject": "P-anna",
                "initiator": {"module_azp": ASSIST, "sub": "P-anna"},
            }
            runs = await r.http.get(f"{PREFIX}/runs", headers=auth("flow-admin", sub="adm"))
            assert [x["workflow"] for x in runs.json()["runs"]].count("x-order") == 1

    run(body())


def test_a_start_from_a_conversation_is_checked_at_the_boundary(
    dsn: str,  # noqa: F811
) -> None:
    async def body() -> None:
        async with api_rig(dsn) as r:
            await _setup(r)
            unknown = await r.http.post(
                f"{PREFIX}/runs",
                json={"workflow": "x-order", "channel": "conversation", "approve": True},
                headers=_anna("k-1"),
            )
            assert unknown.status_code == 400, unknown.text  # noqa: PLR2004
            other = await r.http.post(
                f"{PREFIX}/runs",
                json={"workflow": "x-order", "channel": "mail"},
                headers=_anna("k-2"),
            )
            assert other.status_code == 400  # noqa: PLR2004
            service = await r.http.post(
                f"{PREFIX}/runs",
                json={"workflow": "x-order", "channel": "conversation"},
                headers=auth("flow-user", sub="svc-robot", person="", key="k-3"),
            )
            assert service.status_code == 403  # noqa: PLR2004
            assert service.json()["code"] == "FLOW-CONVERSATION-PERSON-ONLY"
            half = await r.http.get(f"{PREFIX}/workflows?startable=true", headers=_anna())
            assert half.status_code == 400  # noqa: PLR2004
            # ADR 0193: the origin of the conversation, only with one.
            for body, key in (
                ({"workflow": "x-order", "origin": "work"}, "k-4"),
                ({"workflow": "x-order", "channel": "conversation", "origin": "teams"}, "k-5"),
            ):
                odd = await r.http.post(f"{PREFIX}/runs", json=body, headers=_anna(key))
                assert odd.status_code == 400, odd.text  # noqa: PLR2004
            work = await r.http.post(
                f"{PREFIX}/runs",
                json={"workflow": "x-order", "channel": "conversation", "origin": "work"},
                headers=_anna("k-6"),
            )
            assert work.status_code == 201, work.text  # noqa: PLR2004

    run(body())


async def _chain(r: ApiRig, action: str) -> list[dict[str, Any]]:
    bodies = await r.env.pool.fetch("SELECT body FROM flow_gov.chain ORDER BY seq")
    return [e for e in (json.loads(b["body"]) for b in bodies) if e.get("action") == action]


async def _hook(n: Notifications) -> None:
    await n.configure_channel("assist", kind="webhook", connection="notify-chat", external=False)


async def _told(r: ApiRig, n: Notifications, kind: str = "approval") -> int:
    async with r.env.pool.acquire() as con, con.transaction():
        recorded = await n._record(  # noqa: SLF001 - the recording of one event
            con,
            Message(
                dedup_key=f"test:{uuid.uuid4()}",
                kind=kind,
                run_id=1,
                step="approve",
                workflow="x-order",
                folder="/sales",
                started_by="P-cem",
                data_class="internal",
                urgency="action",
                persons=["P-ben"],
                groups=[],
            ),
        )
    return recorded.id


def test_a_receiver_that_does_not_know_the_person_leads_to_the_next_channel(
    dsn: str,  # noqa: F811
) -> None:
    async def body() -> None:
        async with api_rig(dsn) as r:
            n = Notifications(r.env.pool, base_url="https://flow.example")
            await _hook(n)
            await n.configure_channel("mail", kind="mail", connection="team-mail", external=False)
            await person(r.env.pool, "P-ben", mail_to="ben@example.org")
            notification = await _told(r, n)
            jobs = {j["channel"]: j for j in await n.claim("w-1")}
            hook = jobs["assist"]
            assert hook["input"]["data"]["event"] == "task.created"
            # The mail of the same message is reported as sent first.
            assert await n.report(jobs["mail"]["id"], jobs["mail"]["token"], "ok")
            # Ben never opened the assistant: it answers 404 (FLO-39-A4).
            assert await n.report(hook["id"], hook["token"], "permanent", "not_found")
            rows = await r.env.pool.fetch(
                "SELECT id, channel, state, error, fallback_of, fallback_reason"
                " FROM flow_api.notification_deliveries WHERE notification_id = $1"
                " AND channel <> 'tasklist' ORDER BY id",
                notification,
            )
            # The only mail channel already had the message: the task list
            # holds it, and the chain names the reason.
            assert [(x["channel"], x["state"]) for x in rows] == [
                ("assist", "failed"),
                ("mail", "sent"),
            ]
            fallback = await _chain(r, "notification.fallback")
            assert fallback[-1]["detail"]["channel"] == "tasklist"
            assert fallback[-1]["detail"]["error"] == "not_found"

            # Without a mail delivery before, the next channel gets one and
            # the delivery log names why.
            await r.env.pool.execute("UPDATE flow_api.notification_preferences SET channels = NULL")
            await r.env.pool.execute(
                "INSERT INTO flow_api.notification_preferences (person_id, channels)"
                " VALUES ('P-ben', ARRAY['assist']) ON CONFLICT (person_id)"
                " DO UPDATE SET channels = ARRAY['assist']"
            )
            second = await _told(r, n)
            (job,) = await n.claim("w-1")
            assert job["channel"] == "assist"
            assert await n.report(job["id"], job["token"], "permanent", "not_found")
            rows = await r.env.pool.fetch(
                "SELECT id, channel, state, fallback_of, fallback_reason"
                " FROM flow_api.notification_deliveries WHERE notification_id = $1"
                " AND channel <> 'tasklist' ORDER BY id",
                second,
            )
            assert [(x["channel"], x["state"], x["fallback_reason"]) for x in rows] == [
                ("assist", "failed", None),
                ("mail", "pending", "not_found"),
            ]
            assert rows[1]["fallback_of"] == rows[0]["id"]
            listed = {d["id"]: d for d in await n.listing("pending")}
            assert listed[rows[1]["id"]]["fallback_reason"] == "not_found"
            # A refused signature is no unknown person: no fallback.
            third = await _told(r, n)
            (job,) = [j for j in await n.claim("w-1") if j["notification"] == third]
            assert await n.report(job["id"], job["token"], "permanent", "auth")
            assert (
                await r.env.pool.fetchval(
                    "SELECT count(*) FROM flow_api.notification_deliveries"
                    " WHERE notification_id = $1 AND fallback_of IS NOT NULL",
                    third,
                )
                == 0
            )

    run(body())


def test_a_decided_task_is_closed_for_the_assistant_only(
    dsn: str,  # noqa: F811
) -> None:
    async def body() -> None:
        async with api_rig(dsn) as r:
            n = Notifications(r.env.pool, base_url="https://flow.example")
            await _hook(n)
            await n.configure_channel("mail", kind="mail", connection="team-mail", external=False)
            await person(r.env.pool, "P-ben", mail_to="ben@example.org")
            now = dt.datetime.now(dt.UTC)
            task = await r.env.pool.fetchrow(
                "INSERT INTO flow_api.approval_tasks (run_id, position, step, workflow, folder,"
                " deployment_digest, started_by, parameter_hash, persons, groups, outcomes,"
                " quorum, since, state, decision, decided_at) VALUES (1, 0, 'approve',"
                " 'x-order', '/sales', $1, 'P-cem', $1, ARRAY['P-ben'], ARRAY[]::text[],"
                " ARRAY['approve'], 1, $2, 'decided', 'approve', $2) RETURNING *",
                "sha256:" + "a" * 64,
                now,
            )
            async with r.env.pool.acquire() as con, con.transaction():
                recorded = await n.task_closed(con, task)
            rows = await r.env.pool.fetch(
                "SELECT channel FROM flow_api.notification_deliveries WHERE notification_id = $1",
                recorded.id,
            )
            # No mail and no entry on the task list: the receiver updates its card.
            assert [x["channel"] for x in rows] == ["assist"]
            (job,) = await n.claim("w-1")
            assert job["input"]["data"]["event"] == "task.closed"
            assert job["input"]["data"]["task"] == task["id"]
            assert job["input"]["data"]["link"].endswith(f"/tasks/approvals/{task['id']}")
            # The settling of decided tasks does not take the notice back.
            await n.settle()
            state = await r.env.pool.fetchval(
                "SELECT state FROM flow_api.notification_deliveries WHERE id = $1", job["id"]
            )
            assert state == "pending"

    run(body())


def test_the_reply_of_a_run_goes_to_the_conversation_as_run_completed(
    dsn: str,  # noqa: F811
) -> None:
    """FLO-39-A6: the reply step the planner adds is recorded as ``completed``
    for the channel of the assistant, whatever the person chose for others."""

    async def body() -> None:
        async with api_rig(dsn) as r:
            n = Notifications(
                r.env.pool, base_url="https://flow.example", conversation_channel="assist"
            )
            await _hook(n)
            await n.configure_channel("mail", kind="mail", connection="team-mail", external=False)
            await person(r.env.pool, "P-anna", mail_to="anna@example.org")
            await r.env.pool.execute(
                "INSERT INTO flow_api.notification_preferences (person_id, channels, mute_info)"
                " VALUES ('P-anna', ARRAY['mail'], true)"
            )
            workflow = r.api.interpreter.load(
                WORKFLOW.format(name="x-order", folder="sales", block=STARTABLE)
            )
            step = conversation.reply_step(workflow.data, "P-anna")
            assert step is not None
            call = Call(
                run_id=7,
                step_id=conversation.REPLY_STEP,
                type="notify@1",
                config={k: step[k] for k in ("to", "text", "channel", "urgency")},
                idempotency_key=f"7/{conversation.REPLY_STEP}/0",
                attempt=1,
                data_class="internal",
                run_as={},
            )
            result = await n.execute(call, workflow, position=1, started_by="P-anna")
            notification = result.output["notification"]
            kind = await r.env.pool.fetchval(
                "SELECT kind FROM flow_api.notifications WHERE id = $1", notification
            )
            assert kind == "completed"
            rows = await r.env.pool.fetch(
                "SELECT channel, mode FROM flow_api.notification_deliveries"
                " WHERE notification_id = $1 ORDER BY channel",
                notification,
            )
            assert [(x["channel"], x["mode"]) for x in rows] == [
                ("assist", "full"),
                ("tasklist", "full"),
            ]
            (job,) = await n.claim("w-1")
            data = job["input"]["data"]
            assert (data["event"], data["title"]) == ("run.completed", "done")
            assert data["person"] == "P-anna"

    run(body())
