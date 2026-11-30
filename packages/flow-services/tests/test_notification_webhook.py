"""The channel kind ``webhook``: a notification leaves as a signed event
through the provider ``http`` (FA-39; ADR 0119).

Needs ``FLOW_TEST_DSN`` (``make test-db``). Checked against stand-ins: the
shipped provider ``http`` runs over mTLS and the worker protocol, the
receiving side is a function of the test, and the secret reference of the
call is handed out and redeemed by functions of the test.
"""

from __future__ import annotations

import base64
import json
import time
from pathlib import Path
from typing import Any

import httpx
from api_support import classed, reset_access, reset_api
from engine_support import dsn, run  # noqa: F401
from services_support import Rig, rig
from test_notification_quiet import EVENING, MONDAY, _send, _told
from test_notifications import BASE, Clock, _tell, evaluator, person  # noqa: F401

from papaia_flow_contract import signing
from papaia_flow_interpreter.evaluator import Evaluator
from papaia_flow_providers import http_provider
from papaia_flow_release.environment import ConnectionBinding
from papaia_flow_services import wiring
from papaia_flow_services.notifications import Notifications

SECRET = b"s" * 32


class Receiver:
    """Stand-in of the receiving side (for example the assistant module)."""

    def __init__(self, status: int = 204) -> None:
        self.status = status
        self.requests: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        return httpx.Response(self.status)

    def events(self) -> list[dict[str, Any]]:
        keys = signing.SigningKeys(secrets=(SECRET,))
        out = []
        for request in self.requests:
            signing.verify(dict(request.headers), request.content, keys, now=time.time())
            out.append(json.loads(request.content))
        return out


class Refs:
    """Stand-in of the secret references: one name per call."""

    async def issue(self, **binding: Any) -> str:
        return f"ref-{binding['connection']}"


async def _redeem(reference: str) -> dict[str, str]:
    assert reference == "ref-notify-chat"
    return {"signing_secret": base64.b64encode(SECRET).decode()}


async def _in_force() -> dict[str, ConnectionBinding]:
    return {"notify-chat": ConnectionBinding("notify-chat", "http@1", provider="http")}


async def _settings(_name: str) -> dict[str, Any]:
    return {"base_url": "https://assist.example.com/hooks/flow"}


async def _setup(r: Rig, receiver: Receiver, clock: Clock) -> Notifications:
    await reset_api(r.env.dsn)
    await reset_access(r.env.dsn)
    notifications = Notifications(r.env.pool, base_url=BASE, clock=clock)
    r.protocol.notifications = notifications
    # The pools an installation with the webhook channel names (ADR 0113).
    r.protocol.notification_pools = wiring.notification_pools(
        {"FLOW_NOTIFY_WEBHOOK_CONNECTION": "notify-hook"}
    )
    r.protocol.connection_config = _settings
    r.protocol.secret_refs = Refs()  # type: ignore[assignment]
    app = http_provider.create_app(httpx.MockTransport(receiver), redeem=_redeem)
    url = await r.provider("http", app)
    await r.registry.register(http_provider.MANIFEST, endpoint=url, trust="platform")
    await notifications.configure_channel("chat", kind="webhook", connection="notify-chat")
    return notifications


def test_a_notification_leaves_as_a_signed_event_with_pointer_content_only(
    dsn: str,  # noqa: F811
    tmp_path: Path,
    evaluator: Evaluator,  # noqa: F811
) -> None:
    async def body() -> None:
        async with rig(dsn, tmp_path, evaluator, connections=_in_force) as r:
            receiver, clock = Receiver(), Clock()
            notifications = await _setup(r, receiver, clock)
            # The channel needs no address: the receiver resolves the person.
            await person(r.env.pool, "P-anna")
            worker = await r.worker(notifications=True)
            first = await _told(r, worker, _tell("  urgency: action\n"))
            second = await _told(r, worker, classed(_tell(), "personal"))
            await _send(worker)
            one, two = receiver.events()
            delivery = await r.env.pool.fetchval(
                "SELECT id FROM flow_api.notification_deliveries WHERE channel = 'chat'"
                " AND notification_id = $1",
                first,
            )
            assert one == {
                "specversion": "1.0",
                "id": f"flow-notification-{delivery}",
                "source": f"{BASE}/notifications",
                "type": "flow.notification",
                "time": clock.now.isoformat(),
                "datacontenttype": "application/json",
                "data": {
                    "notification": first,
                    "kind": "step",
                    "person": "P-anna",
                    "title": "Offer 4711",
                    "urgency": "action",
                    "link": f"{BASE}/notifications/{first}",
                },
            }
            # Never the text of the step; above the ceiling not its subject either.
            sent = b"".join(q.content for q in receiver.requests).decode()
            assert "Salary" not in sent
            assert two["data"]["title"] == "Nachricht aus dem Ablauf „probe“"
            assert two["data"]["link"] == f"{BASE}/notifications/{second}"
            rows = await r.env.pool.fetch(
                "SELECT state, mode FROM flow_api.notification_deliveries WHERE channel = 'chat'"
                " ORDER BY id"
            )
            assert [tuple(x) for x in rows] == [("sent", "full"), ("sent", "pointer")]
            assert (await notifications.preferences("P-anna"))["available"] == ["chat"]

    run(body())


def test_a_refused_event_fails_the_delivery_and_quiet_hours_hold_it(
    dsn: str,  # noqa: F811
    tmp_path: Path,
    evaluator: Evaluator,  # noqa: F811
) -> None:
    async def body() -> None:
        async with rig(dsn, tmp_path, evaluator, connections=_in_force) as r:
            receiver, clock = Receiver(status=403), Clock()
            clock.now = EVENING
            notifications = await _setup(r, receiver, clock)
            await person(r.env.pool, "P-anna")
            # The digest is a matter of mail; quiet hours hold every channel.
            await notifications.set_preferences("P-anna", {"quiet_hours": True, "digest": "daily"})
            worker = await r.worker(notifications=True)
            await _told(r, worker, _tell())
            await _send(worker)
            assert receiver.requests == []
            row = await r.env.pool.fetchrow(
                "SELECT state, not_before, digest FROM flow_api.notification_deliveries"
                " WHERE channel = 'chat'"
            )
            assert tuple(row) == ("pending", MONDAY, False)
            clock.now = MONDAY
            await _send(worker)
            assert len(receiver.requests) == 1
            failed = await notifications.listing("failed")
            assert [(f["channel"], f["error"]) for f in failed] == [("chat", "forbidden")]
            assert (await notifications.mine("P-anna"))[0]["failed_channels"] == ["chat"]
            # Sent again by an operator it keeps its id: the receiver can tell a repeat.
            receiver.status = 204
            await notifications.redeliver(failed[0]["id"], actor="P-op")
            await _send(worker)
            ids = [json.loads(q.content)["id"] for q in receiver.requests]
            assert len(ids) == 2
            assert ids[0] == ids[1]

    run(body())
