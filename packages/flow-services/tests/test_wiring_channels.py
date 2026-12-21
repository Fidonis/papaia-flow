"""Channels of notifications over the API (ADR 0113, ADR 0118): a channel
that leaves the installation, or whose ceiling is above ``internal``, is in
force only after a second person approved it; an external channel never
sends a text above ``internal``.

Needs ``FLOW_TEST_DSN`` (``make test-db``). No mail leaves in these tests.
"""

from __future__ import annotations

import json
import uuid
from pathlib import Path
from typing import Any

import httpx
import pytest
from api_support import FOUR_EYES_MODES, ApiRig, api_rig, auth, classed, follow_four_eyes
from engine_support import dsn, run  # noqa: F401 - fixture
from services_support import rig
from test_notifications import (  # noqa: F401 - fixture
    DELIVERIES,
    DONE,
    Clock,
    Smtp,
    _deliver,
    _in_force,
    _setup,
    _tell,
    evaluator,
    person,
)

from papaia_flow_interpreter.evaluator import Evaluator
from papaia_flow_release.environment import ConnectionBinding, Environment
from papaia_flow_services import wiring
from papaia_flow_services.api import PREFIX

CHANNELS = f"{PREFIX}/notification-channels"
BOUND = {
    "team-mail": ConnectionBinding("team-mail", "mail@1", provider="mail"),
    "files": ConnectionBinding("files", "files@1", provider="files"),
    "ops-hook": ConnectionBinding("ops-hook", "http@1", provider="http"),
}
INSIDE = {"kind": "mail", "connection": "team-mail", "max_data_class": "internal"}
OUTSIDE = {**INSIDE, "external": True}


def _key() -> str:
    return str(uuid.uuid4())


async def _set(r: ApiRig, name: str, body: dict[str, Any], sub: str = "adm") -> httpx.Response:
    return await r.http.post(
        f"{CHANNELS}/{name}", json=body, headers=auth("flow-admin", sub=sub, key=_key())
    )


async def _decide(r: ApiRig, name: str, decision: str, *roles: str, sub: str) -> httpx.Response:
    return await r.http.post(
        f"{CHANNELS}/{name}/decision",
        json={"decision": decision, "reason": "reviewed"},
        headers=auth(*roles, sub=sub, key=_key()),
    )


async def _listed(r: ApiRig) -> dict[str, Any]:
    answer = await r.http.get(CHANNELS, headers=auth("flow-reviewer", sub="rev"))
    assert answer.status_code == 200, answer.text  # noqa: PLR2004
    return {c["name"]: c for c in answer.json()["channels"]}


async def _chain(r: ApiRig) -> list[tuple[str, str]]:
    rows = await r.env.pool.fetch("SELECT body FROM flow_gov.chain ORDER BY seq")
    entries = [json.loads(row["body"]) for row in rows]
    return [(e["action"], e["object"]) for e in entries if e["object_kind"] == "channel"]


