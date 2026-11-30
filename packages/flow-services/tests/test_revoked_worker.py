"""The worker protocol hands out no step of a revoked person (FL-17,
PLT-17-A2), also for a target without an OIDC audience, where no subject
token is asked for.

Needs ``FLOW_TEST_DSN``.
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from engine_support import as_person, dsn, record_revoked, require_dsn, run  # noqa: F401 - fixture
from interpreter_support import definition
from services_support import rig

from papaia_flow_engine.interface import Claim
from papaia_flow_interpreter.evaluator import Evaluator
from papaia_flow_providers import files
from papaia_flow_services.exchange import StepCredentials

ANNA = "5f0c1e2a-1111-4222-8333-944455556666"

WRITE = definition(
    """
- id: write
  type: files/write_file@1
  connection: share
  input: {path: "out/a.txt", text: "hello"}
""",
    name="revoked-writer",
)


@pytest.fixture(scope="module")
def evaluator() -> Iterator[Evaluator]:
    require_dsn()
    ev = Evaluator()
    try:
        yield ev
    finally:
        ev.close()


class _RevokedAfterClaim:
    """The engine, with the revocation recorded on a claimed run that is
    still ``running``: the state a path that forgets to halt the run leaves
    behind. The worker protocol checks the identity itself before every
    step of a person run, not only when it asks for a subject token."""

    def __init__(self, layer: Any, pool: Any) -> None:
        self._layer = layer
        self._pool = pool

    def __getattr__(self, name: str) -> Any:
        return getattr(self._layer, name)

    async def claim(self, *args: Any, **kw: Any) -> list[Claim]:
        claims: list[Claim] = await self._layer.claim(*args, **kw)
        for claim in claims:
            await record_revoked(self._pool, claim.run_id)
        return claims


def test_a_step_to_a_secret_connection_is_not_handed_out_for_a_revoked_person(
    dsn: str,  # noqa: F811
    tmp_path: Path,
    evaluator: Evaluator,
) -> None:
    async def body() -> None:
        async with rig(dsn, tmp_path, evaluator) as r:
            root = tmp_path / "share"
            root.mkdir()
            url = await r.provider("files", files.create_app(root))
            await r.registry.register(files.MANIFEST, endpoint=url, registered_by="alice")
            run_id = await r.start(WRITE)
            await as_person(r.env.pool, run_id, ANNA)
            r.protocol.layer = _RevokedAfterClaim(r.env.layer, r.env.pool)
            worker = await r.worker()

            for _ in range(5):
                await worker.round()
            await worker.idle()

            view = await r.env.layer.run(run_id)
            assert (view.state, view.error_class) == ("paused", "identity_revoked")
            assert await r.env.marks(run_id) == 0
            assert not (root / "out").exists()

    run(body())


class _RestoreEnded:
    """Step credentials of a person whose delegation a restore ended (Ä-22):
    the delegation vault answers ``restore_revoked``."""

    delegations = None

    async def for_step(self, **_kw: Any) -> StepCredentials:
        return StepCredentials(refused="restore_revoked")


def test_a_step_after_a_restore_halts_the_run_until_a_new_grant(
    dsn: str,  # noqa: F811
    tmp_path: Path,
    evaluator: Evaluator,
) -> None:
    async def body() -> None:
        async with rig(dsn, tmp_path, evaluator) as r:
            root = tmp_path / "share"
            root.mkdir()
            url = await r.provider("files", files.create_app(root))
            await r.registry.register(files.MANIFEST, endpoint=url, registered_by="alice")
            run_id = await r.start(WRITE)
            await as_person(r.env.pool, run_id, ANNA)
            r.protocol.auth = _RestoreEnded()  # type: ignore[assignment]
            worker = await r.worker()

            for _ in range(5):
                await worker.round()
            await worker.idle()

            view = await r.env.layer.run(run_id)
            assert (view.state, view.error_class) == ("paused", "identity_revoked")
            assert await r.env.marks(run_id) == 0
            assert not (root / "out").exists()
            # The halt carries the restore mark: the person's new grant releases it.
            assert await r.env.layer.release_after_restore(ANNA) == [run_id]

    run(body())
