"""An approved internal target of a signed event (FA-39; ADR 0120).

``http/event@1`` goes to an address inside the installation only when the
call of flow-control names it and the provider's own settings list exactly
that address. Every other use of the provider keeps its rule. The receiving
side is a function of the test.
"""

from __future__ import annotations

import asyncio
import base64
import datetime as dt
import json
import time
from typing import Any

import httpx
import pytest

from papaia_flow_contract import signing
from papaia_flow_providers import http_provider, internal_target
from papaia_flow_providers.internal_target import InternalTargets

SIGNING = base64.b64encode(b"k" * 32).decode()
TARGET = "https://assist-api:8443/hooks/flow"
CLEAR = "http://assist-api:8080/hooks/flow"
CONNECTION = {
    "config": {"base_url": "https://flow.example.org/hooks/flow"},
    "secrets": {"signing_secret": SIGNING},
}
EVENT = {
    "id": "flow-notification-7",
    "type": "flow.notification",
    "source": "https://flow.example.org/notifications",
    "data": {"person": "p-1", "title": "Offer"},
}


def _receiver(seen: list[httpx.Request], answer: httpx.Response | None = None) -> Any:
    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return answer or httpx.Response(200, json={"shown": True})

    return httpx.MockTransport(handler)


def _call(  # noqa: PLR0913 - one call of the provider
    app: Any,
    action: str,
    data: Any,
    *,
    target: str | None = None,
    connection: dict[str, Any] | None = None,
    key: str = "k1",
) -> dict[str, Any]:
    async def go() -> dict[str, Any]:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://p") as http:
            body: dict[str, Any] = {
                "execution_id": "e1",
                "idempotency_key": key,
                "deadline": (dt.datetime.now(dt.UTC) + dt.timedelta(seconds=30)).isoformat(),
                "input": data,
                "connection": connection or CONNECTION,
            }
            if target is not None:
                body["internal_target"] = target
            r = await http.post(
                f"/v1/actions/{action}", json=body, headers={"Idempotency-Key": key}
            )
            return dict(r.json())

    return asyncio.run(go())


def _app(
    outside: list[httpx.Request],
    inside: list[httpx.Request],
    targets: InternalTargets | None,
    answer: httpx.Response | None = None,
) -> Any:
    return http_provider.create_app(
        _receiver(outside),
        internal=targets,
        internal_transport=_receiver(inside, answer),
    )


def test_an_approved_internal_target_is_reached_with_the_same_signature() -> None:
    outside: list[httpx.Request] = []
    inside: list[httpx.Request] = []
    app = _app(outside, inside, InternalTargets(frozenset({TARGET})))
    answer = _call(app, "event", EVENT, target=TARGET)
    assert answer["status"] == "succeeded", answer
    assert outside == []
    (request,) = inside
    assert (request.method, str(request.url)) == ("POST", TARGET)
    keys = signing.SigningKeys(secrets=(b"k" * 32,))
    assert (
        signing.verify(dict(request.headers), request.content, keys, now=time.time())
        == (EVENT["id"])
    )
    assert json.loads(request.content)["id"] == request.headers["webhook-id"]


@pytest.mark.parametrize(
    "named",
    [
        "https://assist-api:8443/hooks/other",
        "https://assist-api:9443/hooks/flow",
        "https://assist-core:8443/hooks/flow",
        "http://assist-api:8443/hooks/flow",
        "https://assist-api:8443/hooks/flow/",
        "https://assist-api:8443/hooks/flow?x=1",
        "https://user@assist-api:8443/hooks/flow",
        "https://assist-api/hooks/flow",
    ],
)
def test_a_target_the_provider_does_not_list_is_refused(named: str) -> None:
    outside: list[httpx.Request] = []
    inside: list[httpx.Request] = []
    app = _app(outside, inside, InternalTargets(frozenset({TARGET})))
    answer = _call(app, "event", EVENT, target=named)
    assert (answer["status"], answer["error"]["class"]) == ("failed", "forbidden")
    assert outside == []
    assert inside == []


def test_without_the_setting_of_the_provider_no_internal_target_is_reached() -> None:
    outside: list[httpx.Request] = []
    inside: list[httpx.Request] = []
    app = _app(outside, inside, None)
    answer = _call(app, "event", EVENT, target=TARGET)
    assert (answer["status"], answer["error"]["class"]) == ("failed", "forbidden")
    assert outside == []
    assert inside == []


def test_the_path_of_an_event_cannot_move_an_internal_target() -> None:
    outside: list[httpx.Request] = []
    inside: list[httpx.Request] = []
    app = _app(outside, inside, InternalTargets(frozenset({TARGET})))
    answer = _call(app, "event", {**EVENT, "path": "admin"}, target=TARGET)
    assert (answer["status"], answer["error"]["class"]) == ("failed", "invalid_input")
    assert inside == []


def test_a_redirect_of_an_internal_target_is_not_followed() -> None:
    inside: list[httpx.Request] = []
    moved = httpx.Response(307, headers={"location": "https://assist-core:8443/internal"})
    app = _app([], inside, InternalTargets(frozenset({TARGET})), moved)
    answer = _call(app, "event", EVENT, target=TARGET)
    assert (answer["status"], answer["error"]["class"]) == ("failed", "permanent")
    assert [str(r.url) for r in inside] == [TARGET]


