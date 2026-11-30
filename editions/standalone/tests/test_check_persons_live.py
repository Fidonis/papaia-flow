"""The check persons of the smoke test on a live installation (FLO-20-A1, FLO-18, FLOW-105).

Way a in throw-away containers: install, run the smoke test and check

* "Anmeldung einer Person über den Code-Weg" passes: each check person ends
  at the console with the code flow right after the password, never at a
  required action of the identity provider (``VERIFY_PROFILE``);
* after the run no check person is left in the realm, and the smoke test
  returns 0;
* a real person added with ``flowctl persons add`` is still asked for
  email, first and last name at the first sign-in: the realm's user profile
  is unchanged.

Skipped unless ``FLOW_CHECK_PERSONS_LIVE=1``. It needs a delivery copy
prepared for a shared host, as ``test_directory_live.py`` describes, named
by ``FLOW_CHECK_PERSONS_LIVE_DELIVERY``, and ``FLOW_CHECK_PERSONS_LIVE_PROJECT``,
``FLOW_CHECK_PERSONS_LIVE_HOST``, ``FLOW_CHECK_PERSONS_LIVE_PORT`` and
``FLOW_CHECK_PERSONS_LIVE_HTTP_PORT``. The installation is removed at the
end (``flowctl uninstall --purge``), also after a failure. No password or
token is printed.
"""

from __future__ import annotations

import json
import os
import re
import secrets
import subprocess
from collections.abc import Iterator
from typing import Any

import pytest
from test_directory_live import ADMIN, Live

LIVE = os.environ.get("FLOW_CHECK_PERSONS_LIVE") == "1"
pytestmark = pytest.mark.skipif(
    not LIVE, reason="needs FLOW_CHECK_PERSONS_LIVE=1 and a Docker host"
)

PREFIX = "FLOW_CHECK_PERSONS_LIVE"
PERSON = "rita.real"
PROFILE = {"email", "firstName", "lastName"}
_FIRST = re.compile(r"\): (\S+)\s*$", re.MULTILINE)


@pytest.fixture(scope="module")
def live() -> Iterator[Live]:
    installation = Live(PREFIX)
    try:
        done = installation.flowctl(
            "install", "--host", installation.host, "--port", str(installation.port),
            "--http-port", str(installation.http_port), "--project", installation.project,
            "--admin", ADMIN,
        )  # fmt: skip
        assert done.returncode == 0, done.stdout[-3000:] + done.stderr[-3000:]
        yield installation
    finally:
        installation.flowctl("uninstall", "--purge")


@pytest.fixture(scope="module")
def smoke(live: Live) -> tuple[subprocess.CompletedProcess[str], dict[str, dict[str, Any]]]:
    done = live.flowctl("smoke")
    logs = sorted((live.delivery / "logs").glob("smoke-*.jsonl"))
    lines = [json.loads(line) for line in logs[-1].read_text().splitlines()[1:]]
    return done, {line["checkpoint"]: line for line in lines}


def test_the_check_persons_sign_in_with_the_code_flow(
    smoke: tuple[subprocess.CompletedProcess[str], dict[str, dict[str, Any]]],
) -> None:
    _, results = smoke
    signed = results["code-sign-in"]
    assert signed["title"] == "Anmeldung einer Person über den Code-Weg"
    assert signed["result"] == "bestanden", signed
    assert "VERIFY_PROFILE" not in json.dumps(results)
    assert results["check-persons"]["result"] == "bestanden", results["check-persons"]


def test_no_check_person_is_left_after_the_run(
    live: Live, smoke: tuple[subprocess.CompletedProcess[str], dict[str, dict[str, Any]]]
) -> None:
    _, results = smoke
    assert results["check-persons-removed"]["result"] == "bestanden"
    found = live.control({"action": "check-users"})
    assert found == {"status": 200, "check_users": []}


def test_the_smoke_test_returns_0(
    smoke: tuple[subprocess.CompletedProcess[str], dict[str, dict[str, Any]]],
) -> None:
    done, results = smoke
    failed = {k: v.get("detail") for k, v in results.items() if v["result"] != "bestanden"}
    assert done.returncode == 0, failed


def test_a_real_person_is_still_asked_for_email_and_name(live: Live) -> None:
    """The realm keeps its user profile: a person added by the operator fills
    email, first and last name at the first sign-in (after the new password)."""
    done = live.flowctl("persons", "add", "--user", PERSON, "--role", "flow-member")
    assert done.returncode == 0, done.stderr[-2000:]
    first = _FIRST.search(done.stdout)
    assert first is not None, "no first password in the output"
    found = live.person(PERSON, first[1], secrets.token_urlsafe(24), [])
    assert found["result"] == "signed-in", found["result"]
    profile = [step for step in found["asked"] if set(step["fields"]) >= PROFILE]
    assert profile, found["asked"]
    assert profile[0]["action"] in {"VERIFY_PROFILE", "UPDATE_PROFILE"}, found["asked"]
