"""The notification preference from the core (FL-25, FLO-38, PLT-84; ADR 0153).

Pure tests without a database. ``prefs`` is a stand-in: an
``httpx.MockTransport`` that answers like ``GET /api/v1/preferences/{sub}``
of the core service; no request leaves the test.
"""

from __future__ import annotations

import asyncio
import datetime as dt
import zoneinfo
from typing import Any

import httpx
import pytest

from papaia_flow_services import core_prefs, wiring
from papaia_flow_services.core_prefs import (
    Preference,
    PrefsError,
    PrefsReader,
    QuietHours,
    default,
    parse,
    routes,
)
from papaia_flow_services.notifications import (
    TEXTS,
    Notifications,
    NotifyError,
    core_channels,
    mail_message,
)

BERLIN = zoneinfo.ZoneInfo("Europe/Berlin")
# Tuesday, 24 November 2026, 21:00 in Berlin (UTC+1).
TUESDAY_21 = dt.datetime(2026, 11, 24, 20, 0, tzinfo=dt.UTC)
WEDNESDAY_07 = dt.datetime(2026, 11, 25, 6, 0, tzinfo=dt.UTC)


def _answer(**over: Any) -> dict[str, Any]:
    """Anna's preference of PLT-84-A1 (wording Ä-13)."""
    body: dict[str, Any] = {
        "preferred_channel": "mail",
        "fallback_channel": "chat_window",
        "fallback_after": 10,
        "quiet_hours": {
            "enabled": True,
            "start": "20:00",
            "end": "07:00",
            "days": ["mo", "di", "mi", "do", "fr"],
        },
        "time_zone": "Europe/Berlin",
    }
    body.update(over)
    return body


# -- the answer at the boundary ----------------------------------------------------------


def test_exactly_the_five_fields_are_read() -> None:
    pref = parse(_answer())
    assert pref.preferred == "mail"
    assert pref.fallback == "chat_window"
    assert pref.fallback_after == dt.timedelta(minutes=10)
    assert pref.zone == BERLIN
    assert pref.quiet == QuietHours(dt.time(20), dt.time(7), frozenset(range(5)))


@pytest.mark.parametrize(
    "body",
    [
        _answer(locale="de"),
        {k: v for k, v in _answer().items() if k != "time_zone"},
        _answer(preferred_channel="sms"),
        _answer(fallback_channel="mail"),
        _answer(fallback_after=7),
        _answer(fallback_after=True),
        _answer(fallback_after="10"),
        _answer(time_zone="Mars/Olympus"),
        _answer(time_zone="x" * 65),
        _answer(quiet_hours={"enabled": True, "start": "20:00", "end": "07:00"}),
        _answer(quiet_hours={"enabled": True, "start": "24:00", "end": "07:00", "days": []}),
        _answer(quiet_hours={"enabled": True, "start": "07:00", "end": "07:00", "days": []}),
        _answer(quiet_hours={"enabled": 1, "start": "20:00", "end": "07:00", "days": []}),
        _answer(
            quiet_hours={"enabled": True, "start": "20:00", "end": "07:00", "days": ["mo", "mo"]}
        ),
        _answer(quiet_hours={"enabled": True, "start": "20:00", "end": "07:00", "days": ["xx"]}),
        ["mail"],
    ],
)
def test_an_answer_outside_the_contract_is_refused(body: object) -> None:
    with pytest.raises(PrefsError):
        parse(body)


def test_quiet_hours_switched_off_or_without_days_hold_nothing() -> None:
    off = {"enabled": False, "start": "20:00", "end": "07:00", "days": ["mo"]}
    assert parse(_answer(quiet_hours=off)).quiet is None
    empty = {"enabled": True, "start": "20:00", "end": "07:00", "days": []}
    assert parse(_answer(quiet_hours=empty)).quiet is None
    assert parse(_answer(fallback_channel="none")).fallback is None


# -- quiet hours (FLO-38-A4, PLT-84-A5) --------------------------------------------------


def test_a_task_due_at_21_is_delivered_after_07_in_berlin() -> None:
    pref = parse(_answer())
    assert pref.due(TUESDAY_21, "action") == WEDNESDAY_07
    assert pref.due(TUESDAY_21, "info") == WEDNESDAY_07
    # Outside the quiet hours nothing waits.
    assert pref.due(WEDNESDAY_07, "action") == WEDNESDAY_07


