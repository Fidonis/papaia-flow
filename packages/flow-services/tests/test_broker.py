"""Custody of subject tokens and the section rule of ``caller`` (SE-02, SE-08,
SE-39 b, AR-43, P-05, T-24, T-29, T-74; ADR 0055).

Needs ``FLOW_TEST_DSN`` (``make test-db``).
"""

from __future__ import annotations

import datetime as dt
import time
import uuid
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import asyncpg
import pytest
from api_support import api_rig, auth, reset_broker, verifier
from engine_support import dsn, require_dsn, run  # noqa: F401
from interpreter_support import definition
from services_support import rig
from test_oidc import token

from papaia_flow_engine import pool as engine_pool
from papaia_flow_interpreter.evaluator import Evaluator
from papaia_flow_providers import files
from papaia_flow_release.environment import ConnectionBinding, Environment
from papaia_flow_services.api_store import api_grants
from papaia_flow_services.broker import (
    MARGIN_S,
    SECTION_MAX_S,
    SubjectRefusedError,
    SubjectVault,
    section_until,
    start_caller,
)
from papaia_flow_services.problems import ApiError
from papaia_flow_services.secret_store import Keyring

KEYRING = Keyring({"k1": b"m" * 32}, "k1")
PERSON = "P-u-1"


def _person_token(exp_in: int = 300, sub: str = "u-1", person: str = PERSON) -> str:
    return token(
        sub=sub,
        exp=int(time.time()) + exp_in,
        person_id=person,
        realm_access={"roles": ["flow-user"]},
    )


def _caller(timeout: str = "60s") -> str:
    text = definition(
        f"""
- id: write
  type: files/write_file@1
  connection: share
  timeout: {timeout}
  input: {{path: "out/a.txt", text: "hello"}}
"""
    )
    return text.replace("run_as: {mode: service, identity: svc-flow-ops}", "run_as: {mode: caller}")


CALLER_API = """\
apiVersion: flow.papaia/v1beta1
kind: Workflow
metadata:
  name: hello-caller
  folder: demo
spec:
  data_class: internal
  run_as: {mode: caller}
  triggers:
    - id: start
      type: manual@1
  steps:
    - id: write
      type: files/write_file@1
      connection: dev-files
      timeout: 30s
      input: {path: "out/a.txt", text: "hello"}
    - id: done
      type: end@1
      outcome: succeeded
"""


@pytest.fixture(scope="module")
def evaluator() -> Iterator[Evaluator]:
    require_dsn()
    ev = Evaluator()
    try:
        yield ev
    finally:
        ev.close()


async def _state(r: Any, run_id: int) -> str:
    return str(await r.state(run_id))


def test_section_is_the_remaining_lifetime_at_most_ten_minutes() -> None:
    assert section_until(1000.0, 0.0) == SECTION_MAX_S - MARGIN_S
    assert section_until(120.0, 0.0) == 120.0 - MARGIN_S


