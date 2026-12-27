"""The operating calendar reaches the schedules (FA-37, ADR 0077)."""

from __future__ import annotations

import datetime as dt
import uuid

from api_support import HELLO, api_rig, auth
from engine_support import dsn, run  # noqa: F401 - fixture

from papaia_flow_interpreter.calendar import Calendar
from papaia_flow_services import schedule_calendar

WORKDAYS = HELLO.replace(
    "    - id: start\n      type: manual@1\n",
    "    - id: start\n      type: manual@1\n    - id: morning\n      type: schedule/cron@1\n"
    "      config: {cron: '0 8 * * *', timezone: Europe/Berlin, business_days_only: true}\n",
)


def test_the_calendar_a_schedule_reads() -> None:
    week = {"mon": ["08:00-12:00"], "tue": ["08:00-12:00"], "sat": ["09:00-10:00"]}
    calendar = Calendar.parse(
        {"timezone": "Europe/Berlin", "week": week, "holidays": ["2026-12-25", "2026-12-24"]}
    )
    assert schedule_calendar.subscription_calendar(calendar) == {
        "workdays": [1, 2, 6],
        "holidays": ["2026-12-24", "2026-12-25"],
    }
    default = Calendar.default("Europe/Berlin", [dt.date(2026, 10, 3)])
    assert schedule_calendar.subscription_calendar(default) == {
        "workdays": [1, 2, 3, 4, 5],
        "holidays": ["2026-10-03"],
    }


def test_only_a_schedule_gets_the_calendar_and_flows_wins() -> None:
    calendar = Calendar.default("Europe/Berlin")
    assert schedule_calendar.with_calendar("demo", {"every": 1}, calendar) == {"every": 1}
    written = {"cron": "0 8 * * *", "calendar": {"workdays": [7]}}
    got = schedule_calendar.with_calendar("schedule", written, calendar)
    assert got["calendar"] == {"workdays": [1, 2, 3, 4, 5], "holidays": []}
    assert written["calendar"] == {"workdays": [7]}  # the input is not changed


def test_a_configuration_the_provider_refuses_is_named() -> None:
    assert schedule_calendar.refusal("demo", {}) is None
    assert schedule_calendar.refusal("schedule", {"cron": "0 8 * * *"}) is None
    refused = schedule_calendar.refusal(
        "schedule", {"cron": "0 8 * * *", "business_days_only": True}
    )
    assert refused is not None
    assert "calendar" in refused
    assert schedule_calendar.refusal("schedule", {"cron": "not a cron"}) is not None


def test_activation_writes_the_calendar_and_a_change_follows(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with api_rig(dsn, shipped=("schedule",)) as r:
            first = await r.apply(WORKDAYS)
            assert first["subscriptions"]["active"] == ["hello.morning"]
            config = await r.env.pool.fetchval(
                "SELECT config FROM flow_providers.subscriptions WHERE id = 'hello.morning'"
            )
            assert config["business_days_only"] is True
            assert config["calendar"]["workdays"] == [1, 2, 3, 4, 5]
            week = {"mon": ["08:00-17:00"], "wed": ["08:00-17:00"]}
            answer = await r.http.post(
                "/api/v1/calendars",
                json={
                    "folder": "/demo",
                    "calendar": {
                        "timezone": "Europe/Berlin",
                        "week": week,
                        "holidays": ["2026-12-30"],
                    },
                },
                headers=auth("flow-admin", sub="adm", key=str(uuid.uuid4())),
            )
            assert answer.status_code < 300, answer.text  # noqa: PLR2004
            config = await r.env.pool.fetchval(
                "SELECT config FROM flow_providers.subscriptions WHERE id = 'hello.morning'"
            )
            assert config["calendar"] == {"workdays": [1, 3], "holidays": ["2026-12-30"]}

    run(body())


def test_a_schedule_its_provider_refuses_stops_the_activation(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with api_rig(dsn, shipped=("schedule",)) as r:
            broken = WORKDAYS.replace("0 8 * * *", "0 25 * * *")
            await r.approve(broken)
            answer = await r.http.post(
                "/api/v1/workflows",
                json={"definition": broken, "state": "active"},
                headers=auth("flow-admin", sub="adm", key=str(uuid.uuid4())),
            )
            assert answer.status_code >= 400, answer.text  # noqa: PLR2004
            assert answer.json()["code"] in ("FLOW-API-NOT-RUNNABLE", "FLOW-API-DEFINITION-INVALID")

    run(body())
