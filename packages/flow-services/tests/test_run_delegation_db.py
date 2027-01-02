"""The store of the delegation flow.run and the revocation of a person (FL-15,
FL-17, D-09; FLO-29-A1/A2/A3/A4/A6, PLT-17-A1/A2, PLT-58-A2/A4/A5/A7; ADR 0137).

Needs ``FLOW_TEST_DSN`` (``make test-db``).
"""

from __future__ import annotations

import asyncio
import dataclasses
import datetime as dt
import json
import time
import types
import urllib.parse
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any
from zoneinfo import ZoneInfo

import httpx
import pytest
from api_support import api_rig
from engine_support import as_person, dsn, plan, run  # noqa: F401 - fixture
from test_oidc import token

from papaia_flow_engine import pool as engine_pool
from papaia_flow_engine.interface import InvalidTransitionError, StepPlan
from papaia_flow_services import run_delegation
from papaia_flow_services.commands import LocalControl
from papaia_flow_services.control import owner_ready
from papaia_flow_services.delegation_page import (
    CALLBACK_PATH,
    PATH,
    DelegationPage,
    GrantState,
    SignedIn,
)
from papaia_flow_services.directory import Directory, Person
from papaia_flow_services.problems import ApiError
from papaia_flow_services.run_delegation import (
    DelegationError,
    DelegationVault,
    Limits,
    Renewed,
    Revocation,
    RunDelegations,
    Sealer,
    migrate_delegations,
)

ANNA = "P-anna"
OFFLINE = "offline-material-of-anna.first"
SEALER = Sealer(b"d" * 32)


class Idp:
    """Refresh grant of the IdP: each renewal hands out a new pair."""

    def __init__(self) -> None:
        self.renewals = 0
        self.refuse = False
        self.revoked: list[str] = []
        self.seen: list[str] = []

    async def renew(self, refresh_token: str, *, subject: str) -> Renewed:
        self.seen.append(refresh_token)
        if self.refuse:
            raise DelegationError("reauth", "invalid_grant")
        self.renewals += 1
        now = int(time.time())
        access = token(azp="flow-engine", aud=None, sub=subject, iat=now + self.renewals)
        return Renewed(access, f"offline-material-of-anna.renewal-{self.renewals}")

    async def revoke(self, refresh_token: str) -> None:
        self.revoked.append(refresh_token)


class Clock:
    def __init__(self) -> None:
        self.now = dt.datetime.now(dt.UTC)

    def __call__(self) -> dt.datetime:
        return self.now


async def _reset(url: str) -> None:
    con = await engine_pool.connect(url)
    try:
        await con.execute(
            "DROP SCHEMA IF EXISTS flow_delegation CASCADE;"
            " DROP TABLE IF EXISTS public.flow_delegation_migrations"
        )
        await migrate_delegations(con)
    finally:
        await con.close()


@asynccontextmanager
async def rig(
    url: str, limits: Limits | None = None
) -> AsyncIterator[tuple[Any, RunDelegations, Clock]]:
    async with api_rig(url) as r:
        await _reset(url)
        clock = Clock()
        yield r, RunDelegations(r.env.pool, SEALER, limits or Limits(), clock), clock


async def _person_run(env: Any, person: str = ANNA, *steps: StepPlan) -> int:
    run_id: int = await env.layer.enqueue(plan(*(steps or (StepPlan("a"), StepPlan("b")))))
    await as_person(env.pool, run_id, person)
    return run_id


async def _dump(env: Any) -> str:
    """Every row of the delegation schema and of the governance chain as text."""
    out = []
    for table in ("flow_delegation.delegations", "flow_delegation.run_sessions", "flow_gov.chain"):
        exists = await env.val("SELECT to_regclass($1) IS NOT NULL", table)
        if exists:
            rows = await env.rows(f"SELECT t::text AS t FROM {table} t")  # noqa: S608 - fixed names
            out += [r["t"] for r in rows]
    return "\n".join(out)


def _fresh() -> float:
    return time.time() - 30


