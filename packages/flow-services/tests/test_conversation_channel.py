"""The channel to the assistant and the start from a conversation (FL-26, ADR 0150).

Pure tests without a database. Checked against a stand-in: the receiving
side is a function of the test that behaves like the endpoint of the
assistant module (signature first, then the id it has seen); no delivery
is sent to a running assistant module.
"""

from __future__ import annotations

import asyncio
import datetime as dt
import json
import time
from typing import Any

import httpx
import pytest
from test_module_relay import bearer

from papaia_flow_contract import signing
from papaia_flow_definition import conversation
from papaia_flow_services import wiring
from papaia_flow_services.api import _startable_listing
from papaia_flow_services.module_relay import ModuleRelay
from papaia_flow_services.notifications import EVENTS, TEXTS, Notifications, render
from papaia_flow_services.problems import ApiError
from papaia_flow_services.relay_routes import ASSISTANT

SECRET = b"k" * 32
NOW = dt.datetime(2026, 11, 22, 9, 0, tzinfo=dt.UTC)
BASE = "https://flow.example.org"


def _row(kind: str, task: int | None = 93) -> dict[str, Any]:
    return {
        "delivery": 4711,
        "id": 812,
        "kind": kind,
        "person_id": "P-ben",
        "urgency": "action",
        "approval_task": task,
        "workflow": "order",
        "subject": None,
        "body": None,
    }


def _event(kind: str, task: int | None = 93) -> dict[str, Any]:
    row = _row(kind, task)
    title, _, href = render(row, "pointer", "de", BASE)
    return Notifications(pool=None, base_url=BASE)._event(row, title, href, NOW)


class Assistant:
    """Stand-in of the receiving endpoint: a notice without a valid
    signature is refused before anything is read; an id it has seen is
    answered 200 and not shown again."""

    def __init__(self) -> None:
        self.keys = signing.SigningKeys(secrets=(SECRET,))
        self.replay = signing.MemoryReplayStore()
        self.shown: list[dict[str, Any]] = []

    def receive(self, headers: dict[str, str], body: bytes) -> int:
        try:
            msg_id = signing.verify(headers, body, self.keys, now=time.time())
        except signing.SignatureError:
            return 401
        envelope = json.loads(body)
        if envelope["id"] != msg_id or envelope["type"] != "flow.notification":
            return 422
        if not self.replay.first("flow", msg_id, time.time()):
            return 200
        self.shown.append(envelope["data"])
        return 200


def _sent(event: dict[str, Any], secret: bytes = SECRET) -> tuple[dict[str, str], bytes]:
    """The request as the provider ``http`` builds it (action ``event``)."""
    envelope = {"specversion": "1.0", **event, "datacontenttype": "application/json"}
    body = json.dumps(envelope, ensure_ascii=False, separators=(",", ":")).encode()
    return signing.sign(body, msg_id=event["id"], timestamp=time.time(), secret=secret), body


# -- FLO-39-A5 -----------------------------------------------------------------------


def test_an_unsigned_notice_is_refused_by_the_stand_in() -> None:
    assistant = Assistant()
    _, body = _sent(_event("approval"))
    assert assistant.receive({"content-type": "application/cloudevents+json"}, body) == 401
    assert assistant.shown == []


def test_a_notice_with_a_wrong_signature_or_changed_body_is_refused() -> None:
    assistant = Assistant()
    headers, body = _sent(_event("approval"), secret=b"x" * 32)
    assert assistant.receive(headers, body) == 401
    headers, body = _sent(_event("approval"))
    assert assistant.receive(headers, body.replace(b"P-ben", b"P-eve")) == 401
    assert assistant.shown == []


def test_a_repeated_notice_id_shows_no_second_notice() -> None:
    assistant = Assistant()
    headers, body = _sent(_event("approval"))
    assert assistant.receive(headers, body) == 200
    again, body = _sent(_event("approval"))
    assert assistant.receive(again, body) == 200
    assert len(assistant.shown) == 1


# -- the events (FLO-39-A3, A6) --------------------------------------------------------


