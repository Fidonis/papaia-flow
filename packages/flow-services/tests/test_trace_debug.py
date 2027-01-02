"""Debug of the traces of a named workflow: who asks, who releases, when it ends
(TEL-05, TEL-15; ADR 0241). The clock of flow-control is set by the tests.

The tests need ``FLOW_TEST_DSN``.
"""

from __future__ import annotations

import datetime as dt
import json
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest
from api_support import HELLO, ApiRig, api_rig, auth, follow_four_eyes
from engine_support import dsn, run  # noqa: F401 - fixture
from test_subject_requests import configure
from trace_contract_support import CONTENT, Collector, conforming

from papaia_flow_contract import tracing
from papaia_flow_services import four_eyes, platform_halt, trace_debug
from papaia_flow_services.api import PREFIX
from papaia_flow_services.commands import LocalControl
from papaia_flow_services.four_eyes import Setting
from papaia_flow_services.responsibility import Deputies
from papaia_flow_services.trace_modes import (
    INSTALLATION,
    Restored,
    TraceModes,
    after_restore,
    scope_of,
    store,
)

URL = PREFIX + "/workflows/hello/trace-debug"
REASON = "ZEBRA-7731 the step asks twice"
# P-adm saved the first version of the workflow and is its owner.
OWNER: tuple[str, ...] = ("flow-author",)
ADMIN: tuple[str, ...] = ("flow-admin",)


@dataclass
class Debug:
    r: ApiRig
    control: LocalControl
    modes: TraceModes
    moment: dt.datetime = field(default_factory=lambda: dt.datetime.now(dt.UTC))

    def later(self, **delta: float) -> None:
        self.moment += dt.timedelta(**delta)

    async def post(
        self, path: str, body: dict[str, Any], *roles: str, sub: str = "adm", **who: Any
    ) -> Any:
        headers = auth(*(roles or ADMIN), sub=sub, key=str(uuid.uuid4()), **who)
        # As ASCII, so that half a character reaches the API as JSON escapes it.
        raw = json.dumps(body).encode("ascii")
        headers["Content-Type"] = "application/json"
        return await self.r.http.post(URL + path, content=raw, headers=headers)

    async def ask(self, *roles: str, **who: Any) -> Any:
        return await self.post("", {"reason": REASON}, *roles, **who)

    async def approve(self, number: int, *roles: str, **who: Any) -> Any:
        return await self.post(f"/{number}/approval", {}, *roles, **who)

    async def end(self, number: int, released: bool = True, *roles: str, **who: Any) -> Any:
        return await self.post(f"/{number}/end", {"released": released}, *roles, **who)

    async def shown(self, *roles: str, sub: str = "adm", **who: Any) -> Any:
        return (await self.r.http.get(URL, headers=auth(*(roles or ADMIN), sub=sub, **who))).json()

    async def started(self) -> int:
        """Asked for by the administrator, released by another one."""
        number = (await self.ask()).json()["id"]
        done = await self.approve(number, sub="adm2")
        assert done.status_code == 200, done.text
        assert done.json() == {"workflow": "hello", "id": number, "state": "active"}
        return int(number)

    async def latest(self) -> dict[str, Any]:
        found: dict[str, Any] = (await self.shown())["latest"]
        return found

    async def sent(self, run_id: int) -> dict[str, Any] | None:
        """What a span of the run carries when it is sent now."""
        collector = Collector()
        exporter = tracing.OtlpExporter(collector.http, "https://otel:4318", modes=self.modes.of)
        tracer = tracing.Tracer("flow-worker", exporter)
        with tracer.span(tracing.STEP, tracing.TraceContext.new(), run=run_id):
            pass
        await tracer.flush()
        spans = conforming(collector.bodies)
        return spans[0]["attributes"] if spans else None

    async def chain(self) -> list[dict[str, Any]]:
        rows = await self.r.env.rows(
            "SELECT body::text AS body FROM flow_gov.chain"
            " WHERE body::jsonb ->> 'action' LIKE 'trace_debug.%' ORDER BY seq"
        )
        entries = [json.loads(x["body"]) for x in rows]
        assert REASON.split(maxsplit=1)[0] not in str(entries)
        return [e for e in entries if e["detail"].get("phase") != "requested"]


@asynccontextmanager
async def rigged(dsn: str, mode: str = "off") -> AsyncIterator[Debug]:  # noqa: F811
    async with api_rig(dsn) as r:
        r.api.collector = True
        await r.apply(HELLO)
        await follow_four_eyes(r, mode)
        control = r.api.control
        assert isinstance(control, LocalControl)
        out = Debug(r, control, TraceModes(r.env.pool, control.trace_debug))
        control.trace_debug.clock = lambda: out.moment
        yield out


