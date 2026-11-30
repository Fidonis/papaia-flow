"""Sessions of the console shared between replicas of flow-api (FLO-01; ADR 0178).

Two replicas of the console share one store behind a load balancer without
stickiness: every request of the browser goes to the other replica than the
one before. The rows of the store are the same in the database
(``test_console_state_db``); here they live in memory.
"""

from __future__ import annotations

import asyncio
import re
import time
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest
from test_console import (
    URL,
    Rig,
    RoundRobin,
    ask_decision,
    run,
    through_issuer,
)

from papaia_flow_services import console, console_state
from papaia_flow_services.console import CSRF_HEADER, FRAME_FIELDS, SESSION_COOKIE, TOKEN_FIELDS
from papaia_flow_services.console_state import ConsoleState, MemoryRows


def _rows(state: ConsoleState) -> MemoryRows:
    rows = state.rows
    assert isinstance(rows, MemoryRows)
    return rows


def test_a_second_replica_accepts_the_session_of_the_first(tmp_path: Path) -> None:
    async def scenario(r: Rig) -> None:
        balancer = r.app
        assert isinstance(balancer, RoundRobin)
        # Sign-in starts on one replica and the callback reaches the other.
        done = await r.sign_in(return_to="/")
        assert done.status_code == 303  # noqa: PLR2004
        assert balancer.served[-2:] in ([0, 1], [1, 0])
        for _ in range(2):  # one page on each replica
            page = await r.browser.get("/", headers={"accept-language": "de"})
            assert page.status_code == 200  # noqa: PLR2004
            api = await r.browser.get("/api/v1/me")
            assert api.status_code == 200  # noqa: PLR2004
            assert api.json()["sub"] == "u-anna"
        assert set(balancer.served) == {0, 1}

    run(tmp_path, scenario, replicas=2)


def test_a_choice_made_on_one_replica_shows_on_the_other(tmp_path: Path) -> None:
    async def scenario(r: Rig) -> None:
        await r.sign_in(return_to="/")
        csrf = await r.csrf()
        done = await r.browser.post(
            "/_kit/appearance",
            content=f"pk_csrf={csrf}&appearance=dark",
            headers={"content-type": "application/x-www-form-urlencoded", "origin": URL},
        )
        assert done.status_code == 303  # noqa: PLR2004
        for _ in range(2):
            page = await r.browser.get("/", headers={"accept-language": "de"})
            assert page.text.startswith('<!doctype html>\n<html lang="de" data-theme="dark">')

    run(tmp_path, scenario, replicas=2)


def test_sign_out_and_back_channel_logout_end_the_session_on_every_replica(
    tmp_path: Path,
) -> None:
    async def scenario(r: Rig) -> None:
        await r.sign_in()
        csrf = await r.csrf()
        out = await r.browser.post("/auth/logout", headers={CSRF_HEADER: csrf, "origin": URL})
        assert out.status_code == 200  # noqa: PLR2004
        for _ in range(2):
            assert (await r.browser.get("/auth/session")).status_code == 401  # noqa: PLR2004
        # A new session ends everywhere with the identity provider's logout.
        await r.sign_in()
        assert await r.console.sessions.count() == 1
        await r.issuer.end_session(r.issuer.session_of("anna"), "u-anna")
        assert await r.console.sessions.count() == 0
        for _ in range(2):
            assert (await r.browser.get("/auth/session")).status_code == 401  # noqa: PLR2004

    run(tmp_path, scenario, replicas=2)


def test_a_decision_asked_on_one_replica_is_answered_through_the_other(tmp_path: Path) -> None:
    async def scenario(r: Rig) -> None:
        await r.sign_in()
        asked = await ask_decision(r)
        assert asked.status_code == 200  # noqa: PLR2004
        back = await through_issuer(r, asked.json()["redirect"])
        assert back.status_code == 303  # noqa: PLR2004
        result_id = parse_qs(urlsplit(back.headers["location"]).query)["decision"][0]
        result = await r.browser.get(f"/auth/decision/{result_id}")
        assert result.json() == {"task": 7, "status": 200, "body": {"decided": True}}
        assert len(r.api.state.decisions) == 1

    run(tmp_path, scenario, replicas=2)


def test_the_store_holds_no_token_and_no_cookie_in_clear(tmp_path: Path) -> None:
    """The rows are found by digests and sealed with the browser's cookie."""

    async def scenario(r: Rig) -> None:
        await r.sign_in()
        await ask_decision(r)
        cookie = r.browser.cookies[SESSION_COOKIE]
        session = await r.console.sessions.get(cookie)
        assert session is not None and session.access_token and session.refresh_token
        rows = _rows(r.console.state)._rows  # noqa: SLF001
        assert {kind for kind, _ in rows} == {"session", "decision"}
        secrets = (session.access_token, session.refresh_token, session.csrf, cookie)
        for (kind, key), row in rows.items():
            assert re.fullmatch(r"[0-9a-f]{64}", key), kind
            for secret in secrets:
                assert secret.encode() not in row.sealed, kind
                assert secret not in key
            if kind == "session":
                assert key == console_state.digest(cookie)
                assert row.sid is not None and row.subject == console_state.digest("u-anna")
        # Another cookie opens nothing: the row counts as absent.
        assert await r.console.state.get("session", cookie, "another-cookie") is None
        assert await r.console.state.get("session", cookie, cookie) is not None

    run(tmp_path, scenario, replicas=2)


