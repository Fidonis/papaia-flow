"""A notification channel with an internal target (FA-39; ADR 0120): the
assistant module of the same installation as the receiver.

Needs ``FLOW_TEST_DSN`` (``make test-db``). Checked against stand-ins: the
receiving side is a function of the test that behaves like the endpoint of
the assistant module (it checks the signature and answers 200, 404, 503 or
401); the shipped provider ``http`` runs over mTLS and the worker protocol;
the secret reference is handed out and redeemed by functions of the test.
"""

from __future__ import annotations

import base64
import json
import time
import uuid
from pathlib import Path
from typing import Any

import httpx
import pytest
from api_support import ApiRig, api_rig, auth, reset_access, reset_api
from engine_support import dsn, run  # noqa: F401
from services_support import Rig, rig
from test_cli import aflow, bridge
from test_notification_quiet import _send, _told
from test_notifications import BASE, Clock, _tell, evaluator, person  # noqa: F401

from papaia_flow_contract import signing
from papaia_flow_contract.metrics import Registry
from papaia_flow_interpreter.evaluator import Evaluator
from papaia_flow_providers import http_provider
from papaia_flow_providers.internal_target import InternalTargets
from papaia_flow_release.environment import ConnectionBinding, Environment
from papaia_flow_services import channels, security_profile, wiring
from papaia_flow_services.api import PREFIX
from papaia_flow_services.notifications import BACKOFF_MAX_S, MAX_ATTEMPTS, Notifications
from papaia_flow_services.ops_metrics import ControlMetrics
from papaia_flow_services.problems import ApiError

SECRET = b"s" * 32
TARGET = "https://assist-api:8443/hooks/flow"
CLEAR = "http://assist-api:8080/hooks/flow"
PUBLIC = "https://assist.example.com/hooks/flow"
CHANNELS = f"{PREFIX}/notification-channels"
BOUND = {
    "notify-chat": ConnectionBinding("notify-chat", "http@1", provider="http"),
    "team-mail": ConnectionBinding("team-mail", "mail@1", provider="mail"),
}
HOOK = {"kind": "webhook", "connection": "notify-chat", "external": False}


class Assistant:
    """Stand-in of the endpoint of the assistant module: the signature is
    checked first; a person it does not know is 404; under a stop it answers
    503 and shows nothing; a repeated id is 200 and not shown twice."""

    def __init__(self, known: tuple[str, ...] = ("P-anna",), secret: bytes = SECRET) -> None:
        self.known = set(known)
        self.keys = signing.SigningKeys(secrets=(secret,))
        self.stopped = False
        self.limited = False
        self.calls: list[tuple[str, int]] = []
        self.shown: dict[str, dict[str, Any]] = {}

    def __call__(self, request: httpx.Request) -> httpx.Response:
        status = self._status(request)
        self.calls.append((str(request.url), status))
        return httpx.Response(status)

    def _status(self, request: httpx.Request) -> int:  # noqa: PLR0911 - one per answer
        try:
            signed = signing.verify(
                dict(request.headers), request.content, self.keys, now=time.time()
            )
        except signing.SignatureError:
            return 401
        event = json.loads(request.content)
        if event["id"] != signed or event["type"] != "flow.notification":
            return 422
        if self.limited:
            return 429
        if self.stopped:
            return 503
        if event["id"] in self.shown:
            return 200
        if event["data"]["person"] not in self.known:
            return 404
        self.shown[event["id"]] = event["data"]
        return 200


def _key() -> str:
    return str(uuid.uuid4())


async def _set(r: ApiRig, name: str, body: dict[str, Any], sub: str = "adm") -> httpx.Response:
    return await r.http.post(
        f"{CHANNELS}/{name}", json=body, headers=auth("flow-admin", sub=sub, key=_key())
    )


async def _decide(
    r: ApiRig, name: str, *roles: str, sub: str, target: str | None = None
) -> httpx.Response:
    body = {"decision": "approve", "reason": "reviewed"}
    if target is not None:
        body["internal_target"] = target
    return await r.http.post(
        f"{CHANNELS}/{name}/decision", json=body, headers=auth(*roles, sub=sub, key=_key())
    )


async def _listed(r: ApiRig) -> dict[str, Any]:
    answer = await r.http.get(CHANNELS, headers=auth("flow-reviewer", sub="rev"))
    assert answer.status_code == 200, answer.text  # noqa: PLR2004
    return {c["name"]: c for c in answer.json()["channels"]}