def test_an_urgent_message_passes_the_quiet_hours() -> None:
    assert parse(_answer()).due(TUESDAY_21, "urgent") == TUESDAY_21


def test_the_quiet_period_of_friday_ends_on_saturday_morning() -> None:
    friday_23 = dt.datetime(2026, 11, 27, 22, 0, tzinfo=dt.UTC)
    saturday_07 = dt.datetime(2026, 11, 28, 6, 0, tzinfo=dt.UTC)
    assert parse(_answer()).due(friday_23, "action") == saturday_07
    # Saturday evening is not quiet: no period starts on a Saturday.
    saturday_21 = dt.datetime(2026, 11, 28, 20, 0, tzinfo=dt.UTC)
    assert parse(_answer()).due(saturday_21, "action") == saturday_21


def test_quiet_hours_within_one_day() -> None:
    lunch = {"enabled": True, "start": "12:00", "end": "13:00", "days": ["di"]}
    pref = parse(_answer(quiet_hours=lunch))
    at = dt.datetime(2026, 11, 24, 11, 30, tzinfo=dt.UTC)  # 12:30 in Berlin
    assert pref.due(at, "action") == dt.datetime(2026, 11, 24, 12, 0, tzinfo=dt.UTC)


# -- channel and fallback (FLO-38-A1 to A3) ----------------------------------------------

AVAILABLE = {"mail": "mail", "chat_window": "assistant"}


def test_mail_first_and_the_assistant_after_the_delay() -> None:
    noon = dt.datetime(2026, 11, 24, 11, 0, tzinfo=dt.UTC)
    plan = routes(parse(_answer()), AVAILABLE, noon, "action")
    assert plan.first == core_prefs.Route("mail", noon)
    assert plan.fallback == core_prefs.Route("assistant", noon + dt.timedelta(minutes=10))
    assert plan.reason is None


def test_the_preference_assistant_sends_no_mail_first() -> None:
    noon = dt.datetime(2026, 11, 24, 11, 0, tzinfo=dt.UTC)
    pref = parse(_answer(preferred_channel="chat_window", fallback_channel="none"))
    plan = routes(pref, AVAILABLE, noon, "action")
    assert plan.first == core_prefs.Route("assistant", noon)
    assert plan.fallback is None


def test_the_fallback_waits_for_the_end_of_the_quiet_hours_too() -> None:
    evening = dt.datetime(2026, 11, 24, 18, 55, tzinfo=dt.UTC)  # 19:55 in Berlin
    plan = routes(parse(_answer()), AVAILABLE, evening, "action")
    assert plan.first is not None and plan.first.due == evening
    assert plan.fallback is not None and plan.fallback.due == WEDNESDAY_07


def test_a_preferred_channel_turned_off_hands_over_at_once() -> None:
    noon = dt.datetime(2026, 11, 24, 11, 0, tzinfo=dt.UTC)
    plan = routes(parse(_answer()), {"chat_window": "assistant"}, noon, "action")
    assert plan.first == core_prefs.Route("assistant", noon)
    assert (plan.fallback, plan.reason) == (None, "preferred_unavailable")
    assert routes(parse(_answer()), {}, noon, "action").first is None


def test_without_an_answer_the_defaults_of_a_person_who_never_saved_apply() -> None:
    assert default(assistant=True, zone=BERLIN).preferred == "chat_window"
    pref = default(assistant=False, zone=BERLIN)
    assert (pref.preferred, pref.fallback, pref.quiet) == ("mail", "chat_window", None)
    assert pref.fallback_after == dt.timedelta(minutes=10)


def test_the_channels_of_flow_that_serve_the_channels_of_prefs() -> None:
    outbound = [
        {"name": "assistant", "kind": "webhook"},
        {"name": "mail", "kind": "mail"},
        {"name": "zz-mail", "kind": "mail"},
        {"name": "hook", "kind": "webhook"},
    ]
    assert core_channels(outbound, "assistant") == {"mail": "mail", "chat_window": "assistant"}
    assert core_channels(outbound, "") == {"mail": "mail"}
    assert core_channels(outbound[3:], "assistant") == {}


# -- the mail (PLT-78 in the wording Ä-32, FLO-38-A6) ------------------------------------