def test_a_waiting_task_is_task_created_with_the_way_to_the_task_only() -> None:
    data = _event("approval")["data"]
    assert data["event"] == "task.created"
    assert data["task"] == 93  # noqa: PLR2004
    assert data["link"] == f"{BASE}/tasks/approvals/93"
    # KE-28: nothing in the notice decides; there is no decision field.
    assert not {"decision", "outcome", "approve", "actions"} & set(data)


def test_a_decided_task_is_task_closed_and_a_reply_is_run_completed() -> None:
    assert _event("closed")["data"]["event"] == "task.closed"
    completed = _event("completed", task=None)["data"]
    assert completed["event"] == "run.completed"
    assert "task" not in completed
    # A message of a step names no event: the receiver shows it as before.
    assert "event" not in _event("step", task=None)["data"]
    assert set(EVENTS) <= set(TEXTS)


def test_the_reply_text_is_sent_in_full_only_within_the_ceiling() -> None:
    row = {**_row("completed", None), "subject": "Bestellung", "body": "B-17 ist angelegt."}
    assert render(row, "full", "de", BASE)[:2] == ("Bestellung", "B-17 ist angelegt.")
    title, _, _ = render(row, "pointer", "de", BASE)
    assert title == "Ablauf „order“ ist abgeschlossen"


# -- the listing and the relay (FLO-39-A2) ---------------------------------------------


def test_the_listing_query_names_the_conversation_studio_or_nothing() -> None:
    assert _startable_listing({}) is None
    assert _startable_listing({"startable": "true", "channel": "conversation"}) == "conversation"
    assert _startable_listing({"startable": "true", "channel": "studio"}) == "studio"
    for query in (
        {"startable": "true"},
        {"channel": "conversation"},
        {"channel": "studio"},
        {
            "startable": "false",
            "channel": "conversation",
        },
        {"startable": "true", "channel": "mail"},
    ):
        with pytest.raises(ApiError) as caught:
            _startable_listing(query)
        assert caught.value.code == "FLOW-API-INVALID-REQUEST"


def _relay(path: str) -> tuple[httpx.Response, list[httpx.Request]]:
    seen: list[httpx.Request] = []

    def handle(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={"workflows": []})

    async def call() -> httpx.Response:
        async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as inner:
            app = ModuleRelay("https://flow-api:8444", inner).app()
            transport = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(transport=transport, base_url="http://relay") as client:
                return await client.get(path, headers=bearer(ASSISTANT))

    return asyncio.run(call()), seen


def test_the_relay_forwards_the_conversation_listing_and_no_other_list() -> None:
    answer, seen = _relay("/api/v1/workflows?channel=conversation&startable=true")
    assert answer.status_code == 200  # noqa: PLR2004
    assert [str(r.url) for r in seen] == [
        "https://flow-api:8444/api/v1/workflows?channel=conversation&startable=true"
    ]
    assert seen[0].headers["authorization"] == bearer(ASSISTANT)["Authorization"]
    for path in (
        "/api/v1/workflows",
        "/api/v1/workflows?startable=true",
        "/api/v1/workflows?startable=true&channel=conversation&limit=5",
        "/api/v1/workflows?startable=true&channel=conversation&channel=mail",
    ):
        answer, seen = _relay(path)
        assert answer.status_code == 404, path  # noqa: PLR2004
        assert seen == []


def test_the_conversation_channel_names_a_channel() -> None:
    assert wiring.conversation_channel({}) == ""
    assert wiring.conversation_channel({"FLOW_NOTIFY_CONVERSATION_CHANNEL": "assist"}) == "assist"
    for bad in ("tasklist", "Assist", "a b", conversation.REPLY_CHANNEL):
        with pytest.raises(ValueError, match="CONVERSATION_CHANNEL"):
            wiring.conversation_channel({"FLOW_NOTIFY_CONVERSATION_CHANNEL": bad})


def test_the_channel_of_papaia_work_names_a_channel() -> None:
    """ADR 0193."""
    env = {"FLOW_NOTIFY_WORK_CHANNEL": "work"}
    assert wiring.conversation_channel(env, "FLOW_NOTIFY_WORK_CHANNEL") == "work"
    with pytest.raises(ValueError, match="FLOW_NOTIFY_WORK_CHANNEL"):
        wiring.conversation_channel(
            {"FLOW_NOTIFY_WORK_CHANNEL": "tasklist"}, "FLOW_NOTIFY_WORK_CHANNEL"
        )
