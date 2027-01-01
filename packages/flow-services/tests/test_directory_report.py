"""A directory of persons that was never set up is told once; one that fails is
told in every round (SE-26, P-11; ADR 0061).

The platform creates no client ``flow-directory``. flow-control is quiet only
when the identity provider does not know the client **and** no person was
ever recorded. Every other failure keeps its warning in each round: a lock of
a leaver may not arrive. The answers of the token endpoint are the ones of
Keycloak 26.7.0.
"""

from __future__ import annotations

import asyncio
import json
import logging
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from cryptography.hazmat.primitives.asymmetric import ec

from papaia_flow_services import control, directory_report
from papaia_flow_services.directory import KeycloakDirectory, NobodyListedError, Person
from papaia_flow_services.directory_report import DirectoryReport
from papaia_flow_services.exchange import ExchangeError, KeycloakExchange, UnknownClientError

TOKEN_URL = "https://keycloak:8443/realms/papaia/protocol/openid-connect/token"
ADMIN_BASE = "https://keycloak:8443/admin/realms/papaia"
TEXT = "Invalid client or Invalid client credentials"
UNKNOWN = httpx.Response(401, json={"error": "invalid_client", "error_description": TEXT})
WRONG_KEY = httpx.Response(
    400, json={"error": "invalid_client", "error_description": "Unable to load public key"}
)
NO_ACCOUNT = httpx.Response(401, json={"error": "unauthorized_client"})
TOKEN = httpx.Response(200, json={"access_token": "t.o.k"})


class _Directory:
    """The parts of the directory the round of flow-control uses."""

    def __init__(self, persons: int = 0) -> None:
        self.persons, self.locks = persons, 0

    async def filled(self) -> bool:
        return self.persons > 0

    async def reconcile(self, listed: list[Person]) -> dict[str, int]:
        self.persons = len(listed)
        return {}

    async def apply_locks(self) -> int:
        self.locks += 1
        return 0


def _reader(answer: httpx.Response | Exception, listing: int = 200) -> KeycloakDirectory:
    def handle(request: httpx.Request) -> httpx.Response:
        if str(request.url) == TOKEN_URL:
            if isinstance(answer, Exception):
                raise answer
            return httpx.Response(answer.status_code, content=answer.content)
        if listing != 200:  # noqa: PLR2004
            return httpx.Response(listing, json={"error": "HTTP 403 Forbidden"})
        if request.url.path.endswith("/users"):
            user = {"id": "kc-1", "username": "anna", "enabled": True}
            return httpx.Response(200, json=[user])
        return httpx.Response(200, json=[])

    http = httpx.AsyncClient(transport=httpx.MockTransport(handle))
    client: Any = KeycloakExchange(
        token_url=TOKEN_URL,
        issuer="https://auth.example.org/realms/papaia",
        client_id="flow-directory",
        client_key=ec.generate_private_key(ec.SECP256R1()),
        kid="k",
        keys=SimpleNamespace(),  # type: ignore[arg-type]
        http=http,
    )
    return KeycloakDirectory(http, ADMIN_BASE, client.own_token)


def _loops(directory: _Directory, reader: Any, report: DirectoryReport) -> Any:
    return SimpleNamespace(
        directory=directory, directory_reader=reader, directory_report=report,
        _last_sync=-1e18, sync_every_s=300.0,
    )  # fmt: skip


def _round(loops: Any, now: float) -> None:
    asyncio.run(control.ControlLoops._directory(loops, now))


def _warnings(caplog: pytest.LogCaptureFixture) -> list[str]:
    return [r.getMessage() for r in caplog.records if r.levelno >= logging.WARNING]


def _state(path: Path) -> str:
    return directory_report.read(path)[0]


