"""The stand-ins of the console's browser tests hold flow-api's real types.

A stand-in that builds the environment of a check by hand breaks silently
when the environment gains a field: the stand-in server then answers with an
error and a browser test fails far from its cause. Built with the real
:class:`~papaia_flow_release.environment.Environment`, a new field takes its
default, the value flow-api's wiring sets when nothing configures it.
"""

from __future__ import annotations

import asyncio
import importlib
import sys
from collections.abc import Iterator
from pathlib import Path
from types import ModuleType

import httpx
import pytest

from papaia_flow_release.environment import Environment
from papaia_flow_services import workflows
from papaia_flow_services.wiring import with_delegation

E2E = Path(__file__).resolve().parents[2] / "apps" / "console" / "e2e"


def _stand_in(name: str) -> ModuleType:
    sys.path.insert(0, str(E2E))
    try:
        return importlib.import_module(name)
    finally:
        sys.path.remove(str(E2E))


@pytest.fixture
def http() -> Iterator[httpx.AsyncClient]:
    client = httpx.AsyncClient()
    yield client
    asyncio.run(client.aclose())


def test_the_test_run_stand_in_holds_a_real_environment(http: httpx.AsyncClient) -> None:
    trial = _stand_in("trial_stand_in")
    stack = trial.TrialStack(http, "http://127.0.0.1:9", "http://127.0.0.1:9")
    api = stack._api()
    stack.evaluator.close()
    assert type(api.environment) is Environment
    # The console's flow-api of the browser tests names no holder of the
    # delegation key, so its wiring leaves person runs without delegation.
    wired = with_delegation({}, Environment(api.environment.name))
    assert api.environment == wired
    assert workflows.checks(api.environment).delegated_person_runs is False


def test_the_submission_stand_in_holds_a_real_environment() -> None:
    submissions = _stand_in("submission_stand_in")
    assert type(submissions.ENVIRONMENT) is Environment