def test_a_channel_inside_the_installation_is_in_force_at_once(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with api_rig(dsn, Environment("dev", connections=BOUND)) as r:
            answer = await _set(r, "team", {**INSIDE, "external": False})
            assert answer.status_code == 200, answer.text  # noqa: PLR2004
            assert answer.json()["state"] == "in_force"
            channel = (await _listed(r))["team"]
            assert channel["enabled"] is True
            assert channel["external"] is False
            assert channel["connection"] == "team-mail"
            assert channel["proposal"] is None
            assert ("channel.configured", "team") in await _chain(r)

    run(body())


def test_an_external_channel_waits_for_a_second_person(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with api_rig(dsn, Environment("dev", connections=BOUND)) as r:
            answer = await _set(r, "partner", OUTSIDE)
            assert answer.status_code == 200, answer.text  # noqa: PLR2004
            assert answer.json()["state"] == "proposed"
            listed = (await _listed(r))["partner"]
            # Nothing is delivered through a proposal.
            assert listed["enabled"] is False
            assert listed["proposal"]["external"] is True
            assert listed["proposal"]["proposed_by"] == "P-adm"
            enabled = await r.env.pool.fetchval(
                "SELECT count(*) FROM flow_api.notification_channels WHERE enabled"
            )
            assert enabled == 0
            # The proposer never decides, whatever roles the person holds.
            own = await _decide(r, "partner", "approve", "flow-admin", "flow-reviewer", sub="adm")
            assert (own.status_code, own.json()["code"]) == (
                403,
                "FLOW-NOTIFY-CHANNEL-SAME-PERSON",
            )
            # Without the right to approve providers nobody decides.
            other = await _decide(r, "partner", "approve", "flow-admin", sub="adm2")
            assert other.status_code == 403  # noqa: PLR2004
            done = await _decide(r, "partner", "approve", "flow-reviewer", sub="rev")
            assert done.status_code == 200, done.text  # noqa: PLR2004
            listed = (await _listed(r))["partner"]
            assert (listed["enabled"], listed["external"], listed["proposal"]) == (True, True, None)
            assert listed["approved_by"] == "P-rev"
            again = await _decide(r, "partner", "approve", "flow-reviewer", sub="rev")
            assert (again.status_code, again.json()["code"]) == (
                409,
                "FLOW-NOTIFY-CHANNEL-NOT-PROPOSED",
            )
            actions = [a for a, _ in await _chain(r)]
            assert "channel.proposed" in actions
            assert "channel.decided" in actions

    run(body())


def test_a_change_of_an_external_channel_leaves_the_approved_one_in_force(
    dsn: str,  # noqa: F811
) -> None:
    async def body() -> None:
        async with api_rig(dsn, Environment("dev", connections=BOUND)) as r:
            await _set(r, "partner", OUTSIDE)
            await _decide(r, "partner", "approve", "flow-reviewer", sub="rev")
            # Neither dropping the mark nor raising the ceiling goes without review.
            for change in (
                {**INSIDE, "external": False, "max_data_class": "personal"},
                {**OUTSIDE, "max_data_class": "confidential"},
            ):
                answer = await _set(r, "partner", change)
                assert answer.json()["state"] == "proposed", answer.text
                listed = (await _listed(r))["partner"]
                assert (listed["external"], listed["max_data_class"]) == (True, "internal")
            rejected = await _decide(r, "partner", "reject", "flow-reviewer", sub="rev")
            assert rejected.status_code == 200, rejected.text  # noqa: PLR2004
            listed = (await _listed(r))["partner"]
            assert (listed["max_data_class"], listed["proposal"]) == ("internal", None)
            # A channel that was external stays one until a second person agreed.
            answer = await _set(r, "partner", {**INSIDE, "external": False})
            assert answer.json()["state"] == "proposed"
            # Turning a channel off reduces what leaves: at once, by one person.
            off = await r.http.post(
                f"{CHANNELS}/partner/disable",
                json={"reason": "incident"},
                headers=auth("flow-admin", sub="adm", key=_key()),
            )
            assert off.status_code == 200, off.text  # noqa: PLR2004
            assert (await _listed(r))["partner"]["enabled"] is False

    run(body())


def test_a_webhook_channel_takes_a_connection_of_the_http_provider_and_a_second_person(
    dsn: str,  # noqa: F811
) -> None:
    """The channel kind of ADR 0119 is proposed and approved like mail."""

    async def body() -> None:
        async with api_rig(dsn, Environment("dev", connections=BOUND)) as r:
            hook = {"kind": "webhook", "connection": "ops-hook"}
            wrong = await _set(r, "ops", {**hook, "connection": "team-mail"})
            assert wrong.status_code == 400, wrong.text  # noqa: PLR2004
            # Nothing said about `external`: the channel counts as leaving.
            answer = await _set(r, "ops", hook)
            assert answer.status_code == 200, answer.text  # noqa: PLR2004
            assert answer.json()["state"] == "proposed"
            assert (await _listed(r))["ops"]["enabled"] is False
            same = await _decide(r, "ops", "approve", "flow-reviewer", sub="adm")
            assert same.json()["code"] == "FLOW-NOTIFY-CHANNEL-SAME-PERSON"
            done = await _decide(r, "ops", "approve", "flow-reviewer", sub="rev")
            assert done.status_code == 200, done.text  # noqa: PLR2004
            channel = (await _listed(r))["ops"]
            assert (channel["kind"], channel["enabled"]) == ("webhook", True)
            # A start of flow-control that names no webhook connection turns
            # off the channel the environment set, not an approved one.
            env = {"FLOW_NOTIFY_WEBHOOK_CONNECTION": "ops-hook", "FLOW_NOTIFY_WEBHOOK_NAME": "env"}
            await wiring.notification_outbox(env, r.env.pool)
            await wiring.notification_outbox({"FLOW_NOTIFY_WEBHOOK_NAME": "env"}, r.env.pool)
            listed = await _listed(r)
            assert (listed["ops"]["enabled"], listed["env"]["enabled"]) == (True, False)

    run(body())


def test_a_channel_needs_an_approved_mail_connection_and_the_right_to_configure(
    dsn: str,  # noqa: F811
) -> None:
    async def body() -> None:
        async with api_rig(dsn, Environment("dev", connections=BOUND)) as r:
            for bad in (
                {**INSIDE, "connection": "unknown"},
                {**INSIDE, "connection": "files"},
                {**INSIDE, "max_data_class": "nonsense"},
                {**INSIDE, "kind": "pager"},
            ):
                answer = await _set(r, "team", bad)
                assert (answer.status_code, answer.json()["code"]) == (
                    400,
                    "FLOW-NOTIFY-CHANNEL-INVALID",
                ), bad
            answer = await _set(r, "tasklist", INSIDE)
            assert answer.status_code == 400  # noqa: PLR2004
            for role in ("flow-author", "flow-operator", "flow-reviewer"):
                refused = await r.http.post(
                    f"{CHANNELS}/team", json=INSIDE, headers=auth(role, sub="x", key=_key())
                )
                assert refused.status_code == 403, role  # noqa: PLR2004
            assert await _listed(r) == {}

    run(body())


@pytest.mark.parametrize(
    ("external", "ceiling", "mode"),
    [
        (True, "confidential", "pointer"),
        (False, "confidential", "full"),
        (True, "internal", "pointer"),
    ],
)
def test_an_external_channel_never_sends_a_text_above_internal(  # noqa: PLR0913, PLR0917
    dsn: str,  # noqa: F811
    tmp_path: Path,
    evaluator: Evaluator,  # noqa: F811
    external: bool,
    ceiling: str,
    mode: str,
) -> None:
    async def body() -> None:
        async with rig(dsn, tmp_path, evaluator, connections=_in_force) as r:
            smtp, clock = Smtp(), Clock()
            notifications = await _setup(r, smtp, clock)
            await notifications.configure_channel(
                "mail",
                kind="mail",
                connection="notify-mail",
                max_data_class=ceiling,
                external=external,
            )
            await person(r.env.pool, "P-anna", mail_to="anna@example.org")
            run_id = await r.start(classed(_tell(), "personal"))
            worker = await r.worker(notifications=True)
            assert await r.until(worker, run_id, DONE) == "succeeded"
            await _deliver(worker, clock, rounds=1)
            modes = {d["channel"]: d["mode"] for d in await r.env.pool.fetch(DELIVERIES)}
            assert modes == {"mail": mode, "tasklist": "full"}
            ((_, subject, text),) = smtp.sent
            assert ("Huber" in subject + text) is (mode == "full")

    run(body())


@pytest.mark.parametrize("mode", FOUR_EYES_MODES)
def test_the_proposer_decides_an_external_channel_only_with_four_eyes_off(
    dsn: str,  # noqa: F811
    mode: str,
) -> None:
    """ADR 0205: the notification channel follows the four-eyes setting."""

    async def body() -> None:
        async with api_rig(dsn, Environment("dev", connections=BOUND)) as r:
            await follow_four_eyes(r, mode)
            assert (await _set(r, "partner", OUTSIDE)).json()["state"] == "proposed"
            own = await _decide(r, "partner", "approve", "flow-admin", "flow-reviewer", sub="adm")
            if mode != "off":
                assert (own.status_code, own.json()["code"]) == (
                    403,
                    "FLOW-NOTIFY-CHANNEL-SAME-PERSON",
                ), own.text
                return
            assert own.status_code == 200, own.text  # noqa: PLR2004
            listed = (await _listed(r))["partner"]
            assert (listed["enabled"], listed["approved_by"]) == (True, "P-adm")
            rows = await r.env.pool.fetch("SELECT body FROM flow_gov.chain ORDER BY seq")
            decided = [
                json.loads(row["body"])
                for row in rows
                if json.loads(row["body"])["action"] == "channel.decided"
            ]
            assert decided[-1]["detail"]["selbstfreigabe"] is True

    run(body())