def test_an_internal_target_is_in_force_only_when_a_second_person_named_it(
    dsn: str,  # noqa: F811
) -> None:
    async def body() -> None:
        async with api_rig(dsn, Environment("dev", connections=BOUND)) as r:
            # Not external and within the ceiling: without the target it
            # would be in force at once. With it a second person decides.
            answer = await _set(
                r, "assist", {**HOOK, "internal_target": "https://Assist-API:8443/hooks/flow"}
            )
            assert answer.status_code == 200, answer.text  # noqa: PLR2004
            assert answer.json()["state"] == "proposed"
            listed = (await _listed(r))["assist"]
            assert listed["enabled"] is False
            assert listed["internal_target"] is None
            # The view shows the address in its one spelling.
            assert listed["proposal"]["internal_target"] == TARGET
            # The proposer never approves.
            own = await _decide(
                r, "assist", "flow-admin", "flow-reviewer", sub="adm", target=TARGET
            )
            assert (own.status_code, own.json()["code"]) == (
                403,
                "FLOW-NOTIFY-CHANNEL-SAME-PERSON",
            )
            # An approval that does not name the address, or names another, decides nothing.
            for named in (None, "https://assist-api:8443/hooks/other", CLEAR):
                blind = await _decide(r, "assist", "flow-reviewer", sub="rev", target=named)
                assert (blind.status_code, blind.json()["code"]) == (
                    409,
                    "FLOW-NOTIFY-CHANNEL-TARGET-CHANGED",
                ), named
            assert (await _listed(r))["assist"]["enabled"] is False
            done = await _decide(r, "assist", "flow-reviewer", sub="rev", target=TARGET)
            assert done.status_code == 200, done.text  # noqa: PLR2004
            listed = (await _listed(r))["assist"]
            assert (listed["enabled"], listed["internal_target"], listed["proposal"]) == (
                True,
                TARGET,
                None,
            )
            assert listed["approved_by"] == "P-rev"

            # A changed address is a new proposal; the approved one stays in force.
            moved = "https://assist-api:8443/hooks/elsewhere"
            answer = await _set(r, "assist", {**HOOK, "internal_target": moved}, sub="adm2")
            assert answer.json()["state"] == "proposed"
            listed = (await _listed(r))["assist"]
            assert listed["internal_target"] == TARGET
            assert listed["proposal"]["internal_target"] == moved
            # So is leaving the internal target: nothing changes on one word.
            answer = await _set(r, "assist", HOOK, sub="adm2")
            assert answer.json()["state"] == "proposed"
            assert (await _listed(r))["assist"]["internal_target"] == TARGET

            rows = await r.env.pool.fetch("SELECT body FROM flow_gov.chain ORDER BY seq")
            entries = [json.loads(row["body"]) for row in rows]
            decided = [e for e in entries if e["action"] == "channel.decided"]
            assert decided[-1]["detail"]["internal_target"] == TARGET
            proposed = [e for e in entries if e["action"] == "channel.proposed"]
            assert proposed[0]["detail"]["internal_target"] == TARGET

    run(body())


def test_what_is_no_internal_target_of_a_webhook_channel_is_refused(
    dsn: str,  # noqa: F811
) -> None:
    async def body() -> None:
        async with api_rig(dsn, Environment("dev", connections=BOUND)) as r:
            wrong: list[dict[str, Any]] = [
                {**HOOK, "internal_target": "assist-api"},
                {**HOOK, "internal_target": "https://assist-api:8443/hooks/flow?token=1"},
                {**HOOK, "internal_target": "https://u:p@assist-api:8443/hooks/flow"},
                {**HOOK, "internal_target": "https://127.0.0.1:8443/hooks/flow"},
                {**HOOK, "internal_target": 7},
                # Only a signed event has an internal target.
                {"kind": "mail", "connection": "team-mail", "internal_target": TARGET},
                # Inside the installation is not outside it.
                {**HOOK, "external": True, "internal_target": TARGET},
            ]
            for channel in wrong:
                answer = await _set(r, "assist", channel)
                assert (answer.status_code, answer.json()["code"]) == (
                    400,
                    "FLOW-NOTIFY-CHANNEL-INVALID",
                ), channel
            assert await _listed(r) == {}
            # A decision that names a target for a channel without one is refused too.
            assert (await _set(r, "partner", {**HOOK, "external": True})).json()["state"] == (
                "proposed"
            )
            odd = await _decide(r, "partner", "flow-reviewer", sub="rev", target=TARGET)
            assert (odd.status_code, odd.json()["code"]) == (
                409,
                "FLOW-NOTIFY-CHANNEL-TARGET-CHANGED",
            )

    run(body())