def test_token_is_sealed_per_run_and_refused_for_others(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        await reset_broker(dsn)
        pool = await engine_pool.create_pool(dsn, min_size=1, max_size=2)
        try:
            vault = SubjectVault(pool, KEYRING, verifier())
            subject = _person_token()
            await vault.deposit(1, subject, PERSON)
            await vault.deposit(2, _person_token(), PERSON)
            row = await pool.fetchrow(
                "SELECT sealed, person_id FROM flow_broker.subject_tokens WHERE run_id = 1"
            )
            assert subject.encode() not in row["sealed"]
            assert subject.split(".")[1].encode() not in row["sealed"]
            assert await vault.subject(1) == subject
            # A sealed token moved to another run does not open (per-run key, AAD).
            await pool.execute(
                "UPDATE flow_broker.subject_tokens SET sealed = $1, nonce ="
                " (SELECT nonce FROM flow_broker.subject_tokens WHERE run_id = 1)"
                " WHERE run_id = 2",
                row["sealed"],
            )
            assert await vault.subject(2) is None
            for bad, person, reason in [
                (_person_token(person="P-other"), PERSON, "other_person"),
                (
                    token(sub="svc", client_id="svc", realm_access={"roles": ["flow-user"]}),
                    PERSON,
                    "other_person",
                ),
                (_person_token(exp_in=4), PERSON, "expiring"),
                ("not-a-token", PERSON, "invalid_token"),
                (_person_token(), "", "no_person"),
            ]:
                with pytest.raises(SubjectRefusedError) as refused:
                    await vault.deposit(3, bad, person)
                assert refused.value.reason == reason
            assert await vault.section(3) is None
        finally:
            await pool.close()

    run(body())


def test_api_role_cannot_read_subject_tokens(dsn: str) -> None:  # noqa: F811
    """T-29: the role of flow-api has no privilege on the custody table."""

    async def body() -> None:
        async with api_rig(dsn) as r:
            role = f"flow_api_t{uuid.uuid4().hex[:8]}"
            async with r.env.pool.acquire() as con:
                await con.execute(f"CREATE ROLE {role}")
                try:
                    for grant in api_grants(role):
                        await con.execute(grant)
                    async with con.transaction():
                        await con.execute(f"SET LOCAL ROLE {role}")
                        with pytest.raises(asyncpg.InsufficientPrivilegeError):
                            await con.fetch("SELECT * FROM flow_broker.subject_tokens")
                finally:
                    await con.execute(f"DROP OWNED BY {role}; DROP ROLE {role}")

    run(body())


def test_caller_step_runs_within_the_section(
    dsn: str,  # noqa: F811
    tmp_path: Path,
    evaluator: Evaluator,
) -> None:
    async def body() -> None:
        async with rig(dsn, tmp_path, evaluator) as r:
            await reset_broker(dsn)
            vault = SubjectVault(r.env.pool, KEYRING, verifier())
            r.protocol.vault = vault
            root = tmp_path / "share"
            root.mkdir()
            url = await r.provider("files", files.create_app(root))
            await r.registry.register(files.MANIFEST, endpoint=url)
            workflow = r.interp.load(_caller())
            start = r.interp.run_start(
                workflow, {"id": "e-1", "data": {}}, trigger="manual", started_by=PERSON
            )
            run_id = await start_caller(
                vault, _person_token(), PERSON, lambda: r.env.layer.start(start)
            )
            worker = await r.worker()
            assert await r.until(worker, run_id, {"succeeded", "failed", "needs_reauth"}) == (
                "succeeded"
            )
            await vault.sweep(lambda i: _state(r, i))
            assert await vault.section(run_id) is None  # deleted at the end of the section

    run(body())


def test_step_beyond_the_section_goes_to_needs_reauth_without_switching(
    dsn: str,  # noqa: F811
    tmp_path: Path,
    evaluator: Evaluator,
) -> None:
    """T-24/T-74: a step whose deadline lies after the section is not handed
    out; the run waits in needs_reauth, the claim does not count, and only
    the person's fresh token continues it."""

    async def body() -> None:
        async with rig(dsn, tmp_path, evaluator) as r:
            await reset_broker(dsn)
            vault = SubjectVault(r.env.pool, KEYRING, verifier())
            r.protocol.vault = vault
            root = tmp_path / "share"
            root.mkdir()
            url = await r.provider("files", files.create_app(root))
            await r.registry.register(files.MANIFEST, endpoint=url)
            workflow = r.interp.load(_caller(timeout="200s"))
            start = r.interp.run_start(
                workflow, {"id": "e-1", "data": {}}, trigger="manual", started_by=PERSON
            )
            # 120 s left on the token: the section ends before the 200 s step.
            run_id = await start_caller(
                vault, _person_token(exp_in=120), PERSON, lambda: r.env.layer.start(start)
            )
            worker = await r.worker()
            assert await r.until(worker, run_id, {"needs_reauth", "succeeded"}) == "needs_reauth"
            assert not (root / "out" / "a.txt").exists()
            assert await r.env.marks(run_id) == 0
            (step,) = (await r.env.layer.run(run_id)).steps
            assert (step.status, step.attempts) == ("pending", 0)
            # No other step is handed out meanwhile (no switch to service).
            await worker.round()
            assert await r.state(run_id) == "needs_reauth"
            # The same person with a fresh, long enough token continues.
            async with vault.lock:
                await vault.deposit(run_id, _person_token(exp_in=300), PERSON)
                await r.env.layer.reauthenticated(run_id)
            assert await r.until(worker, run_id, {"succeeded", "failed"}) == "succeeded"

    run(body())


def test_run_without_custody_is_not_handed_out(
    dsn: str,  # noqa: F811
    tmp_path: Path,
    evaluator: Evaluator,
) -> None:
    async def body() -> None:
        async with rig(dsn, tmp_path, evaluator) as r:
            await reset_broker(dsn)
            r.protocol.vault = SubjectVault(r.env.pool, KEYRING, verifier())
            await r.registry.register(files.MANIFEST, endpoint="https://127.0.0.1:9")
            workflow = r.interp.load(_caller())
            start = r.interp.run_start(
                workflow, {"id": "e-1", "data": {}}, trigger="manual", started_by=PERSON
            )
            run_id = await r.env.layer.start(start)  # no subject token deposited
            worker = await r.worker()
            assert await r.until(worker, run_id, {"needs_reauth", "succeeded"}) == "needs_reauth"

    run(body())


def test_api_starts_and_continues_a_caller_run(dsn: str) -> None:  # noqa: F811
    """flow-api hands the session token to flow-control; only the person who
    started the run continues it; the token is in no stored answer."""

    async def body() -> None:
        files = {"dev-files": ConnectionBinding("dev-files", "files@1", "provider-files")}
        async with api_rig(dsn, Environment("dev", connections=files), shipped=("files",)) as r:
            await r.apply(CALLER_API)
            started = await r.http.post(
                "/api/v1/runs",
                json={"workflow": "hello-caller"},
                headers=auth("flow-user", key=str(uuid.uuid4())),
            )
            assert started.status_code == 201, started.text
            run_id = started.json()["run_id"]
            row = await r.env.pool.fetchrow(
                "SELECT person_id, section_until FROM flow_broker.subject_tokens WHERE run_id = $1",
                run_id,
            )
            assert row["person_id"] == "P-u-1"
            assert row["section_until"] > dt.datetime.now(dt.UTC)
            stored = await r.env.pool.fetch("SELECT answer::text AS a FROM flow_api.commands")
            assert all("eyJ" not in s["a"] for s in stored)
            # A service account cannot start a caller run.
            refused = await r.http.post(
                "/api/v1/runs",
                json={"workflow": "hello-caller"},
                headers=auth("flow-user", sub="svc", person="", key=str(uuid.uuid4())),
            )
            assert refused.status_code in {401, 404}, refused.text  # never started
            # The run expires; another person cannot continue it, the starter can.
            (claim,) = await r.env.layer.claim("w1", 1)
            assert claim.run_id == run_id
            await r.env.layer.token_expired(run_id, keep_lease=False)
            other = await r.http.post(
                f"/api/v1/runs/{run_id}/reauth",
                headers=auth("flow-user", sub="u-2", key=str(uuid.uuid4())),
            )
            assert other.status_code in {401, 404}, other.text
            # flow-control checks the person itself, whatever flow-api sends.
            with pytest.raises(ApiError) as refused_reauth:
                await r.api.control.send(
                    "reauth",
                    {
                        "run_id": run_id,
                        "person": "P-u-2",
                        "subject_token": _person_token(sub="u-2", person="P-u-2"),
                    },
                    "a" * 64,
                )
            assert refused_reauth.value.code == "FLOW-IDENTITY-SUBJECT-REFUSED"
            again = await r.http.post(
                f"/api/v1/runs/{run_id}/reauth",
                headers=auth("flow-user", key=str(uuid.uuid4())),
            )
            assert again.status_code == 200, again.text
            assert again.json()["state"] in {"running", "queued"}

    run(body())


def test_service_section_runs_after_the_caller_section_without_the_token(
    dsn: str,  # noqa: F811
    tmp_path: Path,
    evaluator: Evaluator,
) -> None:
    """A11 (ADR 0092): the caller step runs within the section; the declared
    service step runs although its deadline lies after the section, and the
    person's token is dropped when the service section begins."""

    async def body() -> None:
        async with rig(dsn, tmp_path, evaluator) as r:
            await reset_broker(dsn)
            vault = SubjectVault(r.env.pool, KEYRING, verifier())
            r.protocol.vault = vault
            root = tmp_path / "share"
            root.mkdir()
            url = await r.provider("files", files.create_app(root))
            await r.registry.register(files.MANIFEST, endpoint=url)
            text = _caller().replace(
                "run_as: {mode: caller}", "run_as: {mode: caller, identity: svc-flow-ops}"
            ) + (
                "    - id: later\n      type: block@1\n      as: service\n      steps:\n"
                "        - id: again\n          type: files/write_file@1\n"
                "          connection: share\n          timeout: 200s\n"
                '          input: {path: "out/b.txt", text: "later"}\n'
            )
            workflow = r.interp.load(text)
            start = r.interp.run_start(
                workflow, {"id": "e-1", "data": {}}, trigger="manual", started_by=PERSON
            )
            run_id = await start_caller(
                vault, _person_token(exp_in=120), PERSON, lambda: r.env.layer.start(start)
            )
            worker = await r.worker()
            assert await r.until(worker, run_id, {"succeeded", "failed", "needs_reauth"}) == (
                "succeeded"
            )
            assert (root / "out" / "a.txt").read_text() == "hello"
            assert (root / "out" / "b.txt").read_text() == "later"
            assert await vault.section(run_id) is None

    run(body())