async def erase(d: Debug, person: str, whole: bool) -> None:
    """Erase ``person``: the whole request of a data subject, or debug only."""
    if not whole:
        async with d.r.env.pool.acquire() as con, con.transaction():
            await trace_debug.erase_person(con, person)
        return
    configure(d.r)
    done = await d.r.http.post(
        PREFIX + "/data-subjects/requests",
        json={"kind": "erasure", "person_id": person, "run_ids": [], "reference": "DSAR-41"},
        headers=auth("flow-reviewer", key=str(uuid.uuid4()), sub="dpo"),
    )
    assert done.status_code == 201, done.text


@pytest.fixture(autouse=True)
def notice(monkeypatch: pytest.MonkeyPatch) -> None:
    """As if Flow told everybody who uses the workflow."""
    monkeypatch.setattr(trace_debug, "NOTICE_SHOWN", True)


# --- who releases (TEL-15) --------------------------------------------------


@pytest.mark.parametrize("mode", ["on", "kritis"])
def test_tel_05_tel_15_with_four_eyes_the_own_release_fails(
    dsn: str,  # noqa: F811
    mode: str,
) -> None:
    async def body() -> None:
        async with rigged(dsn, mode) as d:
            asked = await d.ask(*OWNER)
            assert asked.status_code == 201, asked.text
            number = asked.json()["id"]
            shown = await d.shown()
            assert (shown["four_eyes"], shown["may_approve"]) == (True, False)
            own = await d.approve(number)
            assert (own.status_code, own.json()["code"]) == (403, trace_debug.SAME_PERSON)
            assert (await d.latest())["state"] == "open"
            run_id = await d.r.start()
            assert await d.sent(run_id) is None or (await d.sent(run_id))["papaia.mode"] != "debug"  # type: ignore[index]
            other = await d.approve(number, sub="adm2")
            assert other.status_code == 200, other.text
            assert (await d.latest())["self_approved"] is False
            entries = await d.chain()
            assert [(e["action"], e["detail"]["phase"]) for e in entries] == [
                ("trace_debug.requested", "done"),
                ("trace_debug.approved", "failed"),
                ("trace_debug.approved", "done"),
            ]
            assert "selbstfreigabe" not in entries[-1]["detail"]

    run(body())


def test_tel_05_tel_15_without_four_eyes_one_administrator_is_flagged(
    dsn: str,  # noqa: F811
) -> None:
    async def body() -> None:
        async with rigged(dsn) as d:
            number = (await d.ask()).json()["id"]
            done = await d.approve(number)
            assert done.status_code == 200, done.text
            latest = await d.latest()
            assert (latest["state"], latest["self_approved"]) == ("active", True)
            assert (await d.chain())[-1]["detail"]["selbstfreigabe"] is True

    run(body())


def test_tel_15_a_setting_that_cannot_be_read_needs_a_second_person(
    dsn: str,  # noqa: F811
) -> None:
    async def body() -> None:
        async with rigged(dsn) as d:
            number = (await d.ask()).json()["id"]
            d.control.releases.four_eyes = Setting(catalog=lambda: False, readable=lambda: False)
            assert (await d.approve(number)).json()["code"] == trace_debug.SAME_PERSON
            assert (await d.approve(number, sub="adm2")).status_code == 200

    run(body())


def test_tel_15_who_may_ask_and_who_may_release(dsn: str) -> None:  # noqa: F811
    """The owner and the deputy ask, an administrator does both, the data
    protection officer releases; nobody else sees that there is debug."""

    async def body() -> None:
        async with rigged(dsn) as d:
            await d.r.env.sql(
                "INSERT INTO flow_api.workflow_deputies (workflow, deputy, set_by)"
                " VALUES ('hello', 'P-dep', 't')"
            )
            for roles, sub in ((OWNER, "other"), (("flow-user",), "other"), (OWNER, "rev")):
                assert (await d.ask(*roles, sub=sub)).status_code == 403
                got = await d.r.http.get(URL, headers=auth(*roles, sub=sub))
                assert got.status_code == 403
            # A service account is no person.
            assert (await d.ask(sub="svc", person="")).status_code in (403, 404)
            owner = await d.shown(*OWNER)
            assert (owner["may_request"], owner["may_approve"]) == (True, False)
            number = (await d.ask(*OWNER, sub="dep")).json()["id"]
            assert (await d.approve(number, *OWNER)).status_code == 403
            officer = await d.shown("flow-user", sub="dpo")
            assert (officer["may_request"], officer["may_approve"]) == (False, True)
            assert (await d.ask("flow-user", sub="dpo")).status_code == 403
            assert (await d.approve(number, "flow-user", sub="dpo")).status_code == 200

    run(body())