def test_clear_text_is_named_by_the_address_and_refused_under_kritis() -> None:
    standard = channels.spec_of({**HOOK, "internal_target": CLEAR}, BOUND)
    assert standard.internal_target == CLEAR
    assert standard.reviewed is True
    with pytest.raises(ApiError) as refused:
        channels.spec_of({**HOOK, "internal_target": CLEAR}, BOUND, strict=True)
    assert refused.value.code == "FLOW-NOTIFY-CHANNEL-INVALID"
    assert channels.spec_of({**HOOK, "internal_target": TARGET}, BOUND, strict=True).reviewed


# -- delivery -------------------------------------------------------------------------


class Refs:
    async def issue(self, **binding: Any) -> str:
        return f"ref-{binding['connection']}"


async def _redeem(reference: str) -> dict[str, str]:
    assert reference == "ref-notify-chat"
    return {"signing_secret": base64.b64encode(SECRET).decode()}


async def _in_force() -> dict[str, ConnectionBinding]:
    return dict(BOUND)


async def _settings(_name: str) -> dict[str, Any]:
    return {"base_url": PUBLIC}


async def _setup(  # noqa: PLR0913 - the parts of one installation
    r: Rig,
    inside: Assistant,
    outside: Assistant,
    clock: Clock,
    *,
    target: str | None = TARGET,
    listed: tuple[str, ...] = (TARGET,),
) -> Notifications:
    await reset_api(r.env.dsn)
    await reset_access(r.env.dsn)
    notifications = Notifications(r.env.pool, base_url=BASE, clock=clock)
    r.protocol.notifications = notifications
    r.protocol.notification_pools = wiring.notification_pools(
        {"FLOW_NOTIFY_WORKER_POOLS": "default"}
    )
    r.protocol.connection_config = _settings
    r.protocol.secret_refs = Refs()  # type: ignore[assignment]
    app = http_provider.create_app(
        httpx.MockTransport(outside),
        redeem=_redeem,
        internal=InternalTargets(frozenset(listed)),
        internal_transport=httpx.MockTransport(inside),
    )
    url = await r.provider("http", app)
    await r.registry.register(http_provider.MANIFEST, endpoint=url, trust="platform")
    registry = channels.Channels(r.env.pool)
    body: dict[str, Any] = dict(HOOK)
    if target is not None:
        body["internal_target"] = target
    spec = channels.spec_of(body, BOUND)
    state = await registry.configure("assist", spec, actor="P-adm")
    if target is not None:
        assert state["state"] == "proposed"
        await registry.decide(
            "assist", approve=True, actor="P-rev", reason="reviewed", internal_target=target
        )
    return notifications


async def _chat(r: Rig) -> list[tuple[Any, ...]]:
    rows = await r.env.pool.fetch(
        "SELECT state, attempts, error FROM flow_api.notification_deliveries"
        " WHERE channel = 'assist' ORDER BY id"
    )
    return [tuple(row) for row in rows]


def test_the_approved_internal_target_is_reached_and_a_repeat_is_not_shown_twice(
    dsn: str,  # noqa: F811
    tmp_path: Path,
    evaluator: Evaluator,  # noqa: F811
) -> None:
    async def body() -> None:
        async with rig(dsn, tmp_path, evaluator, connections=_in_force) as r:
            inside, outside, clock = Assistant(), Assistant(), Clock()
            notifications = await _setup(r, inside, outside, clock)
            # The person id is the id of the identity provider as Flow holds
            # it; the external id of the directory is never sent.
            await r.env.pool.execute(
                "INSERT INTO flow_directory.persons (person_id, external_id, user_name, active,"
                " source) VALUES ('P-anna', 'scim-0001', 'anna', true, 'scim')"
            )
            worker = await r.worker(notifications=True)
            await _told(r, worker, _tell("  urgency: action\n"))
            await _send(worker)
            assert inside.calls == [(TARGET, 200)]
            assert outside.calls == []
            (shown,) = inside.shown.values()
            assert shown["person"] == "P-anna"
            assert shown["title"] == "Offer 4711"
            assert await _chat(r) == [("sent", 1, None)]
            assert "scim-0001" not in json.dumps(shown)
            # The channel the installation names at its start never keeps an
            # internal target: that comes from an approval only.
            await notifications.configure_channel(
                "assist", kind="webhook", connection="notify-chat", external=False
            )
            target = await r.env.pool.fetchval(
                "SELECT internal_target FROM flow_api.notification_channels WHERE name = 'assist'"
            )
            assert target is None
            assert (await notifications.mine("P-anna"))[0]["failed_channels"] == []

    run(body())