def test_a_renewal_on_one_replica_is_used_by_the_other(tmp_path: Path) -> None:
    now = [time.time()]

    async def scenario(r: Rig) -> None:
        await r.sign_in()
        cookie = r.browser.cookies[SESSION_COOKIE]
        before = await r.console.sessions.get(cookie)
        assert before is not None
        now[0] += 120  # the access token of 60 s is due for renewal
        assert (await r.browser.get("/api/v1/me")).status_code == 200  # noqa: PLR2004
        renewed = await r.console.sessions.get(cookie)
        assert renewed is not None and renewed.access_token != before.access_token
        # The other replica takes the renewed token without renewing again.
        assert (await r.browser.get("/api/v1/me")).status_code == 200  # noqa: PLR2004
        again = await r.console.sessions.get(cookie)
        assert again is not None and again.access_token == renewed.access_token

    run(tmp_path, scenario, replicas=2, clock=lambda: now[0], lifetime=60, idle=7200)


@pytest.mark.parametrize("kind", ["unknown", ""])
def test_the_store_knows_only_its_kinds(kind: str) -> None:
    state = ConsoleState()
    with pytest.raises(ValueError, match="kind"):
        state._check(kind)  # noqa: SLF001


def _session(**values: object) -> console.Session:
    base: dict[str, object] = {
        "subject": "u-anna",
        "name": "Anna",
        "idp_sid": "sid-1",
        "access_token": "t1",
        "refresh_token": "r1",
        "expires": 1300.0,
        "started": 1000.0,
        "ends": 2800.0,
        "roles": ("flow-user",),
    }
    return console.Session(**(base | values))  # type: ignore[arg-type]


def test_a_page_never_takes_back_a_refresh_token_another_replica_rotated() -> None:
    """Replica A loads the session for a page, replica B renews it and stores
    the rotated refresh token, then A stores its frame values: the row keeps
    B's tokens and A's values (compare-and-swap on the row's version)."""
    now = [1000.0]
    store = console.Sessions(ConsoleState(clock=lambda: now[0]))

    async def main() -> None:
        cookie = await store.create(_session())
        page = await store.get(cookie)
        renewal = await store.get(cookie)
        assert page is not None and renewal is not None
        renewal.access_token, renewal.refresh_token, renewal.expires = "t2", "r2", 1600.0
        assert await store.save(cookie, renewal, TOKEN_FIELDS)
        page.locale, page.prefs_retry = "de", 1030.0
        assert await store.save(cookie, page, FRAME_FIELDS)
        stored = await store.get(cookie)
        assert stored is not None
        assert (stored.access_token, stored.refresh_token, stored.expires) == ("t2", "r2", 1600.0)
        assert (stored.locale, stored.prefs_retry) == ("de", 1030.0)
        # The copy of A now holds the newest tokens as well.
        assert page.refresh_token == "r2"
        # An older token state never replaces a newer one.
        late = await store.get(cookie)
        newest = await store.get(cookie)
        assert late is not None and newest is not None
        newest.access_token, newest.refresh_token, newest.expires = "t3", "r3", 1900.0
        assert await store.save(cookie, newest, TOKEN_FIELDS)
        late.access_token, late.refresh_token, late.expires = "t-old", "r-old", 1500.0
        assert await store.save(cookie, late, TOKEN_FIELDS)
        kept = await store.get(cookie)
        assert kept is not None and (kept.refresh_token, kept.expires) == ("r3", 1900.0)
        assert (kept.locale, kept.prefs_retry) == ("de", 1030.0)
        # A session ended meanwhile is not brought back.
        await store.drop(cookie)
        assert not await store.save(cookie, page, FRAME_FIELDS)
        assert await store.get(cookie) is None

    asyncio.run(main())


def test_a_waiting_row_is_taken_once_and_only_with_its_cookie() -> None:
    """A sign-in, decision or result is taken by one request only, even when
    two replicas read it at the same moment (the claim compares the row)."""
    state = ConsoleState()

    async def main() -> None:
        await state.put(
            "login", "state-1", "binding", {"verifier": "v"}, ends=time.time() + 60, limit=10
        )
        assert await state.take("login", "state-1", "other-binding") is None
        # Two replicas read the row before either takes it: one claim wins.
        key = console_state.digest("state-1")
        rows = _rows(state)
        a = await rows.get("login", key, now=time.time())
        b = await rows.get("login", key, now=time.time())
        assert a is not None and b is not None
        assert await rows.claim("login", key, a.sealed, now=time.time())
        assert not await rows.claim("login", key, b.sealed, now=time.time())
        assert await state.take("login", "state-1", "binding") is None
        await state.put("result", "r-1", "cookie", {"task": 7}, ends=time.time() + 60, limit=10)
        assert await state.take("result", "r-1", "cookie") == {"task": 7}
        assert await state.take("result", "r-1", "cookie") is None

    asyncio.run(main())