@pytest.mark.parametrize("against", ["four_eyes", "unreadable"])
def test_tel_15_what_one_person_released_ends_with_four_eyes(
    dsn: str,  # noqa: F811
    against: str,
) -> None:
    async def body() -> None:
        async with rigged(dsn) as d:
            number = (await d.ask()).json()["id"]
            await d.approve(number)
            run_id = await d.r.start()
            assert (await d.sent(run_id) or {})["papaia.mode"] == "debug"
            d.control.releases.four_eyes = (
                Setting(catalog=lambda: True)
                if against == "four_eyes"
                else Setting(catalog=lambda: False, readable=lambda: False)
            )
            # At once, before the round of flow-control writes it down.
            assert (await d.sent(run_id) or {})["papaia.mode"] == "quality"
            assert await d.control.trace_debug.settle() == 1
            # It stays ended, also when the setting goes back.
            d.control.releases.four_eyes = Setting(catalog=lambda: False)
            assert (await d.sent(run_id) or {})["papaia.mode"] == "quality"
            latest = await d.latest()
            assert (latest["state"], latest["ended"]) == ("ended", against)
            last = (await d.chain())[-1]
            assert (last["action"], last["detail"]["why"]) == ("trace_debug.ended", against)
            # Two persons can begin anew, and their release stays.
            await d.started()
            d.control.releases.four_eyes = Setting(catalog=lambda: True)
            assert await d.control.trace_debug.settle() == 0

    run(body())


# --- an independent second person (TEL-15) ----------------------------------


@pytest.mark.parametrize(
    ("when", "by", "allowed"),
    [
        ("before", "P-adm2", True),
        ("before", "P-adm", False),  # made by the person who asks
        ("after", "P-adm2", False),
        ("after", "P-adm", False),
        ("anew", "P-adm2", False),  # withdrawn and made again after the request
    ],
)
def test_tel_15_a_second_person_is_not_made_for_the_request(
    dsn: str,  # noqa: F811
    when: str,
    by: str,
    allowed: bool,
) -> None:
    async def body() -> None:
        async with rigged(dsn, "on") as d:
            access = d.r.api.access

            async def designate() -> int:
                return await access.designate("dpo", "P-new", "/", actor=by)

            made = await designate() if when in ("before", "anew") else 0
            number = (await d.ask()).json()["id"]
            if when == "anew":
                await access.revoke_designation(made, actor="P-adm2")
            if when in ("after", "anew"):
                await designate()
            answer = await d.approve(number, "flow-user", sub="new")
            if allowed:
                assert answer.status_code == 200, answer.text
                return
            assert (answer.status_code, answer.json()["code"]) == (403, trace_debug.DESIGNATION)
            assert (await d.latest())["state"] == "open"
            # One of another administrator from before the request still counts.
            assert (await d.approve(number, "flow-user", sub="dpo")).status_code == 200

    run(body())


@pytest.mark.parametrize(
    "later", ["kept", "changed", "removed", "named_again", "named_twice_more", "named_by_deputy"]
)
@pytest.mark.parametrize("mode", ["on", "off"])
def test_tel_15_who_named_the_deputy_does_not_release_their_request(
    dsn: str,  # noqa: F811
    later: str,
    mode: str,
) -> None:
    """Also when the deputy is another one by then; without four eyes it does
    not matter."""

    async def body() -> None:
        async with rigged(dsn, mode) as d:
            deputies = Deputies(d.r.env.pool)
            await deputies.set("hello", "P-dep", actor="P-adm2")
            # Naming the same person once more does not hide who did it first.
            again = {
                "named_again": ["P-adm"],
                "named_twice_more": ["P-adm", "P-adm3"],
                "named_by_deputy": ["P-dep"],
            }
            for actor in again.get(later, []):
                await deputies.set("hello", "P-dep", actor=actor)
            number = (await d.ask(*OWNER, sub="dep")).json()["id"]
            if later == "changed":
                await deputies.set("hello", "P-other", actor="P-adm")
            if later == "removed":
                await d.r.env.sql("DELETE FROM flow_api.workflow_deputies")
            shown = await d.shown(sub="adm2")
            answer = await d.approve(number, sub="adm2")
            if mode == "off":
                assert (shown["may_approve"], answer.status_code) == (True, 200), answer.text
                return
            assert shown["may_approve"] is False
            assert (answer.status_code, answer.json()["code"]) == (403, trace_debug.APPOINTED)
            assert (await d.approve(number)).status_code == 200

    run(body())