def test_without_the_approval_or_with_another_address_nothing_goes_inside(
    dsn: str,  # noqa: F811
    tmp_path: Path,
    evaluator: Evaluator,  # noqa: F811
) -> None:
    async def body() -> None:
        async with rig(dsn, tmp_path, evaluator, connections=_in_force) as r:
            inside, outside, clock = Assistant(), Assistant(), Clock()
            # A channel without an internal target: the event goes to the
            # address of the connection, by the rule of the provider.
            notifications = await _setup(r, inside, outside, clock, target=None)
            await person(r.env.pool, "P-anna")
            worker = await r.worker(notifications=True)
            await _told(r, worker, _tell())
            await _send(worker)
            assert outside.calls == [(PUBLIC, 200)]
            assert inside.calls == []
            # A proposal changes nothing about where the channel in force sends.
            registry = channels.Channels(r.env.pool)
            spec = channels.spec_of({**HOOK, "internal_target": TARGET}, BOUND)
            assert (await registry.configure("assist", spec, actor="P-adm"))["state"] == "proposed"
            await _told(r, worker, _tell())
            await _send(worker)
            assert [c[0] for c in outside.calls] == [PUBLIC, PUBLIC]
            assert inside.calls == []
            # An address in the row that the provider does not list is not
            # called: the approval alone opens nothing.
            await r.env.pool.execute(
                "UPDATE flow_api.notification_channels SET internal_target ="
                " 'https://assist-core:8443/internal' WHERE name = 'assist'"
            )
            await _told(r, worker, _tell())
            await _send(worker)
            assert inside.calls == []
            assert len(outside.calls) == 2  # noqa: PLR2004
            assert (await _chat(r))[-1] == ("failed", 1, "forbidden")
            assert (await notifications.mine("P-anna"))[0]["failed_channels"] == ["assist"]

    run(body())


def test_an_unknown_person_fails_for_good_and_the_task_list_keeps_the_message(
    dsn: str,  # noqa: F811
    tmp_path: Path,
    evaluator: Evaluator,  # noqa: F811
) -> None:
    async def body() -> None:
        async with rig(dsn, tmp_path, evaluator, connections=_in_force) as r:
            inside, outside, clock = Assistant(known=()), Assistant(), Clock()
            notifications = await _setup(r, inside, outside, clock)
            await person(r.env.pool, "P-anna")
            worker = await r.worker(notifications=True)
            await _told(r, worker, _tell())
            for _ in range(3):
                await _send(worker)
                clock.advance(BACKOFF_MAX_S)
            # One call, no retry.
            assert inside.calls == [(TARGET, 404)]
            assert await _chat(r) == [("failed", 1, "not_found")]
            mine = await notifications.mine("P-anna")
            assert [(m["title"], m["failed_channels"]) for m in mine] == [
                ("Offer 4711", ["assist"])
            ]
            rows = await r.env.pool.fetch("SELECT body FROM flow_gov.chain ORDER BY seq")
            failed = [
                json.loads(row["body"])["detail"]
                for row in rows
                if json.loads(row["body"])["action"] == "notification.failed"
            ]
            assert [(f["channel"], f["error"]) for f in failed] == [("assist", "not_found")]
            # Once the person opened the chat an operator sends it again: same id.
            inside.known.add("P-anna")
            listed = await notifications.listing("failed")
            await notifications.redeliver(listed[0]["id"], actor="P-op")
            await _send(worker)
            assert [c[1] for c in inside.calls] == [404, 200]
            assert list(inside.shown) == [f"flow-notification-{listed[0]['id']}"]

    run(body())


def test_a_stop_at_the_receiver_is_retried_with_a_growing_pause_up_to_the_bound(
    dsn: str,  # noqa: F811
    tmp_path: Path,
    evaluator: Evaluator,  # noqa: F811
) -> None:
    async def body() -> None:
        async with rig(dsn, tmp_path, evaluator, connections=_in_force) as r:
            inside, outside, clock = Assistant(), Assistant(), Clock()
            inside.stopped = True
            await _setup(r, inside, outside, clock)
            await person(r.env.pool, "P-anna")
            worker = await r.worker(notifications=True)
            first = await _told(r, worker, _tell())
            await _send(worker)
            assert inside.calls == [(TARGET, 503)]
            assert await _chat(r) == [("pending", 1, "retryable")]
            # Not before the pause is over.
            await _send(worker)
            assert len(inside.calls) == 1
            # The stop is lifted: the next attempt arrives.
            inside.stopped = False
            clock.advance(60)
            await _send(worker)
            assert [c[1] for c in inside.calls] == [503, 200]
            assert await _chat(r) == [("sent", 2, None)]
            assert len(inside.shown) == 1

            # A stop that stays: five attempts, then failed and the operator's.
            inside.stopped = True
            await _told(r, worker, _tell())
            for _ in range(MAX_ATTEMPTS + 2):
                await _send(worker)
                clock.advance(BACKOFF_MAX_S)
            assert [c[1] for c in inside.calls][2:] == [503] * MAX_ATTEMPTS
            assert (await _chat(r))[-1] == ("failed", MAX_ATTEMPTS, "retryable")
            assert first in {m["id"] for m in await Notifications(r.env.pool).mine("P-anna")}

    run(body())