def test_the_answer_of_an_internal_target_is_read_up_to_the_limit() -> None:
    inside: list[httpx.Request] = []
    long = httpx.Response(200, content=b"x" * (1024 * 1024 + 1))
    app = _app([], inside, InternalTargets(frozenset({TARGET})), long)
    answer = _call(app, "event", EVENT, target=TARGET)
    assert (answer["status"], answer["error"]["class"]) == ("failed", "permanent")


@pytest.mark.parametrize(
    ("status", "error_class"),
    [(404, "not_found"), (503, "retryable"), (401, "auth"), (429, "rate_limited")],
)
def test_the_answers_of_the_receiver_keep_their_classes(status: int, error_class: str) -> None:
    inside: list[httpx.Request] = []
    app = _app([], inside, InternalTargets(frozenset({TARGET})), httpx.Response(status))
    answer = _call(app, "event", EVENT, target=TARGET)
    assert (answer["status"], answer["error"]["class"]) == ("failed", error_class)


def test_clear_text_needs_the_standard_profile_and_never_carries_a_credential() -> None:
    inside: list[httpx.Request] = []
    standard = InternalTargets(frozenset({CLEAR}))
    assert _call(_app([], inside, standard), "event", EVENT, target=CLEAR)["status"] == "succeeded"
    assert [str(r.url) for r in inside] == [CLEAR]
    # A credential of the connection never travels readable.
    bearer = {
        "config": {**CONNECTION["config"], "auth": "bearer"},
        "secrets": {**CONNECTION["secrets"], "token": "t" * 30},
    }
    refused = _call(
        _app([], inside, standard), "event", EVENT, target=CLEAR, connection=bearer, key="k2"
    )
    assert (refused["status"], refused["error"]["class"]) == ("failed", "forbidden")
    assert len(inside) == 1


def test_under_kritis_only_https_with_the_platform_ca() -> None:
    with pytest.raises(ValueError, match="http"):
        InternalTargets.from_env(
            {"FLOW_HTTP_INTERNAL_TARGETS": CLEAR, "FLOW_SECURITY_PROFILE": "kritis"}
        )
    with pytest.raises(ValueError, match="FLOW_HTTP_INTERNAL_CA"):
        InternalTargets.from_env(
            {"FLOW_HTTP_INTERNAL_TARGETS": TARGET, "FLOW_SECURITY_PROFILE": "kritis"}
        )
    # Also when the list was built by hand, the call is refused.
    inside: list[httpx.Request] = []
    strict = InternalTargets(frozenset({CLEAR}), strict=True)
    answer = _call(_app([], inside, strict), "event", EVENT, target=CLEAR)
    assert (answer["status"], answer["error"]["class"]) == ("failed", "forbidden")
    assert inside == []


def test_the_settings_of_the_provider_name_whole_addresses() -> None:
    assert InternalTargets.from_env({}) is None
    listed = InternalTargets.from_env({"FLOW_HTTP_INTERNAL_TARGETS": f"{TARGET}, {CLEAR}"})
    assert listed is not None
    assert listed.targets == frozenset({TARGET, CLEAR})
    for wrong in ("assist-api:8443", "https://assist-api:8443/x?y=1", "ftp://assist-api:21/"):
        with pytest.raises(ValueError, match="FLOW_HTTP_INTERNAL_TARGETS"):
            InternalTargets.from_env({"FLOW_HTTP_INTERNAL_TARGETS": wrong})


@pytest.mark.parametrize(
    ("given", "canonical"),
    [
        ("https://Assist-API/hooks/flow", "https://assist-api:443/hooks/flow"),
        ("http://assist-api/hooks/flow", "http://assist-api:80/hooks/flow"),
        ("https://assist-api:8443", "https://assist-api:8443/"),
        ("https://10.0.3.7:8443/hooks/flow", "https://10.0.3.7:8443/hooks/flow"),
    ],
)
def test_an_address_has_one_spelling(given: str, canonical: str) -> None:
    assert internal_target.canonical(given) == canonical


@pytest.mark.parametrize(
    "wrong",
    [
        "",
        "assist-api",
        "ftp://assist-api/x",
        "https://u:p@assist-api/x",
        "https://assist-api/x?y=1",
        "https://assist-api/x#y",
        "https://assist-api/a/../b",
        "https://assist-api/a b",
        "https://assist-api:0/x",
        "https:///x",
        "https://127.0.0.1/x",
        "https://169.254.169.254/latest",
        "https://localhost/x",
    ],
)
def test_what_is_no_whole_address_is_no_internal_target(wrong: str) -> None:
    with pytest.raises(ValueError):  # noqa: PT011 - any refusal
        internal_target.canonical(wrong)


@pytest.mark.parametrize("action", ["get", "request"])
def test_every_other_action_keeps_the_rule_of_the_provider(action: str) -> None:
    outside: list[httpx.Request] = []
    inside: list[httpx.Request] = []
    app = _app(outside, inside, InternalTargets(frozenset({TARGET})))
    data = {"path": "x"} if action == "get" else {"path": "x", "method": "POST", "json": {}}
    # The call names the target: only a signed event may use it.
    answer = _call(app, action, data, target=TARGET)
    assert answer["status"] == "succeeded", answer
    assert [str(r.url) for r in outside] == ["https://flow.example.org/hooks/flow/x"]
    assert inside == []
    # And an internal name in a connection stays refused for every action.
    internal = {"config": {"base_url": TARGET}, "secrets": CONNECTION["secrets"]}
    for name, payload in (("event", EVENT), (action, data)):
        refused = _call(app, name, payload, connection=internal, key="k-" + name)
        assert (refused["status"], refused["error"]["class"]) == ("failed", "forbidden")
    assert inside == []