def test_naming_a_deputy_once_more_shows_who_did_it_last(dsn: str) -> None:  # noqa: F811
    """As before debug (ADR 0167), also without a collector; only who releases
    debug is measured by who put the deputy in."""

    async def body() -> None:
        async with api_rig(dsn) as r:
            deputies = Deputies(r.env.pool)

            async def put_in(person: str) -> str | None:
                return await trace_debug.appointer(r.env.pool, "hello", person)

            seen = []
            for actor in ("P-adm", "P-adm2", "P-dep"):
                named = await deputies.set("hello", "P-dep", actor=actor)
                assert set(named) == {"workflow", "deputy", "set_by", "set_at"}
                assert named["set_by"] == actor
                seen.append(named["set_at"])
                assert await put_in("P-dep") == "P-adm"
            assert seen == sorted(set(seen))
            # Another deputy begins anew, and so does the first one after them.
            await deputies.set("hello", "P-other", actor="P-adm2")
            assert (await put_in("P-other"), await put_in("P-dep")) == ("P-adm2", None)
            await deputies.set("hello", "P-dep", actor="P-dep")
            await deputies.set("hello", "P-dep", actor="P-adm")
            assert await put_in("P-dep") is None  # they put themselves in
            # Who put them in is erased: whoever named them again did not do it.
            for before in (["P-adm", "P-adm2"], ["P-adm"]):
                await deputies.set("hello", "P-dep", actor="P-adm2")
                for actor in before:
                    await deputies.set("hello", "P-other", actor=actor)
                async with r.env.pool.acquire() as con, con.transaction():
                    await trace_debug.erase_person(con, "P-adm")
                assert await put_in("P-other") is None
                # Named again after the erasure: no column says who was erased.
                await deputies.set("hello", "P-other", actor="P-adm2")
                (row,) = await r.env.rows("SELECT * FROM flow_api.workflow_deputies")
                assert (row["set_by"], row["appointed_by"]) == ("P-adm2", "P-other")
                assert "P-adm" not in row.values()
                assert await put_in("P-other") is None

    run(body())


def test_tel_15_one_person_does_not_name_both_sides(dsn: str) -> None:  # noqa: F811
    """P-adm names the deputy who asks and the officer who releases, both before
    the request."""

    async def body() -> None:
        async with rigged(dsn, "on") as d:
            await Deputies(d.r.env.pool).set("hello", "P-dep", actor="P-adm")
            await d.r.api.access.designate("dpo", "P-new", "/", actor="P-adm")
            number = (await d.ask(*OWNER, sub="dep")).json()["id"]
            answer = await d.approve(number, "flow-user", sub="new")
            assert (answer.status_code, answer.json()["code"]) == (403, trace_debug.DESIGNATION)
            # An officer somebody else designated is independent of both.
            assert (await d.approve(number, "flow-user", sub="dpo")).status_code == 200

    run(body())


def test_tel_15_nobody_makes_themselves_responsible(dsn: str) -> None:  # noqa: F811
    """A deputy who named themselves asks for nothing; the owner is who saved the
    first version, also after others saved later ones."""

    async def body() -> None:
        async with rigged(dsn, "on") as d:
            await Deputies(d.r.env.pool).set("hello", "P-dep", actor="P-dep")
            assert (await d.ask(*OWNER, sub="dep")).status_code == 403
            later = HELLO.replace("duration: 1h", "duration: 2h")
            saved = await d.r.http.post(
                PREFIX + "/workflows",
                json={"definition": later, "state": "draft"},
                headers=auth(*OWNER, sub="dep", key=str(uuid.uuid4())),
            )
            assert saved.status_code == 201, saved.text
            assert (await d.ask(*OWNER, sub="dep")).status_code == 403
            assert (await d.ask(*OWNER)).status_code == 201

    run(body())


def test_tel_15_without_four_eyes_the_designation_does_not_matter(
    dsn: str,  # noqa: F811
) -> None:
    async def body() -> None:
        async with rigged(dsn) as d:
            number = (await d.ask()).json()["id"]
            await d.r.api.access.designate("dpo", "P-new", "/", actor="P-adm")
            assert (await d.approve(number, "flow-user", sub="new")).status_code == 200

    run(body())