def test_without_an_account_and_a_person_it_is_told_once(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    path = tmp_path / "directory.json"
    directory = _Directory()
    loops = _loops(directory, _reader(UNKNOWN), DirectoryReport(path))
    with caplog.at_level(logging.INFO, "papaia.flow.control"):
        for turn in range(4):
            _round(loops, turn * 300.0)
    (line,) = _warnings(caplog)
    for part in ("no directory of persons", "flow-directory", '"Person directory"', "(401)"):
        assert part in line
    assert "t.o.k" not in caplog.text
    assert _state(path) == directory_report.NO_ACCOUNT
    # The round goes on: a lock set on the host still takes its effects.
    assert directory.locks == 4  # noqa: PLR2004


FAILURES = {
    "provider not reachable": (_reader(httpx.ConnectError("refused")), "unavailable"),
    "time-out": (_reader(httpx.ReadTimeout("slow")), "unavailable"),
    "no right on the users": (_reader(TOKEN, listing=403), "HTTP 403"),
    "key not accepted": (_reader(WRONG_KEY), "(400)"),
    "no service account": (_reader(NO_ACCOUNT), "(401)"),
    "provider failing": (_reader(httpx.Response(503, text="down")), "(503)"),
}


@pytest.mark.parametrize("case", sorted(FAILURES))
def test_every_other_failure_is_a_warning_in_each_round(
    case: str, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    path = tmp_path / "directory.json"
    reader, reason = FAILURES[case]
    loops = _loops(_Directory(), reader, DirectoryReport(path))
    with caplog.at_level(logging.INFO, "papaia.flow.control"):
        for turn in range(3):
            _round(loops, turn * 300.0)
    lines = _warnings(caplog)
    assert len(lines) == 3  # noqa: PLR2004
    for line in lines:
        assert line.startswith("directory reconciliation failed: ")
        assert reason in line
    assert _state(path) == directory_report.FAILING


def test_an_account_lost_after_persons_were_recorded_warns_in_each_round(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """The directory worked once: without the client no lock arrives any more."""
    path = tmp_path / "directory.json"
    loops = _loops(_Directory(), _reader(TOKEN), DirectoryReport(path))
    with caplog.at_level(logging.INFO, "papaia.flow.control"):
        _round(loops, 0.0)
        assert _state(path) == directory_report.FILLED
        assert _warnings(caplog) == []
        loops.directory_reader = _reader(UNKNOWN)
        _round(loops, 300.0)
        _round(loops, 600.0)
    assert len(_warnings(caplog)) == 2  # noqa: PLR2004
    assert _state(path) == directory_report.FAILING


def test_an_account_set_up_later_is_told_and_works(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    path = tmp_path / "directory.json"
    directory = _Directory()
    loops = _loops(directory, _reader(UNKNOWN), DirectoryReport(path))
    with caplog.at_level(logging.INFO, "papaia.flow.control"):
        _round(loops, 0.0)
        loops.directory_reader = _reader(TOKEN)
        _round(loops, 300.0)
        _round(loops, 600.0)
    assert directory.persons == 1
    assert [r.getMessage() for r in caplog.records].count(directory_report.BACK_TEXT) == 1
    assert _state(path) == directory_report.FILLED


@pytest.mark.parametrize(
    ("answer", "unknown"),
    [
        (UNKNOWN, True),
        (WRONG_KEY, False),
        (NO_ACCOUNT, False),
        (httpx.Response(401, text="<html>proxy</html>"), False),
        (httpx.Response(401, json=["invalid_client"]), False),
        (httpx.Response(404, json={"error": "Realm does not exist"}), False),
    ],
)
def test_only_a_401_invalid_client_says_the_client_is_unknown(
    answer: httpx.Response, unknown: bool
) -> None:
    with pytest.raises(ExchangeError) as caught:
        asyncio.run(_reader(answer).listing())
    assert isinstance(caught.value, UnknownClientError) is unknown


def test_the_report_names_no_person_and_is_readable_by_the_doctor(tmp_path: Path) -> None:
    path = tmp_path / "directory.json"
    DirectoryReport(path).failing("HTTP 403 from " + ADMIN_BASE)
    assert set(json.loads(path.read_text("utf-8"))) == {"state", "at"}
    assert "keycloak" not in path.read_text("utf-8")
    assert oct(path.stat().st_mode & 0o777) == "0o644"
    assert [p.name for p in tmp_path.iterdir()] == ["directory.json"]


def test_a_report_that_cannot_be_written_stops_nothing(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    directory = _Directory()
    report = DirectoryReport(tmp_path / "missing" / "directory.json")
    _round(_loops(directory, _reader(UNKNOWN), report), 0.0)
    assert "state of the directory not written: FileNotFoundError" in caplog.text
    assert directory.locks == 1


def test_without_a_path_only_the_log_is_used(tmp_path: Path) -> None:
    assert DirectoryReport.from_env({}).path is None
    assert DirectoryReport.from_env({"FLOW_DIRECTORY_REPORT": " "}).path is None
    path = tmp_path / "d.json"
    assert DirectoryReport.from_env({"FLOW_DIRECTORY_REPORT": str(path)}).path == path


def test_an_answer_without_persons_is_reported_as_failing(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """200 with an empty list while persons are recorded: a fault, not a fact."""

    class Refusing(_Directory):
        async def reconcile(self, listed: Any) -> Any:
            raise NobodyListedError("nobody")

    path = tmp_path / "directory.json"
    loops = _loops(Refusing(), _reader(TOKEN), DirectoryReport(path))
    _round(loops, 1e9)
    assert _state(path) == "failing"
    assert "no person listed" in caplog.text