def test_a_refused_signature_fails_for_good_with_a_code_of_its_own(
    dsn: str,  # noqa: F811
    tmp_path: Path,
    evaluator: Evaluator,  # noqa: F811
) -> None:
    async def body() -> None:
        async with rig(dsn, tmp_path, evaluator, connections=_in_force) as r:
            inside, outside, clock = Assistant(secret=b"o" * 32), Assistant(), Clock()
            await _setup(r, inside, outside, clock)
            await person(r.env.pool, "P-anna")
            worker = await r.worker(notifications=True)
            await _told(r, worker, _tell())
            for _ in range(3):
                await _send(worker)
                clock.advance(BACKOFF_MAX_S)
            assert inside.calls == [(TARGET, 401)]
            assert await _chat(r) == [("failed", 1, "signature_refused")]
            # The code has a gauge of its own, so an alert can name it.
            registry = Registry()
            ControlMetrics(r.env.pool, registry)
            assert "flow_notification_signature_refused 1" in await registry.render()

            # Too many requests is not a failure Flow repeats on its own (ADR 0113).
            inside.keys = signing.SigningKeys(secrets=(SECRET,))
            inside.limited = True
            await _told(r, worker, _tell())
            for _ in range(3):
                await _send(worker)
                clock.advance(BACKOFF_MAX_S)
            assert [c[1] for c in inside.calls] == [401, 429]
            assert (await _chat(r))[-1] == ("failed", 1, "rate_limited")

    run(body())


def test_the_command_line_proposes_and_approves_an_internal_target(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with api_rig(dsn, Environment("dev", connections=BOUND)) as r:
            admin = bridge(r, "flow-admin", sub="adm")
            reviewer = bridge(r, "flow-reviewer", sub="rev")
            hook = ("--kind", "webhook", "--connection", "notify-chat")
            _, proposed, _ = await aflow(
                "channel", "set", "assist", *hook, "--internal-target", TARGET, http=admin
            )
            assert proposed == {"name": "assist", "state": "proposed"}
            status, _, err = await aflow(
                "channel", "approve", "assist", "--reason", "reviewed", http=reviewer
            )
            assert (status, "FLOW-NOTIFY-CHANNEL-TARGET-CHANGED" in err) == (1, True)
            _, decided, _ = await aflow(
                "channel",
                "approve",
                "assist",
                "--reason",
                "reviewed",
                "--internal-target",
                TARGET,
                http=reviewer,
            )
            assert decided == {"name": "assist", "state": "in_force"}
            _, listed, _ = await aflow("channel", "list", http=reviewer)
            assert [(c["name"], c["internal_target"]) for c in listed["channels"]] == [
                ("assist", TARGET)
            ]

    run(body())


@pytest.mark.parametrize(
    ("env", "refused"),
    [
        ({"FLOW_HTTP_INTERNAL_TARGETS": CLEAR, "FLOW_HTTP_INTERNAL_CA": "/certs/ca.pem"}, True),
        ({"FLOW_HTTP_INTERNAL_TARGETS": TARGET}, True),
        ({"FLOW_HTTP_INTERNAL_TARGETS": TARGET, "FLOW_HTTP_INTERNAL_CA": "/certs/ca.pem"}, False),
        ({}, False),
    ],
)
def test_the_profile_kritis_refuses_clear_text_and_a_target_without_the_ca(
    env: dict[str, str], refused: bool
) -> None:
    found = [f.variable for f in security_profile.findings(env)]
    assert ("FLOW_HTTP_INTERNAL_TARGETS" in found) is refused
    if refused:
        with pytest.raises(security_profile.ProfileError, match="FLOW_HTTP_INTERNAL_TARGETS"):
            security_profile.enforce({**env, "FLOW_SECURITY_PROFILE": "kritis"})
    # The profile standard starts with each of them.
    assert security_profile.enforce({**env, "FLOW_SECURITY_PROFILE": "standard"}) == "standard"