def test_tel_15_only_an_administrator_releases_alone(dsn: str) -> None:  # noqa: F811
    """The deputy of the workflow is data protection officer as well."""

    async def body() -> None:
        async with rigged(dsn) as d:
            await d.r.env.sql(
                "INSERT INTO flow_api.workflow_deputies (workflow, deputy, set_by)"
                " VALUES ('hello', 'P-dpo', 't')"
            )
            number = (await d.ask(*OWNER, sub="dpo")).json()["id"]
            assert (await d.shown(*OWNER, sub="dpo"))["may_approve"] is False
            own = await d.approve(number, *OWNER, sub="dpo")
            assert (own.status_code, own.json()["code"]) == (403, trace_debug.ALONE)
            assert (await d.approve(number, sub="adm2")).status_code == 200
            assert (await d.latest())["self_approved"] is False

    run(body())


# --- how it ends (TEL-05) ---------------------------------------------------


def test_tel_05_spans_carry_the_release_until_it_ends_after_7_days(
    dsn: str,  # noqa: F811
) -> None:
    async def body() -> None:
        async with rigged(dsn) as d:
            before = await d.r.start()
            begun = d.moment
            await d.started()
            run_id = await d.r.start()
            end = int((begun + trace_debug.LASTS - trace_debug.RESERVE).timestamp())
            assert await d.sent(run_id) == {
                "papaia.mode": "debug",
                "papaia.outcome": "ok",
                "papaia.debug.scope": "central",
                "papaia.debug.expires_at": end,
                "papaia.debug.max_class": "internal",
            }
            # A run from before the release does not belong to it.
            quality = {"papaia.mode": "quality", "papaia.outcome": "ok"}
            assert await d.sent(before) == quality
            d.later(days=6, hours=23)
            assert await d.control.trace_debug.settle() == 0
            assert (await d.sent(run_id) or {})["papaia.debug.expires_at"] == end
            d.later(hours=1)
            assert await d.sent(run_id) == quality
            assert await d.control.trace_debug.settle() == 1
            # A clock that goes back does not bring it back.
            d.later(days=-3)
            assert await d.sent(run_id) == quality
            assert (await d.latest())["ended"] == "expired"

    run(body())


@pytest.mark.parametrize("seen", ["recorded", "asked"])
def test_tel_15_four_eyes_on_for_a_moment_end_what_one_person_released(
    dsn: str,  # noqa: F811
    seen: str,
) -> None:
    """On and off again between two rounds of flow-control."""

    async def body() -> None:
        async with rigged(dsn) as d:
            number = (await d.ask()).json()["id"]
            await d.approve(number)
            run_id = await d.r.start()
            d.control.releases.four_eyes = Setting(catalog=lambda: True)
            if seen == "recorded":
                await four_eyes.record(
                    d.r.env.pool, on=True, switched_on=trace_debug.second_person_needed
                )
                assert (await d.latest())["ended"] == "four_eyes"
            else:
                # Only a sender noticed it.
                assert (await d.sent(run_id) or {})["papaia.mode"] == "quality"
            d.control.releases.four_eyes = Setting(catalog=lambda: False)
            assert (await d.sent(run_id) or {})["papaia.mode"] == "quality"
            await d.control.trace_debug.settle()
            assert (await d.latest())["ended"] == "four_eyes"
            # What was seen does not reach the next release.
            number = (await d.ask()).json()["id"]
            assert (await d.approve(number)).status_code == 200
            assert await d.control.trace_debug.settle() == 0

    run(body())


def test_tel_05_a_restore_ends_debug_and_switches_the_traces_off(
    dsn: str,  # noqa: F811
) -> None:
    """The backup holds a release that was ended after it, and a workflow that
    was switched off after it: neither may send after the restore."""

    async def body() -> None:
        async with rigged(dsn) as d:
            await d.started()
            run_id = await d.r.start()
            done = await after_restore(d.r.env.pool, "restore", collector=True)
            assert done == Restored(switched_off=True, debug_ended=1)
            assert (await d.latest())["ended"] == "restore"
            last = (await d.chain())[-1]
            assert (last["action"], last["detail"]["why"]) == ("trace_debug.ended", "restore")
            new = await d.r.start()
            assert [await d.sent(run_id), await d.sent(new)] == [None, None]
            # An administrator confirms; that counts for new runs, without debug.
            await store(d.r.env.pool, INSTALLATION, tracing.QUALITY)
            assert await d.sent(new) is None
            assert (await d.sent(await d.r.start()) or {})["papaia.mode"] == "quality"

    run(body())


