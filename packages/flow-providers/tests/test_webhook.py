"""Shipped trigger provider ``webhook`` (AR-51, SE-40, OP-36; A8): no
unauthenticated mode, 202 only after Flow accepted, answers without internals."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import json
from typing import Any

import httpx
import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from papaia_flow_contract import signing
from papaia_flow_providers import webhook
from papaia_flow_sdk import StaleLeaseError
from papaia_flow_sdk.conformance import Target, run_suite

NOW = 1_800_000_000.0
KEY = Ed25519PrivateKey.generate()
SECRET = b"s" * 32
PATH = "shop-orders-7f3a"


def sub(config: dict[str, Any], sid: str = "sub-1") -> dict[str, Any]:
    return {"id": sid, "epoch": 3, "source": "urn:hook:shop", "config": config}


class FakeFlow:
    def __init__(self, subs: list[dict[str, Any]], answer: Any = "accepted") -> None:
        self.subs = subs
        self.answer = answer
        self.delivered: list[tuple[str, int, list[dict[str, Any]]]] = []

    async def subscriptions(self, wait_s: float = 0.0, revision: str | None = None) -> Any:
        return {"revision": "r1", "subscriptions": self.subs}

    async def deliver_all(self, sid: str, epoch: int, events: list[Any], position: Any) -> Any:
        if isinstance(self.answer, BaseException):
            raise self.answer
        self.delivered.append((sid, epoch, events))
        if isinstance(self.answer, dict):
            return [{"id": events[0]["id"], **self.answer}]
        return [{"id": events[0]["id"], "status": self.answer}]


def receiver(flow: FakeFlow, secrets: list[bytes] | None = None) -> webhook.WebhookReceiver:
    async def source(_sub: dict[str, Any]) -> list[bytes]:
        return list(secrets or [])

    r = webhook.WebhookReceiver(flow, secrets=source, clock=lambda: NOW)
    asyncio.run(r.refresh())
    return r


def post(r: webhook.WebhookReceiver, body: bytes, headers: dict[str, str], path: str = PATH) -> Any:
    async def go() -> httpx.Response:
        transport = httpx.ASGITransport(app=r.app())
        async with httpx.AsyncClient(transport=transport, base_url="http://hooks") as http:
            return await http.post(f"/hooks/{path}", content=body, headers=headers)

    return asyncio.run(go())


BODY = json.dumps({"order": 4711, "total": "19.90"}).encode()
JSON = {"content-type": "application/json"}


def standard(body: bytes = BODY, msg_id: str = "msg-1", **kw: Any) -> dict[str, str]:
    return {**JSON, **signing.sign(body, msg_id=msg_id, timestamp=NOW, **kw)}


# -- standard profile ------------------------------------------------------------------


def test_ed25519_delivery_is_accepted_after_flow_took_it() -> None:
    flow = FakeFlow([sub({"path": PATH, "public_keys": [signing.public_key_text(KEY)]})])
    r = receiver(flow)
    answer = post(r, BODY, standard(private_key=KEY))
    assert answer.status_code == 202
    assert answer.json() == {"status": "accepted"}
    ((sid, epoch, (event,)),) = flow.delivered
    assert (sid, epoch) == ("sub-1", 3)
    assert event["id"] == f"{PATH}/msg-1"
    assert event["source"] == "urn:hook:shop"
    assert event["data"]["body"] == {"order": 4711, "total": "19.90"}


def test_hmac_v1_with_a_delivered_secret() -> None:
    flow = FakeFlow([sub({"path": PATH})])
    assert post(receiver(flow, [SECRET]), BODY, standard(secret=SECRET)).status_code == 202


@pytest.mark.parametrize(
    "headers",
    [
        JSON,  # unsigned: there is no unauthenticated mode
        {**standard(private_key=Ed25519PrivateKey.generate())},  # foreign key
        {**standard(private_key=KEY), "webhook-timestamp": str(int(NOW - 301))},  # too old
    ],
)
def test_bad_signatures_get_401_without_internals(headers: dict[str, str]) -> None:
    flow = FakeFlow([sub({"path": PATH, "public_keys": [signing.public_key_text(KEY)]})])
    answer = post(receiver(flow), BODY, headers)
    assert answer.status_code == 401
    assert answer.json() == {"status": "unauthorized"}
    assert flow.delivered == []


def test_changed_body_is_refused() -> None:
    flow = FakeFlow([sub({"path": PATH, "public_keys": [signing.public_key_text(KEY)]})])
    headers = standard(private_key=KEY)
    assert post(receiver(flow), BODY + b" ", headers).status_code == 401


# -- custom hmac profile --------------------------------------------------------------

SHOP = {
    "path": PATH,
    "profile": "hmac",
    "header": "X-Shop-Signature",
    "algorithm": "sha256",
    "encoding": "hex",
    "prefix": "sha256=",
    "id_header": "X-Shop-Delivery",
    "headers": ["X-Shop-Event"],
}


def shop_headers(body: bytes = BODY, secret: bytes = SECRET) -> dict[str, str]:
    mac = hmac.new(secret, body, hashlib.sha256).hexdigest()
    return {
        **JSON,
        "x-shop-signature": "sha256=" + mac,
        "x-shop-delivery": "d-42",
        "x-shop-event": "order.created",
        "x-other": "dropped",
    }


def test_custom_hmac_profile_keeps_only_listed_headers() -> None:
    flow = FakeFlow([sub(SHOP)])
    assert post(receiver(flow, [SECRET]), BODY, shop_headers()).status_code == 202
    event = flow.delivered[0][2][0]
    assert event["id"] == f"{PATH}/d-42"
    assert event["data"]["headers"] == {"x-shop-event": "order.created"}


def test_custom_hmac_wrong_secret_and_base64() -> None:
    flow = FakeFlow([sub(SHOP)])
    r = receiver(flow, [SECRET])
    assert post(r, BODY, shop_headers(secret=b"x" * 32)).status_code == 401
    b64 = {**SHOP, "encoding": "base64", "prefix": "", "id_header": ""}
    flow2 = FakeFlow([sub(b64)])
    mac = base64.b64encode(hmac.new(SECRET, BODY, hashlib.sha256).digest()).decode()
    ok = post(receiver(flow2, [SECRET]), BODY, {**JSON, "x-shop-signature": mac})
    assert ok.status_code == 202
    # Without an id header the id is the digest of the body.
    assert flow2.delivered[0][2][0]["id"].startswith(f"{PATH}/sha256:")


def test_custom_hmac_timestamp_window() -> None:
    flow = FakeFlow([sub({**SHOP, "timestamp_header": "X-Shop-Time"})])
    r = receiver(flow, [SECRET])
    assert post(r, BODY, {**shop_headers(), "x-shop-time": str(int(NOW))}).status_code == 202
    old = {**shop_headers(), "x-shop-time": str(int(NOW - 400))}
    assert post(r, BODY, old).status_code == 401


# -- hooks from subscriptions ----------------------------------------------------------


@pytest.mark.parametrize(
    ("config", "secrets", "match"),
    [
        ({"path": PATH}, [], "public keys or a delivered secret"),
        ({**SHOP}, [], "delivered secret"),
        ({**SHOP}, [b"short"], "at least 32"),
        ({"path": "short"}, [SECRET], "path"),
        ({"path": "UPPER-case-x"}, [SECRET], "path"),
        ({"path": PATH, "profile": "token"}, [SECRET], "unknown profile"),
        ({"path": PATH, "public_keys": ["bad"]}, [], "ed25519"),
    ],
)
def test_hooks_that_cannot_be_verified_are_not_served(
    config: dict[str, Any], secrets: list[bytes], match: str
) -> None:
    flow = FakeFlow([sub(config)])
    r = receiver(flow, secrets)
    assert r.hooks == {}
    assert match in r.errors["sub-1"]


def test_without_a_secret_source_hmac_hooks_are_refused() -> None:
    r = webhook.WebhookReceiver(FakeFlow([sub(SHOP)]))
    asyncio.run(r.refresh())
    assert r.hooks == {}
    assert "delivered secret" in r.errors["sub-1"]


def test_a_path_used_twice_serves_neither() -> None:
    keys = {"public_keys": [signing.public_key_text(KEY)]}
    flow = FakeFlow([sub({"path": PATH, **keys}, "a"), sub({"path": PATH, **keys}, "b")])
    r = receiver(flow)
    assert r.hooks == {}
    assert set(r.errors) == {"a", "b"}


# -- answers --------------------------------------------------------------------------


def _ready(answer: Any = "accepted") -> tuple[FakeFlow, webhook.WebhookReceiver]:
    flow = FakeFlow([sub({"path": PATH, "public_keys": [signing.public_key_text(KEY)]})], answer)
    return flow, receiver(flow)


def test_no_202_while_flow_cannot_take_the_event() -> None:
    for answer in (httpx.ConnectError("down"), TimeoutError(), {"status": "rejected"}):
        _, r = _ready(answer)
        resp = post(r, BODY, standard(private_key=KEY))
        assert resp.status_code == 503
        assert resp.headers["retry-after"] == "30"


def test_stale_lease_drops_the_hook() -> None:
    _, r = _ready(StaleLeaseError("sub-1"))
    assert post(r, BODY, standard(private_key=KEY)).status_code == 503
    assert r.hooks == {}


def test_repeated_delivery_is_accepted_again() -> None:
    _, r = _ready("duplicate")
    assert post(r, BODY, standard(private_key=KEY)).status_code == 202


def test_limits_and_media_types() -> None:
    flow, r = _ready()
    big = b'{"a": "' + b"x" * webhook.BODY_LIMIT_BYTES + b'"}'
    assert post(r, big, standard(big, private_key=KEY)).status_code == 413
    xml = {**standard(b"<a/>", private_key=KEY), "content-type": "application/xml"}
    assert post(r, b"<a/>", xml).status_code == 415
    assert post(r, b"{", standard(b"{", private_key=KEY)).status_code == 400
    text = {**standard(b"a=1", private_key=KEY), "content-type": "text/plain"}
    assert post(r, b"a=1", text).status_code == 202
    assert post(r, BODY, standard(private_key=KEY), path="unknown-hook-1").status_code == 404
    _, r2 = _ready({"status": "rejected", "reason": "too_large"})
    assert post(r2, BODY, standard(private_key=KEY)).status_code == 413
    assert len(flow.delivered) == 1


def _hook(**config: Any) -> tuple[FakeFlow, webhook.WebhookReceiver]:
    flow = FakeFlow([sub({"path": PATH, "public_keys": [signing.public_key_text(KEY)], **config})])
    return flow, receiver(flow)


def test_only_named_query_parameters_reach_the_event() -> None:
    flow, r = _hook(query=["order", "tag"])
    url = f"{PATH}?order=4711&tag=a&tag=b&token=secret&empty="
    assert post(r, BODY, standard(private_key=KEY), path=url).status_code == 202
    ((_, _, (event,)),) = flow.delivered
    assert event["data"]["query"] == {"order": "4711", "tag": ["a", "b"]}
    # Without a list no parameter is kept, not even an empty object.
    flow, r = _hook()
    assert post(r, BODY, standard(private_key=KEY), path=f"{PATH}?token=x").status_code == 202
    assert "query" not in flow.delivered[0][2][0]["data"]


def test_a_form_post_carries_its_fields() -> None:
    flow, r = _hook()
    body = b"name=M%C3%BCller&item=1&item=2&note="
    headers = {
        **standard(body, private_key=KEY),
        "content-type": "application/x-www-form-urlencoded; charset=utf-8",
    }
    assert post(r, body, headers).status_code == 202
    data = flow.delivered[0][2][0]["data"]
    assert data["form"] == {"name": "Müller", "item": ["1", "2"], "note": ""}
    assert data["body"] == body.decode()


def test_unreadable_fields_are_refused() -> None:
    flow, r = _hook(query=["a"])
    bad = b"name=%FF"
    form = {**standard(bad, private_key=KEY), "content-type": "application/x-www-form-urlencoded"}
    assert post(r, bad, form).status_code == 400
    many = "&".join(f"f{i}=x" for i in range(webhook.FORM_FIELDS_MAX + 1)).encode()
    form = {**standard(many, private_key=KEY), "content-type": "application/x-www-form-urlencoded"}
    assert post(r, many, form).status_code == 400
    assert post(r, BODY, standard(private_key=KEY), path=f"{PATH}?a=%FF").status_code == 400
    assert flow.delivered == []


@pytest.mark.parametrize("names", [["a b"], ["x"] * 21, "order", [""]])
def test_wrong_query_lists_are_not_served(names: Any) -> None:
    with pytest.raises(webhook.HookError):
        webhook.Hook.from_subscription(
            sub({"path": PATH, "public_keys": [signing.public_key_text(KEY)], "query": names}), []
        )


def test_long_ids_are_hashed() -> None:
    hook = webhook.Hook("s", 1, "src", PATH, "standard")
    assert len(webhook.event_id(hook, "x" * 500)) <= webhook.ID_MAX_CHARS


def test_health_reports_readiness() -> None:
    r = webhook.WebhookReceiver(FakeFlow([]))

    async def go() -> list[str]:
        transport = httpx.ASGITransport(app=r.app())
        async with httpx.AsyncClient(transport=transport, base_url="http://hooks") as http:
            before = (await http.get("/healthz")).json()["status"]
            await r.refresh()
            after = (await http.get("/healthz")).json()["status"]
            return [before, after]

    assert asyncio.run(go()) == ["unavailable", "ok"]


def test_webhook_passes_core() -> None:
    async def go() -> Any:
        transport = httpx.ASGITransport(app=webhook.create_app())
        async with httpx.AsyncClient(transport=transport, base_url="http://provider") as http:
            return await run_suite(http, Target(trigger="receive"), ["core"])

    report = asyncio.run(go())
    assert report.passed, [r for r in report.results if not r.passed]