def _row(kind: str, **over: Any) -> dict[str, Any]:
    return {
        "id": 812,
        "kind": kind,
        "workflow": "Urlaubsantrag",
        "approval_task": 93,
        "subject": "Offer 4711",
        "body": "Salary sheet of Ms Huber waits.",
    } | over


def test_a_task_mail_follows_the_template_of_the_kit() -> None:
    mail = mail_message(
        _row("approval"),
        "de",
        "https://flow.example.org/tasks/approvals/93",
        installation="Musterfirma",
        notifications_url="https://me.example.org/notifications",
    )
    assert mail["subject"] == "Aufgabe: Freigabe Urlaubsantrag"
    lines = mail["text"].splitlines()
    assert lines[0] == "Aus Flow"
    assert "Öffnen: https://flow.example.org/tasks/approvals/93" in lines
    assert "Musterfirma" in lines
    assert mail["text"].count("https://flow.example.org/") == 1
    assert "https://me.example.org/notifications" in mail["text"]
    assert mail["html"].startswith("<!") or "<html" in mail["html"]


def test_a_mail_carries_no_run_data_even_where_the_channel_may() -> None:
    mail = mail_message(
        _row("step"),
        "en",
        "https://flow.example.org/notifications/812",
        installation="Musterfirma",
        notifications_url="https://me.example.org/notifications",
    )
    assert mail["subject"].startswith("Task: ")
    assert mail["text"].splitlines()[0] == "From Flow"
    for part in (mail["subject"], mail["text"], mail["html"]):
        assert "4711" not in part and "Huber" not in part
    assert TEXTS["step"]["en"][1].format(w="Urlaubsantrag") in mail["text"]


def test_a_long_workflow_name_is_cut_to_the_title_of_the_kit() -> None:
    mail = mail_message(
        _row("approval", workflow="W" * 300),
        "de",
        "https://flow.example.org/tasks/approvals/93",
        installation="Musterfirma",
        notifications_url="https://me.example.org/notifications",
    )
    assert len(mail["subject"].removeprefix("Aufgabe: ")) == 120


# -- the reader --------------------------------------------------------------------------


class Prefs:
    """Stand-in of the core service ``prefs``."""

    def __init__(self, status: int = 200, body: object = None, cache: str = "") -> None:
        self.status = status
        self.body = _answer() if body is None else body
        self.cache = cache
        self.calls: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.calls.append(request)
        headers = {"Cache-Control": self.cache} if self.cache else {}
        return httpx.Response(self.status, json=self.body, headers=headers)


class Ticks:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


async def _token() -> str:
    return "service-token"


def _reader(prefs: Prefs, ticks: Ticks, **kw: Any) -> PrefsReader:
    http = httpx.AsyncClient(transport=httpx.MockTransport(prefs))
    return PrefsReader("http://prefs:8080/", _token, http, clock=ticks, **kw)


def test_the_reader_asks_prefs_with_the_service_token_and_keeps_it_300_s() -> None:
    async def body() -> None:
        prefs, ticks = Prefs(), Ticks()
        reader = _reader(prefs, ticks)
        first = await reader.get("P-anna")
        assert isinstance(first, Preference) and first.preferred == "mail"
        call = prefs.calls[0]
        assert str(call.url) == "http://prefs:8080/api/v1/preferences/P-anna"
        assert call.headers["authorization"] == "Bearer service-token"
        ticks.now += 299
        assert await reader.get("P-anna") == first
        assert len(prefs.calls) == 1
        ticks.now += 2
        await reader.get("P-anna")
        assert len(prefs.calls) == 2

    asyncio.run(body())


def test_a_shorter_max_age_of_prefs_wins() -> None:
    async def body() -> None:
        prefs, ticks = Prefs(cache="private, max-age=5"), Ticks()
        reader = _reader(prefs, ticks, ttl_s=3600)
        await reader.get("P-anna")
        ticks.now += 6
        await reader.get("P-anna")
        assert len(prefs.calls) == 2

    asyncio.run(body())


@pytest.mark.parametrize(
    ("status", "body"), [(403, {"code": "forbidden_or_not_found"}), (200, _answer(extra=1))]
)
def test_a_refusal_or_a_wrong_answer_is_no_preference(status: int, body: object) -> None:
    async def run() -> None:
        reader = _reader(Prefs(status, body), Ticks())
        assert await reader.get("P-anna") is None

    asyncio.run(run())