@pytest.mark.parametrize(
    ("collector", "used", "off"),
    [(True, None, True), (False, "mode", True), (False, "debug", True), (False, None, False)],
)
def test_tel_10_a_restore_changes_nothing_where_traces_were_never_used(
    dsn: str,  # noqa: F811
    collector: bool,
    used: str | None,
    off: bool,
) -> None:
    """With a collector, or with a mode or a debug in the backup, the traces are
    off. Else a collector that comes later begins with quality."""

    async def body() -> None:
        async with rigged(dsn) as d:
            pool = d.r.env.pool
            if used == "mode":
                await store(pool, scope_of("hello"), tracing.OFF)
                await store(pool, scope_of("hello"), tracing.QUALITY)
            if used == "debug":
                await d.ask()
            done = await after_restore(pool, "restore", collector=collector)
            assert done.switched_off is off
            sent = await d.sent(await d.r.start())
            if off:
                assert sent is None
                return
            assert (sent or {})["papaia.mode"] == "quality"
            assert await d.r.env.rows("SELECT * FROM flow_api.trace_modes") == []
            assert (
                await d.r.env.val(
                    "SELECT count(*) FROM flow_gov.chain"
                    " WHERE body::jsonb ->> 'action' LIKE 'trace%'"
                )
                == 0
            )

    run(body())


def test_tel_05_a_new_version_goes_on_in_debug_and_the_chain_says_so(
    dsn: str,  # noqa: F811
) -> None:
    async def body() -> None:
        async with rigged(dsn) as d:
            await d.started()
            first = await d.shown()
            assert first["version"] == first["latest"]["approved_version"] is not None
            await d.r.apply(HELLO.replace("duration: 1h", "duration: 2h"))
            assert (await d.sent(await d.r.start()) or {})["papaia.mode"] == "debug"
            second = await d.shown()
            assert second["version"] != first["version"]
            assert second["latest"]["approved_version"] == first["version"]
            last = (await d.chain())[-1]
            assert last["action"] == "trace_debug.continued"
            assert last["detail"] == {
                "version": second["version"],
                "released_with": first["version"],
            }
            # Without a release nothing is said.
            await d.end(second["latest"]["id"])
            said = len(await d.chain())
            await d.r.apply(HELLO.replace("duration: 1h", "duration: 3h"))
            assert len(await d.chain()) == said

    run(body())


def test_tel_15_the_reason_stands_in_one_place_only(dsn: str) -> None:  # noqa: F811
    """Not in the answers kept for a day under their idempotency keys, which an
    erasure does not reach."""

    async def body() -> None:
        async with rigged(dsn) as d:
            number = await d.started()
            await d.end(number)
            kept = [
                str(dict(row))
                for table in ("idempotency", "commands")
                for row in await d.r.env.rows(f"SELECT * FROM flow_api.{table}")  # noqa: S608
            ]
            assert kept and not [row for row in kept if "ZEBRA" in row]
            assert (await d.latest())["reason"] == REASON

    run(body())


