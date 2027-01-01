"""``flow-control reconcile-directory``: one reconciliation now (FLO-20; SE-26).

The smoke test of the standalone delivery creates its check persons at the
bundled identity provider and lets flow-control read the directory at once,
so the check grant of the persons holds before they sign in, instead of
waiting up to ``FLOW_DIRECTORY_SYNC_S``. The reconciliation is the one of
the loop (:meth:`Directory.reconcile`, with its governance entries); this
command only runs it once.
"""

from __future__ import annotations

import asyncio
import logging
from types import SimpleNamespace
from typing import Any

import httpx
import pytest

from papaia_flow_services import control, reconcile_now
from papaia_flow_services.directory import NobodyListedError, Person, listing_failure
from papaia_flow_services.directory_report import DirectoryReport
from papaia_flow_services.exchange import ExchangeError


class _Directory:
    def __init__(self) -> None:
        self.listed: list[Person] = []

    async def reconcile(self, listed: list[Person]) -> dict[str, int]:
        self.listed = list(listed)
        return {"added": 0, "check_persons": len(listed)}


class _Reader:
    def __init__(self, people: list[Person], fail: bool = False) -> None:
        self.people, self.fail = people, fail

    async def listing(self) -> list[Person]:
        if self.fail:
            raise OSError("issuer unreachable")
        return self.people


class _Pool:
    closed = False

    async def close(self) -> None:
        self.closed = True


PEOPLE = [Person("P-1", "P-1", "flow-check-1", True, ("/flow-check",))]


def _run(env: dict[str, str], parts: Any, pool: _Pool) -> int:
    async def connect(dsn: str) -> Any:
        assert dsn == env["FLOW_DSN"]
        return pool

    return reconcile_now.main(env, connect=connect, parts=parts)


def test_one_reconciliation_with_the_reader_of_the_installation(
    capsys: pytest.CaptureFixture[str],
) -> None:
    directory, pool = _Directory(), _Pool()
    env = {"FLOW_DSN": "postgresql://flow_owner:x@flow-db/flow"}
    code = _run(env, lambda e, p: (directory, _Reader(PEOPLE), 300.0), pool)
    assert code == 0
    assert directory.listed == PEOPLE
    assert pool.closed
    assert capsys.readouterr().out == "directory reconciled: added=0 check_persons=1\n"


def test_without_a_directory_source_nothing_is_reconciled(
    capsys: pytest.CaptureFixture[str],
) -> None:
    pool = _Pool()
    code = _run({"FLOW_DSN": "postgresql://x@db/flow"}, lambda e, p: (None, None, 300.0), pool)
    assert code == reconcile_now.EX_FAILED
    assert pool.closed
    assert capsys.readouterr().out == "directory not reconciled: no directory source\n"


def test_an_incomplete_listing_changes_nothing(capsys: pytest.CaptureFixture[str]) -> None:
    directory, pool = _Directory(), _Pool()
    env = {"FLOW_DSN": "postgresql://x@db/flow"}
    code = _run(env, lambda e, p: (directory, _Reader(PEOPLE, fail=True), 300.0), pool)
    assert code == reconcile_now.EX_FAILED
    assert directory.listed == []
    assert capsys.readouterr().out == "directory not reconciled: OSError\n"


def test_flow_control_runs_it_by_its_word(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[Any] = []

    def once(env: Any) -> int:
        calls.append(env)
        return 0

    monkeypatch.setattr(reconcile_now, "main", once)
    assert control.command(["reconcile-directory"], {"FLOW_DSN": "d"}) == 0
    assert calls == [{"FLOW_DSN": "d"}]
    assert control.command([], {}) is None
    with pytest.raises(SystemExit):
        control.command(["something-else"], {})


ADMIN_BASE = "https://flow-idp:8443/idp/admin/realms/flow"
TOKEN = "eyJ.token-of-the-test.sig"


class _RefusedReader:
    """The administration API refuses the token: the reader raises as
    :class:`KeycloakDirectory` does, with the token in the request."""

    admin_base = ADMIN_BASE

    def __init__(self, status: int = 401, url: str = ADMIN_BASE + "/users?first=0&max=100") -> None:
        self.status, self.url = status, url

    async def listing(self) -> list[Person]:
        request = httpx.Request("GET", self.url, headers={"Authorization": f"Bearer {TOKEN}"})
        response = httpx.Response(self.status, request=request, text=f"token {TOKEN} refused")
        response.raise_for_status()
        return []


def test_a_refused_listing_names_status_and_admin_base_never_a_token(
    capsys: pytest.CaptureFixture[str],
) -> None:
    directory, pool = _Directory(), _Pool()
    env = {"FLOW_DSN": "postgresql://x@db/flow"}
    code = _run(env, lambda e, p: (directory, _RefusedReader(), 300.0), pool)
    assert code == reconcile_now.EX_FAILED
    out = capsys.readouterr().out
    assert out == f"directory not reconciled: HTTP 401 from {ADMIN_BASE}\n"
    assert TOKEN not in out


def test_failure_text_names_the_address_asked_without_its_query() -> None:
    """A user id in a later path or a query is not part of the line; a call
    outside the administration base (the token endpoint) is named as such."""
    later = _RefusedReader(403, ADMIN_BASE + "/users/kc-1/groups?x=1")
    token_url = "https://flow-idp:8443/idp/realms/flow/protocol/openid-connect/token?a=b"
    elsewhere = _RefusedReader(400, token_url)
    for reader, expected in (
        (later, f"HTTP 403 from {ADMIN_BASE}"),
        (elsewhere, "HTTP 400 from " + token_url.split("?", maxsplit=1)[0]),
    ):
        try:
            asyncio.run(reader.listing())
        except httpx.HTTPStatusError as exc:
            assert listing_failure(exc, reader) == expected
    refused = ExchangeError("refused", "401")
    said = f"token of the directory client refused (401) for {ADMIN_BASE}"
    assert listing_failure(refused, later) == said
    assert listing_failure(OSError("boom"), later) == f"OSError at {ADMIN_BASE}"
    assert listing_failure(OSError("boom"), object()) == "OSError"


def test_the_loop_logs_status_and_admin_base_never_a_token(
    caplog: pytest.LogCaptureFixture,
) -> None:
    loops = SimpleNamespace(
        directory=_LockingDirectory(), directory_reader=_RefusedReader(),
        directory_report=DirectoryReport(), _last_sync=0.0, sync_every_s=300.0,
    )  # fmt: skip
    with caplog.at_level(logging.WARNING):
        asyncio.run(control.ControlLoops._directory(loops, 1000.0))  # type: ignore[arg-type]
    (record,) = [r for r in caplog.records if "directory reconciliation failed" in r.getMessage()]
    assert record.getMessage() == f"directory reconciliation failed: HTTP 401 from {ADMIN_BASE}"
    assert TOKEN not in caplog.text
    assert loops.directory.reconciled is False


class _LockingDirectory:
    reconciled = False

    async def reconcile(self, listed: list[Person]) -> dict[str, int]:
        self.reconciled = True
        return {}

    async def apply_locks(self) -> int:
        return 0


def test_an_answer_without_persons_fails_the_command(capsys: pytest.CaptureFixture[str]) -> None:
    class Refusing(_Directory):
        async def reconcile(self, listed: list[Person]) -> dict[str, int]:
            raise NobodyListedError("nobody")

    pool = _Pool()
    assert _run({"FLOW_DSN": "x"}, lambda _env, _pool: (Refusing(), _Reader([]), 300.0), pool) == 1
    assert capsys.readouterr().out == "directory not reconciled: no person listed\n"