def test_a_grant_needs_a_fresh_sign_in_and_seals_the_material(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with rig(dsn) as (r, store, _clock):
            with pytest.raises(DelegationError) as caught:
                await store.grant(ANNA, OFFLINE, auth_time=time.time() - 301)
            assert caught.value.reason == "fresh_login"
            granted = await store.grant(ANNA, OFFLINE, auth_time=_fresh())
            view = granted.to_json()
            assert (view["module"], view["purposes"], view["state"]) == (
                "flow",
                ["flow.run"],
                "active",
            )
            span = granted.max_expires_at - granted.granted_at
            assert span == dt.timedelta(days=180)
            assert granted.idle_expires_at - granted.granted_at == dt.timedelta(days=90)
            assert view["expires_at"] == view["idle_expires_at"]
            # FLO-29-A6, PLT-58-A2: no material in plain text, no key in the database.
            dump = await _dump(r.env)
            assert OFFLINE not in dump
            assert SEALER.key.hex() not in dump
            assert "d" * 32 not in dump
            # A second grant replaces the first; one active row per person.
            again = await store.grant(ANNA, "offline-material-of-anna.second", auth_time=_fresh())
            mine = await store.of_person(ANNA)
            assert [(d.delegation_id, d.state) for d in mine][0] == (again.delegation_id, "active")
            assert [d.reason for d in mine if d.state != "active"] == ["replaced"]

    run(body())


def test_every_step_renews_and_a_wait_gives_a_new_token(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with rig(dsn) as (r, store, clock):
            idp = Idp()
            await store.grant(ANNA, OFFLINE, auth_time=_fresh())
            run_id = await _person_run(r.env)
            vault = DelegationVault(store, idp, r.env.layer)
            first = await vault.subject(run_id, "paperless-mcp")
            clock.now += dt.timedelta(minutes=10)
            second = await vault.subject(run_id, "notes-mcp")
            assert first != second
            # The offline token was renewed and written back each time.
            assert idp.seen == [OFFLINE, "offline-material-of-anna.renewal-1"]
            (row,) = await store.of_person(ANNA)
            assert row.redemptions == 2  # noqa: PLR2004
            assert row.last_redeemed_at == clock.now
            assert row.idle_expires_at == clock.now + dt.timedelta(days=90)
            # No access token and no renewal material in the database.
            dump = await _dump(r.env)
            for value in (first, second, *idp.seen, "offline-material-of-anna.renewal-2"):
                assert value not in dump
            # PLT-58-A7: one entry per redemption, with audience, without content.
            entries = [
                body
                for body in (
                    json.loads(row["body"])
                    for row in await r.env.rows("SELECT body FROM flow_gov.chain ORDER BY seq")
                )
                if body["action"].startswith("run_delegation.")
            ]
            assert [e["action"] for e in entries] == [
                "run_delegation.granted",
                "run_delegation.redeemed",
                "run_delegation.redeemed",
            ]
            assert [e["detail"].get("audience") for e in entries[1:]] == [
                "paperless-mcp",
                "notes-mcp",
            ]
            assert all(e["detail"]["purpose"] == "flow.run" for e in entries)

    run(body())


def test_an_ended_session_needs_a_new_sign_in_without_calling_the_idp(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with rig(dsn) as (r, store, _clock):
            idp = Idp()
            await store.grant(ANNA, OFFLINE, auth_time=_fresh())
            run_id = await _person_run(r.env)
            other = await _person_run(r.env)
            await store.bind_session(run_id, ANNA, "sess-1")
            await store.bind_session(other, ANNA, "sess-2")
            assert await store.end_session(ANNA, "sess-1") == [run_id]
            vault = DelegationVault(store, idp, r.env.layer)
            with pytest.raises(DelegationError) as caught:
                await vault.subject(run_id, "notes-mcp")
            assert caught.value.reason == "reauth"
            assert idp.seen == []
            # A run of another session goes on with the delegation.
            assert await vault.subject(other, "notes-mcp")
            # After a new sign-in the run continues (FLO-29-A3).
            await store.bind_session(run_id, ANNA, "sess-3")
            assert await vault.subject(run_id, "notes-mcp")

    run(body())


def test_expiry_and_an_idp_refusal_end_the_delegation_without_material(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with rig(dsn, Limits(7, 30)) as (r, store, clock):
            idp = Idp()
            await store.grant(ANNA, OFFLINE, auth_time=_fresh())
            clock.now += dt.timedelta(days=8)
            with pytest.raises(DelegationError) as caught:
                await store.redeem(ANNA, renewer=idp, audience="notes-mcp")
            assert caught.value.reason == "reauth"
            assert idp.seen == []
            (row,) = await store.of_person(ANNA)
            assert (row.state, row.reason) == ("expired", "expired")
            assert await store.active(ANNA) is None
            await store.grant(ANNA, OFFLINE, auth_time=clock.now.timestamp() - 10)
            idp.refuse = True
            with pytest.raises(DelegationError) as caught:
                await store.redeem(ANNA, renewer=idp, audience="notes-mcp")
            assert caught.value.reason == "reauth"
            assert [d.reason for d in await store.of_person(ANNA)] == ["idp_refused", "expired"]
            assert (
                await r.env.val(
                    "SELECT count(*) FROM flow_delegation.delegations"
                    " WHERE sealed_refresh IS NOT NULL"
                )
                == 0
            )

    run(body())


async def _start(store: RunDelegations, idp: Idp) -> int:
    """Anna starts a run with her token, by the command of flow-control."""

    class Vault:
        async def check(self, _token: str, _person: str) -> Any:
            return types.SimpleNamespace(sid=None)

    async def begin() -> int:
        return 1

    control: Any = object.__new__(LocalControl)
    control.delegations, control.delegation_renewer = store, idp
    control._vault = Vault
    return int(await control._start_delegated("t", ANNA, begin))


@pytest.mark.parametrize("limits", [Limits(), Limits(7, 30)])
def test_starts_alone_keep_the_delegation_until_its_maximum_age(
    dsn: str,  # noqa: F811
    limits: Limits,
) -> None:
    """Workflows whose steps never ask for a token of the person: she starts
    one every day, and no step redeems the delegation."""

    async def body() -> None:
        async with rig(dsn, limits) as (r, store, clock):
            idp = Idp()
            granted = await store.grant(ANNA, OFFLINE, auth_time=_fresh())
            for day in range(1, limits.max_days):
                clock.now = granted.granted_at + dt.timedelta(days=day)
                assert await _start(store, idp) == 1, f"ended on day {day}"
                (found,) = await store.of_person(ANNA)
                assert found.last_redeemed_at == clock.now
                assert found.idle_expires_at == min(
                    clock.now + dt.timedelta(days=limits.idle_days), granted.max_expires_at
                )
                # The offline session at the IdP has an idle time too.
                assert idp.renewals == day
            clock.now = granted.max_expires_at
            with pytest.raises(ApiError) as caught:
                await _start(store, idp)
            assert caught.value.code == "FLOW-DELEGATION-REQUIRED"
            assert idp.renewals == limits.max_days - 1
            assert "offline-material" not in await _dump(r.env)

    run(body())


def test_a_forgotten_delegation_still_ends_and_no_start_revives_it(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with rig(dsn) as (_r, store, clock):
            idp = Idp()
            granted = await store.grant(ANNA, OFFLINE, auth_time=_fresh())
            clock.now = granted.idle_expires_at
            assert await store.started(ANNA, renewer=idp) is None
            assert idp.seen == []
            assert await store.started("P-cem", renewer=idp) is None

    run(body())


def test_many_starts_renew_once_in_twelve_hours(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with rig(dsn) as (_r, store, clock):
            idp = Idp()
            await store.grant(ANNA, OFFLINE, auth_time=_fresh())
            clock.now += dt.timedelta(hours=11)
            assert await store.started(ANNA, renewer=idp)
            assert idp.renewals == 0  # the grant was a use
            clock.now += dt.timedelta(hours=1)
            # A used offline token is refused by the IdP: of ten at once only one renews.
            twin = dataclasses.replace(store)  # as a second process
            found = await asyncio.gather(
                *(s.started(ANNA, renewer=idp) for s in (store, twin) for _ in range(5))
            )
            assert all(found)
            assert idp.seen == [OFFLINE]
            # A step redeems each time, and its use counts for the starts after it.
            clock.now += dt.timedelta(hours=11)
            await store.redeem(ANNA, renewer=idp, audience="notes-mcp")
            clock.now += dt.timedelta(hours=11)
            assert await store.started(ANNA, renewer=idp)
            assert idp.renewals == 2  # noqa: PLR2004

    run(body())


class Failing(Idp):
    """The IdP of now: refuses, does not answer, or answers after a while."""

    def __init__(self, reason: str = "", wait_s: float = 0.0) -> None:
        super().__init__()
        self.reason, self.wait_s = reason, wait_s
        self.asked = 0

    async def renew(self, refresh_token: str, *, subject: str) -> Renewed:
        self.asked += 1
        await asyncio.sleep(self.wait_s)
        if self.reason:
            raise DelegationError(self.reason, "of the moment")
        return await super().renew(refresh_token, subject=subject)


def test_an_error_of_the_moment_at_the_idp_stops_no_start(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with rig(dsn) as (_r, store, clock):
            granted = await store.grant(ANNA, OFFLINE, auth_time=_fresh())
            clock.now += dt.timedelta(days=1)
            silent, idp = Failing("unavailable"), Idp()
            assert await _start(store, silent) == 1
            (row,) = await store.of_person(ANNA)
            assert (row.state, row.last_redeemed_at) == ("active", None)
            assert row.idle_expires_at == granted.idle_expires_at
            # No start asks again for a minute; then the next one does.
            clock.now += dt.timedelta(seconds=59)
            assert await _start(store, silent) == 1
            assert silent.asked == 1
            clock.now += dt.timedelta(seconds=1)
            assert await _start(store, idp) == 1
            assert idp.seen == [OFFLINE]

    run(body())


def test_an_idp_that_ended_the_session_ends_the_delegation(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with rig(dsn) as (_r, store, clock):
            await store.grant(ANNA, OFFLINE, auth_time=_fresh())
            clock.now += dt.timedelta(days=1)
            with pytest.raises(ApiError) as caught:
                await _start(store, Failing("reauth"))
            assert caught.value.code == "FLOW-DELEGATION-REQUIRED"
            (row,) = await store.of_person(ANNA)
            assert (row.state, row.reason) == ("expired", "idp_refused")

            # Granted anew right after the refusal: the start goes on with it.
            await store.grant(ANNA, OFFLINE, auth_time=clock.now.timestamp() - 10)
            clock.now += dt.timedelta(days=1)
            refused = store._renew_for_start

            async def then_granted(*args: Any) -> None:
                await refused(*args)
                new = "offline-material-of-anna.second"
                await store.grant(ANNA, new, auth_time=clock.now.timestamp() - 10)

            patched: Any = store
            patched._renew_for_start = then_granted
            assert await _start(store, Failing("reauth")) == 1

    run(body())


@pytest.mark.parametrize("persons", [1, 20])
def test_starts_go_on_while_the_idp_hangs(dsn: str, persons: int) -> None:  # noqa: F811
    """Twenty starts at once: none waits for more than one answer of the IdP, and
    a person can end the delegation meanwhile."""
    hangs_s = 1.0

    async def body() -> None:
        async with rig(dsn) as (_r, store, clock):
            names = [f"P-{n}" for n in range(persons)]
            for name in (*names, "P-other"):
                await store.grant(name, OFFLINE, auth_time=_fresh())
            clock.now += dt.timedelta(days=1)
            idp = Failing("unavailable", wait_s=hangs_s)
            began: list[float] = []
            t0 = time.monotonic()

            async def start(name: str) -> None:
                assert await store.started(name, renewer=idp) is not None
                began.append(time.monotonic() - t0)

            starts = [asyncio.create_task(start(names[n % persons])) for n in range(20)]
            await asyncio.sleep(0.2)
            async with asyncio.timeout(hangs_s / 2):
                assert len(await store.revoke_person("P-other", by="P-other", reason="person")) == 1
            await asyncio.gather(*starts)
            # Few ask, the others go on at once.
            assert idp.asked == min(persons, run_delegation.START_RENEWALS)
            assert max(began) < hangs_s * 1.8
            assert len([b for b in began if b < hangs_s / 2]) == 20 - idp.asked
            # And for a minute nobody waits again.
            t0 = time.monotonic()
            await asyncio.gather(*(start(name) for name in names))
            assert time.monotonic() - t0 < hangs_s / 2

    run(body())


def test_a_renewal_is_written_down_when_its_start_is_broken_off(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with rig(dsn) as (_r, store, clock):
            await store.grant(ANNA, OFFLINE, auth_time=_fresh())
            clock.now += dt.timedelta(days=1)
            idp = Failing(wait_s=0.2)
            for broken_off in (
                store.started(ANNA, renewer=idp),
                store.redeem(ANNA, renewer=idp, audience="notes-mcp"),
            ):
                with pytest.raises(TimeoutError):
                    async with asyncio.timeout(0.05):
                        await broken_off
                await asyncio.sleep(0.4)
            (row,) = await store.of_person(ANNA)
            assert row.redemptions == 2  # noqa: PLR2004
            clock.now += dt.timedelta(days=1)
            assert await _start(store, idp) == 1
            assert idp.seen[-1] == "offline-material-of-anna.renewal-2"

    run(body())


def test_a_renewal_whose_answer_was_lost_needs_a_new_grant(dsn: str) -> None:  # noqa: F811
    """What is left: the IdP took the old offline token and its answer never came."""

    class Rotating(Idp):
        lose = True
        used: set[str] = set()  # noqa: RUF012 - one IdP

        async def renew(self, refresh_token: str, *, subject: str) -> Renewed:
            if refresh_token in self.used:
                raise DelegationError("reauth", "invalid_grant")
            self.used.add(refresh_token)
            if self.lose:
                raise DelegationError("unavailable", "ReadTimeout")
            return await super().renew(refresh_token, subject=subject)

    async def body() -> None:
        async with rig(dsn) as (_r, store, clock):
            idp = Rotating()
            await store.grant(ANNA, OFFLINE, auth_time=_fresh())
            clock.now += dt.timedelta(days=1)
            assert await _start(store, idp) == 1
            idp.lose = False
            clock.now += dt.timedelta(minutes=2)
            with pytest.raises(ApiError) as caught:
                await _start(store, idp)
            assert caught.value.code == "FLOW-DELEGATION-REQUIRED"
            new = "offline-material-of-anna.second"
            await store.grant(ANNA, new, auth_time=clock.now.timestamp() - 10)
            clock.now += dt.timedelta(days=1)
            assert await _start(store, idp) == 1

    run(body())


def test_a_start_without_the_person_is_no_use(dsn: str) -> None:  # noqa: F811
    """A schedule or an event of a workflow in mode 'owner' asks only whether
    there is a delegation: it keeps no forgotten one alive."""

    async def body() -> None:
        async with rig(dsn) as (r, store, clock):
            granted = await store.grant(ANNA, OFFLINE, auth_time=_fresh())
            clock.now += dt.timedelta(days=89)
            outbox: Any = None
            assert await owner_ready(r.env.pool, store, outbox, ANNA, "w")
            (row,) = await store.of_person(ANNA)
            assert row.last_redeemed_at is None
            assert row.idle_expires_at == granted.idle_expires_at

    run(body())


def test_revocation_halts_a_waiting_run_and_reactivation_does_not_revive(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with rig(dsn) as (r, store, _clock):
            idp = Idp()
            await store.grant(ANNA, OFFLINE, auth_time=_fresh())
            waiting = await _person_run(
                r.env, ANNA, StepPlan("read", wait="timer", wait_seconds=600), StepPlan("write")
            )
            await r.env.layer.claim("w", 1)
            assert (await r.env.layer.run(waiting)).state == "waiting"
            # The directory reconciliation locks Anna (FLO-29-A4, PLT-17-A2):
            # within its round the delegation ends and the run halts.
            directory = Directory(r.env.pool, "idp")
            revocation = Revocation(store, r.env.layer.revoke_identity, idp)
            directory.on_lock = revocation.person_inactive
            anna = Person(ANNA, "kc-anna", "anna", True, ("/flow/a",))
            await directory.reconcile([anna])
            await directory.reconcile([Person(ANNA, "kc-anna", "anna", False, ("/flow/a",))])
            assert await directory.apply_locks() == 1
            view = await r.env.layer.run(waiting)
            assert (view.state, view.error_class) == ("paused", "identity_revoked")
            (row,) = await store.of_person(ANNA)
            assert (row.state, row.reason) == ("revoked", "inactive")
            assert idp.revoked == [OFFLINE]  # RFC 7009 at the IdP as well
            # Reactivated and with a new delegation: the run stays halted.
            await directory.reconcile([anna])
            await store.grant(ANNA, "offline-material-of-anna.after", auth_time=_fresh())
            await r.env.make_due(waiting)
            await r.env.layer.wake_due()
            await r.env.layer.set_kill_switch("folder:f", True)
            await r.env.layer.set_kill_switch("folder:f", False)
            with pytest.raises(InvalidTransitionError):
                await r.env.layer.reauthenticated(waiting)
            assert (await r.env.layer.run(waiting)).state == "paused"
            with pytest.raises(DelegationError) as caught:
                await DelegationVault(store, idp, r.env.layer).subject(waiting, "notes-mcp")
            assert caught.value.reason == "identity_revoked"
            assert idp.seen == []  # no step ran, under no identity

    run(body())


def test_the_person_revokes_in_me_and_only_their_own(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with rig(dsn) as (r, store, _clock):
            idp = Idp()
            mine = await store.grant(ANNA, OFFLINE, auth_time=_fresh())
            await store.grant("P-ben", "offline-material-of-ben", auth_time=_fresh())
            waiting = await _person_run(
                r.env, ANNA, StepPlan("read", wait="timer", wait_seconds=600), StepPlan("write")
            )
            await r.env.layer.claim("w", 1)
            revocation = Revocation(store, r.env.layer.revoke_identity, idp)
            # Another person's id is not found, and nothing changes.
            with pytest.raises(DelegationError) as caught:
                await revocation.by_person(mine.delegation_id, owner="P-ben")
            assert caught.value.reason == "not_found"
            with pytest.raises(DelegationError):
                await revocation.by_person("not-a-uuid", owner=ANNA)
            assert (await store.active(ANNA)) is not None
            ended = await revocation.by_person(mine.delegation_id, owner=ANNA)
            assert (ended.state, ended.reason) == ("revoked", "person")
            view = await r.env.layer.run(waiting)
            assert (view.state, view.error_class) == ("paused", "identity_revoked")
            with pytest.raises(DelegationError) as caught:
                await store.redeem(ANNA, renewer=idp, audience="notes-mcp")
            assert caught.value.reason == "identity_revoked"
            assert (await store.active("P-ben")) is not None
            with pytest.raises(DelegationError) as caught:
                await store.redeem("P-cem", renewer=idp, audience="notes-mcp")
            assert caught.value.reason == "delegation_required"

    run(body())


def test_revoking_an_ended_delegation_halts_no_run(dsn: str) -> None:  # noqa: F811
    """The id of a delegation that has already ended (here: replaced) ends
    nothing; the runs under the newer delegation go on."""

    async def body() -> None:
        async with rig(dsn) as (r, store, _clock):
            idp = Idp()
            old = await store.grant(ANNA, OFFLINE, auth_time=_fresh())
            await store.grant(ANNA, "offline-material-of-anna.second", auth_time=_fresh())
            waiting = await _person_run(
                r.env, ANNA, StepPlan("read", wait="timer", wait_seconds=600), StepPlan("write")
            )
            await r.env.layer.claim("w", 1)
            revocation = Revocation(store, r.env.layer.revoke_identity, idp)

            ended = await revocation.by_person(old.delegation_id, owner=ANNA)

            assert (ended.state, ended.reason) == ("revoked", "replaced")
            view = await r.env.layer.run(waiting)
            assert (view.state, view.error_class) == ("waiting", None)
            assert await r.env.layer.identity_revoked(waiting) is False
            assert (await store.active(ANNA)) is not None

    run(body())


def test_a_slow_idp_does_not_hold_the_lock_round_open(dsn: str) -> None:  # noqa: F811
    """RFC 7009 at the IdP is bounded: the delegation ends and the runs halt
    even when the IdP does not answer."""

    class SilentIdp(Idp):
        async def revoke(self, refresh_token: str) -> None:
            self.revoked.append(refresh_token)
            await asyncio.sleep(3600)

    async def body() -> None:
        async with rig(dsn) as (r, plain, _clock):
            store = dataclasses.replace(plain, revoke_wait_s=0.05)
            idp = SilentIdp()
            await store.grant(ANNA, OFFLINE, auth_time=_fresh())
            waiting = await _person_run(
                r.env, ANNA, StepPlan("read", wait="timer", wait_seconds=600), StepPlan("write")
            )
            await r.env.layer.claim("w", 1)
            revocation = Revocation(store, r.env.layer.revoke_identity, idp)

            async with asyncio.timeout(5):
                assert await revocation.person_inactive(ANNA) == [waiting]

            assert idp.revoked == [OFFLINE]
            (row,) = await store.of_person(ANNA)
            assert (row.state, row.reason) == ("revoked", "inactive")

    run(body())


def test_a_database_writer_cannot_widen_or_move_the_material(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with rig(dsn) as (r, store, _clock):
            idp = Idp()
            await store.grant(ANNA, OFFLINE, auth_time=_fresh())
            await store.grant("P-ben", "offline-material-of-ben", auth_time=_fresh())
            # Ben's material copied into Anna's row does not open for Anna.
            await r.env.sql(
                "UPDATE flow_delegation.delegations a SET sealed_refresh = b.sealed_refresh"
                " FROM flow_delegation.delegations b WHERE a.sub = $1 AND b.sub = 'P-ben'",
                ANNA,
            )
            with pytest.raises(DelegationError) as caught:
                await store.redeem(ANNA, renewer=idp, audience="notes-mcp")
            assert caught.value.reason == "reauth"
            assert idp.seen == []
            # Purposes are fixed by the schema.
            with pytest.raises(Exception, match="check"):
                await r.env.sql(
                    "UPDATE flow_delegation.delegations SET purposes = ARRAY['flow.run', 'x']"
                )

    run(body())


def test_the_grant_page_grants_with_the_store_and_receipts_its_expiry(dsn: str) -> None:  # noqa: F811
    """FL-15, RE-69 (ADR 0139): the page, the real store and one sign-in."""

    class OneSignIn:
        async def redeem_code(
            self, code: str, *, verifier: str, redirect_uri: str, nonce: str
        ) -> SignedIn:
            return SignedIn(ANNA, _fresh(), OFFLINE)

    async def body() -> None:
        async with rig(dsn, Limits(idle_days=365, max_days=365)) as (r, store, clock):
            clock.now = dt.datetime.now(dt.UTC)
            page = DelegationPage(
                public_url="https://flow.example.org",
                authorize_url="https://auth.example.org/realms/papaia/protocol/openid-connect/auth",
                delegations=store,
                idp=OneSignIn(),
                states=GrantState.of(SEALER.key),
                catalog=lambda: None,
                zone=ZoneInfo("Europe/Berlin"),
            )
            http = httpx.AsyncClient(
                transport=httpx.ASGITransport(app=page.app()), base_url=page.public_url
            )
            started = await http.post(
                PATH, data={"action": "grant"}, headers={"origin": page.origin}
            )
            state = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(
                started.headers["location"]).query))["state"]  # fmt: skip
            back = await http.get(CALLBACK_PATH, params={"state": state, "code": "c"})
            assert back.status_code == 200, back.text  # noqa: PLR2004
            active = await store.active(ANNA)
            assert active is not None
            until = active.max_expires_at.astimezone(ZoneInfo("Europe/Berlin")).date()
            assert active.max_expires_at - active.granted_at == dt.timedelta(days=365)
            assert f"{until.day}." in back.text and str(until.year) in back.text
            chain = await r.env.rows(
                "SELECT body::jsonb->>'action' AS a FROM flow_gov.chain"
                " WHERE body::jsonb->>'action' LIKE 'run_delegation.%'"
            )
            assert [c["a"] for c in chain] == ["run_delegation.granted"]
            assert OFFLINE not in await _dump(r.env)

    run(body())