def test_prefs_down_is_not_asked_again_for_30_s() -> None:
    async def body() -> None:
        prefs, ticks = Prefs(status=503), Ticks()
        reader = _reader(prefs, ticks)
        assert await reader.get("P-anna") is None
        assert await reader.get("P-ben") is None
        assert len(prefs.calls) == 1
        ticks.now += 31
        prefs.status = 200
        assert await reader.get("P-ben") is not None

    asyncio.run(body())


@pytest.mark.parametrize("sub", ["", "../admin", "a/b", "x" * 300, "P anna"])
def test_a_subject_that_is_no_person_id_is_not_asked_for(sub: str) -> None:
    async def body() -> None:
        prefs = Prefs()
        assert await _reader(prefs, Ticks()).get(sub) is None
        assert prefs.calls == []

    asyncio.run(body())


# -- wiring ------------------------------------------------------------------------------


class Tokens:
    async def for_caller(self, *_: Any, **__: Any) -> Any:
        raise AssertionError("not used")

    async def for_service(self, identity: str, audience: str) -> Any:
        raise AssertionError("not used")


def test_without_the_address_of_prefs_flow_reads_no_preference() -> None:
    assert wiring.prefs_reader({}, Tokens()) is None


def test_the_address_of_prefs_needs_a_token_source_and_a_plain_url() -> None:
    reader = wiring.prefs_reader({"FLOW_PREFS_URL": "http://prefs:8080"}, Tokens())
    assert reader is not None and reader.base_url == "http://prefs:8080"
    with pytest.raises(ValueError, match="FLOW_STEP_TOKENS"):
        wiring.prefs_reader({"FLOW_PREFS_URL": "http://prefs:8080"}, None)
    for bad in ("ftp://prefs", "http://user:pw@prefs:8080", "http://prefs:8080/?a=1", "prefs"):
        with pytest.raises(ValueError, match="FLOW_PREFS_URL"):
            wiring.prefs_reader({"FLOW_PREFS_URL": bad}, Tokens())


def test_the_mail_of_the_kit_needs_the_installation_name_and_the_settings_address() -> None:
    assert wiring.mail_template({}) == ("", "")
    env = {
        "FLOW_INSTALLATION_NAME": "Musterfirma",
        "FLOW_ME_NOTIFICATIONS_URL": "https://me.example.org/notifications",
    }
    assert wiring.mail_template(env) == ("Musterfirma", "https://me.example.org/notifications")
    for bad in (
        {"FLOW_INSTALLATION_NAME": "Musterfirma"},
        {**env, "FLOW_ME_NOTIFICATIONS_URL": "http://me.example.org/notifications"},
        {**env, "FLOW_INSTALLATION_NAME": "A\nB"},
    ):
        with pytest.raises(ValueError, match="FLOW_INSTALLATION_NAME"):
            wiring.mail_template(bad)


def test_the_reader_closes_its_client_when_flow_control_stops() -> None:
    async def body() -> None:
        reader = wiring.prefs_reader({"FLOW_PREFS_URL": "http://prefs:8080"}, object())  # type: ignore[arg-type]
        assert reader is not None
        await reader.aclose()
        assert reader.closed

    asyncio.run(body())


@pytest.mark.parametrize(
    "key,value",
    [("channels", ["mail"]), ("mute_info", True), ("quiet_hours", True), ("digest", "daily")],
)
def test_with_the_core_preference_flow_refuses_its_own_channel_choice(
    key: str, value: object
) -> None:
    """FLO-38-A5: refused before anything is read or stored."""
    outbox = Notifications(None, core_preference=True)
    assert outbox.core_decides
    with pytest.raises(NotifyError) as refused:
        asyncio.run(outbox.set_preferences("P-anna", {"locale": "de", key: value}))
    assert refused.value.code == "FLOW-API-INVALID-REQUEST"


def test_with_the_core_preference_flow_shows_only_the_language() -> None:
    outbox = Notifications(None, core_preference=True)
    shown = outbox._shown(None, ["mail"])  # noqa: SLF001 - the shape of the answer
    assert shown == {
        "locale": "de",
        "always": ["action", "urgent"],
        "set_in_core": ["channels", "mute_info", "quiet_hours", "digest"],
    }
    own = Notifications(None)
    assert not own.core_decides
    assert own._shown(None, ["mail"])["channels"] == ["mail"]  # noqa: SLF001