def test_tel_05_asking_again_does_not_move_the_end(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with rigged(dsn) as d:
            number = await d.started()
            end = (await d.latest())["expires_at"]
            d.later(days=2)
            assert (await d.ask()).json()["code"] == trace_debug.PENDING
            assert (await d.approve(number, sub="adm2")).json()["code"] == trace_debug.CLOSED
            assert (await d.latest())["expires_at"] == end

    run(body())


def test_tel_05_it_ends_by_hand_also_while_the_platform_is_halted(
    dsn: str,  # noqa: F811
    tmp_path: Path,
) -> None:
    async def body() -> None:
        async with rigged(dsn) as d:
            number = await d.started()
            run_id = await d.r.start()
            # A mount that is missing counts as an active halt.
            d.control.halt = platform_halt.HaltWatch(tmp_path / "missing")
            # What the person saw was a request: nothing ends by mistake.
            assert (await d.end(number, released=False)).json()["code"] == trace_debug.CLOSED
            ended = await d.end(number, True, *OWNER)
            assert (ended.status_code, (await d.latest())["ended"]) == (200, "hand")
            assert (await d.sent(run_id) or {})["papaia.mode"] == "quality"
            assert (await d.ask()).json()["code"] == "FLOW-EMERGENCY-STOP"
            d.control.halt = None
            number = (await d.ask()).json()["id"]
            d.control.halt = platform_halt.HaltWatch(tmp_path / "missing")
            assert (await d.approve(number)).json()["code"] == "FLOW-EMERGENCY-STOP"
            assert (await d.end(number, released=False)).json()["state"] == "declined"

    run(body())


@pytest.mark.parametrize("scope", [INSTALLATION, scope_of("hello")])
def test_tel_05_off_goes_first(dsn: str, scope: str) -> None:  # noqa: F811
    async def body() -> None:
        async with rigged(dsn) as d:
            await d.started()
            run_id = await d.r.start()
            await store(d.r.env.pool, scope, tracing.OFF)
            assert await d.sent(run_id) is None
            shown = await d.shown()
            assert (shown["available"], shown["latest"]["ended"]) == (False, "off")
            assert (await d.ask()).json()["code"] == trace_debug.TRACES_OFF
            await store(d.r.env.pool, scope, tracing.QUALITY)
            # Neither the old run nor a new one is in debug again.
            assert await d.sent(run_id) is None
            assert (await d.sent(await d.r.start()) or {})["papaia.mode"] == "quality"
            # A request that waits ends with the mode too.
            await d.ask()
            await store(d.r.env.pool, scope, tracing.OFF)
            assert (await d.latest())["ended"] == "off"
            assert [e["action"] for e in await d.chain()][-1] == "trace_debug.lapsed"

    run(body())


def test_tel_05_another_workflow_is_not_in_debug(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with rigged(dsn) as d:
            await d.r.apply(HELLO.replace("name: hello", "name: other"))
            await d.started()
            assert (await d.sent(await d.r.start("other")) or {})["papaia.mode"] == "quality"

    run(body())


def test_tel_15_a_request_nobody_decides_on_lapses(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with rigged(dsn) as d:
            number = (await d.ask()).json()["id"]
            d.later(days=6, hours=23)
            assert await d.control.trace_debug.settle() == 0
            d.later(hours=1)
            # The decision itself notices it, not only the round of flow-control.
            assert (await d.approve(number, sub="adm2")).json()["code"] == trace_debug.CLOSED
            assert (await d.latest())["ended"] == "lapsed"
            assert (await d.ask()).status_code == 201

    run(body())


def test_tel_15_the_reason_is_needed_and_forgotten_90_days_after_the_end(
    dsn: str,  # noqa: F811
) -> None:
    async def body() -> None:
        async with rigged(dsn) as d:
            for wrong in ("", "  ", "x" * 501, None, 5, "a\x00b", "\x1b[1m", "half \ud83d"):
                assert (await d.post("", {"reason": wrong})).status_code == 400
            number = await d.started()
            await d.end(number)
            d.later(days=89)
            assert await d.control.trace_debug.forget() == 0
            assert (await d.latest())["reason"] == REASON
            d.later(days=1)
            assert await d.control.trace_debug.forget() == 1
            latest = await d.latest()
            assert (latest["reason"], latest["ended"]) == (None, "hand")
            # A release that goes on keeps its reason.
            await d.started()
            d.later(days=100)
            assert await d.control.trace_debug.forget() == 0

    run(body())


def test_tel_15_an_erased_person_is_gone_and_their_request_withdrawn(
    dsn: str,  # noqa: F811
) -> None:
    async def body() -> None:
        async with rigged(dsn) as d:
            number = (await d.ask()).json()["id"]
            pool = d.r.env.pool
            (own,) = await trace_debug.of_person(pool, "P-adm", 10)
            assert (own["reason"], own["requested"], own["approved"]) == (REASON, True, None)
            async with pool.acquire() as con, con.transaction():
                await trace_debug.erase_person(con, "P-adm")
            assert await trace_debug.of_person(pool, "P-adm", 10) == []
            latest = await d.latest()
            assert (latest["reason"], latest["requested_by"]) == (None, None)
            assert latest["state"] == "declined"
            last = (await d.chain())[-1]
            assert (last["action"], last["detail"]["why"]) == (
                "trace_debug.lapsed",
                "person_erased",
            )
            assert "P-adm" not in str(last)
            assert (await d.approve(number, sub="adm2")).json()["code"] == trace_debug.CLOSED

    run(body())


@pytest.mark.parametrize("whole", [True, False])
@pytest.mark.parametrize("asked", ["before", "after"])
def test_tel_15_erasing_who_named_both_sides_opens_no_way(
    dsn: str,  # noqa: F811
    asked: str,
    whole: bool,
) -> None:
    """P-adm names the deputy and the officer and is erased, by the whole request
    (``whole``) or in debug only, before or after the deputy asks."""

    async def body() -> None:
        async with rigged(dsn, "on") as d:
            pool = d.r.env.pool
            deputies = Deputies(pool)
            await deputies.set("hello", "P-dep", actor="P-adm")
            await d.r.api.access.designate("dpo", "P-new", "/", actor="P-adm")
            number = 0
            if asked == "before":
                number = (await d.ask(*OWNER, sub="dep")).json()["id"]
                refused = await d.approve(number, "flow-user", sub="new")
                assert refused.json()["code"] == trace_debug.DESIGNATION
            await erase(d, "P-adm", whole)
            if asked == "before":
                answer = await d.approve(number, "flow-user", sub="new")
                assert answer.json()["code"] == trace_debug.CLOSED, answer.text
                latest = await d.shown(sub="adm2")
                assert latest["latest"]["state"] == "declined"
                # One entry, before the one of the refused release.
                (gone,) = [e for e in await d.chain() if e["action"] == "trace_debug.lapsed"]
                assert gone["detail"]["why"] == "person_erased"
                assert "P-adm" not in str(gone)
            # Nobody knows who named the deputy, also if they are named once more.
            assert (await d.ask(*OWNER, sub="dep")).status_code == 403
            await deputies.set("hello", "P-dep", actor="P-adm2")
            assert (await d.ask(*OWNER, sub="dep")).status_code == 403
            (row,) = await d.r.env.rows("SELECT * FROM flow_api.workflow_deputies")
            assert "P-adm" not in row.values()
            # A deputy somebody else names anew asks, and the officer the erased
            # person designated is independent of who did.
            await deputies.set("hello", "P-dep2", actor="P-adm2")
            assert (await d.ask(*OWNER, sub="dep2")).status_code == 201

    run(body())


@pytest.mark.parametrize("whole", [True, False])
def test_tel_15_a_release_goes_on_when_who_named_the_deputy_is_erased(
    dsn: str,  # noqa: F811
    whole: bool,
) -> None:
    async def body() -> None:
        async with rigged(dsn, "on") as d:
            await Deputies(d.r.env.pool).set("hello", "P-dep", actor="P-adm")
            number = (await d.ask(*OWNER, sub="dep")).json()["id"]
            assert (await d.approve(number, "flow-user", sub="dpo")).status_code == 200
            run_id = await d.r.start()
            await erase(d, "P-adm", whole)
            assert (await d.shown(sub="adm2"))["latest"]["state"] == "active"
            assert (await d.sent(run_id) or {})["papaia.mode"] == "debug"
            (row,) = await d.r.env.rows("SELECT * FROM flow_api.trace_debug")
            assert "P-adm" not in row.values()

    run(body())


# --- not in use (TEL-05) ----------------------------------------------------


def test_tel_05_without_a_collector_there_is_no_debug(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with rigged(dsn) as d:
            d.r.api.collector = False
            assert (await d.r.http.get(URL, headers=auth(*ADMIN))).status_code == 404
            assert (await d.ask()).status_code == 404

    run(body())


def test_tel_05_without_the_notice_to_the_users_it_cannot_be_used(
    dsn: str,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Neither asked for nor released, and a release in the database has no
    effect."""

    async def body() -> None:
        async with rigged(dsn) as d:
            number = await d.started()
            run_id = await d.r.start()
            monkeypatch.setattr(trace_debug, "NOTICE_SHOWN", False)
            assert (await d.r.http.get(URL, headers=auth(*ADMIN))).status_code == 404
            assert (await d.ask()).status_code == 404
            assert (await d.approve(number)).status_code == 404
            assert (await d.sent(run_id) or {})["papaia.mode"] == "quality"
            # flow-control refuses it on its own.
            for command in ("request_trace_debug", "approve_trace_debug", "end_trace_debug"):
                args = {"workflow": "hello", "id": number, "reason": "x", "person": "P-adm"}
                with pytest.raises(Exception, match="FLOW-API-NOT-FOUND"):
                    await d.control.send(
                        command, {**args, "released": True}, uuid.uuid4().hex + uuid.uuid4().hex
                    )

    run(body())


def test_tel_05_the_notice_is_no_setting() -> None:
    """Locked until the notice to the users exists. The change that adds it
    (TEL-16) sets the constant and this test."""
    source = Path(trace_debug.__file__).read_text(encoding="utf-8")
    assert "\nNOTICE_SHOWN: Final[bool] = False\n" in source
    assert "environ" not in source


def test_tel_05_the_longest_release_is_that_of_the_contract() -> None:
    central = CONTENT["scopes"]["central"]
    assert trace_debug.LASTS.total_seconds() == central["max_seconds"]
    assert tracing.DEBUG_MAX_CLASS == central["max_class_default"] == "internal"


def test_tel_15_one_person_is_not_enough_when_in_doubt() -> None:
    def setting(**kw: Any) -> str:
        return Setting(**kw).against_one()

    assert setting() == ""  # no platform catalog: the default off
    assert setting(catalog=lambda: False, readable=lambda: True) == ""
    assert setting(catalog=lambda: False, readable=lambda: False) == "unreadable"
    assert setting(catalog=lambda: True, readable=lambda: False) == "four_eyes"
    assert setting(kritis=True, catalog=lambda: False) == "four_eyes"
    assert four_eyes.person_rule(True, earlier=["a"], approver="b").allowed
