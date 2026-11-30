"""A locked service account stops its runs (FLO-28-A5, FL-17; ADR 0169).

When the identity provider refuses the account's own grant, the step gets
no token, the run halts before its first call with ``identity_revoked`` and
is never continued under another identity; the persons responsible for the
account (those who may assign it) and the submitter of the release are
told. An account Flow does not declare gets no token at all.

The exchange part needs no database; the rest needs ``FLOW_TEST_DSN``.
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from api_support import api_rig
from engine_support import DIGEST, dsn, require_dsn, run  # noqa: F401 - fixture
from interpreter_support import definition
from services_support import rig
from test_exchange import REQ, FakeIdp, _auth, _exchange, sync

from papaia_flow_interpreter.evaluator import Evaluator
from papaia_flow_providers import files
from papaia_flow_services.declared_accounts import DeclaredAccounts
from papaia_flow_services.exchange import ExchangeError, StepCredentials
from papaia_flow_services.notifications import MAIL_TITLES, TEXTS, Notifications
from papaia_flow_services.service_accounts import ServiceAccountRights


@pytest.mark.parametrize(
    ("status", "error"),
    [(401, "invalid_client"), (400, "unauthorized_client"), (400, "invalid_grant")],
)
@sync
async def test_the_idp_refusing_the_accounts_grant_is_a_revoked_identity(
    status: int, error: str
) -> None:
    idp = FakeIdp()
    idp.answer = (status, {"error": error})
    with pytest.raises(ExchangeError) as info:
        await _exchange(idp).for_service("svc-flow-demo", "provider-sql")
    assert info.value.reason == "identity_revoked"
    got = await _auth(idp).for_step(
        provider="sql",
        trust="platform",
        run_as={"mode": "service", "identity": "svc-flow-demo"},
        **REQ,
    )
    assert (got.token, got.refused) == (None, "identity_revoked")


@sync
async def test_other_refusals_of_the_idp_stay_refusals() -> None:
    idp = FakeIdp()
    idp.answer = (400, {"error": "invalid_scope"})
    with pytest.raises(ExchangeError) as info:
        await _exchange(idp).for_service("svc-flow-demo", "provider-sql")
    assert info.value.reason == "refused"


@sync
async def test_an_undeclared_account_is_handed_no_token(tmp_path: Path) -> None:
    manifest = tmp_path / "papaia-app.yaml"
    manifest.write_text(
        "exposes:\n  - id: flow.runs\n    service_accounts: [{id: svc-flow-other}]\n",
        encoding="utf-8",
    )
    idp = FakeIdp()
    idp.issue(sub="sa-1", azp="svc-flow-demo")
    auth = _auth(idp)
    auth.declared = DeclaredAccounts.read(manifest)
    got = await auth.for_step(
        provider="sql",
        trust="platform",
        run_as={"mode": "service", "identity": "svc-flow-demo"},
        **REQ,
    )
    assert (got.token, got.refused) == (None, "identity")
    assert idp.requests == []


def test_the_notice_has_its_own_built_in_text() -> None:
    for lang in ("de", "en"):
        subject, text = TEXTS["account_locked"][lang]
        assert "{w}" in subject and "{w}" in text
        assert "{w}" in MAIL_TITLES["account_locked"][lang]
    assert "Dienstkonto" in TEXTS["account_locked"]["de"][1]


@pytest.fixture(scope="module")
def evaluator() -> Iterator[Evaluator]:
    require_dsn()
    ev = Evaluator()
    try:
        yield ev
    finally:
        ev.close()


WRITE = definition(
    """
- id: write
  type: files/write_file@1
  connection: share
  input: {path: "out/a.txt", text: "hello"}
""",
    name="locked-writer",
)


class _Locked:
    """Step credentials of an account the IdP refuses (FLO-28-A5)."""

    delegations = None

    async def for_step(self, **_kw: Any) -> StepCredentials:
        return StepCredentials(refused="identity_revoked")


class _Told:
    def __init__(self) -> None:
        self.locked: list[tuple[int, str]] = []

    async def account_locked(self, run_id: int, account: str) -> None:
        self.locked.append((run_id, account))


def test_a_locked_account_halts_the_run_before_its_first_call(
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
            r.protocol.auth = _Locked()  # type: ignore[assignment]
            told = _Told()
            r.protocol.account_locked = told.account_locked
            worker = await r.worker()

            for _ in range(5):
                await worker.round()
            await worker.idle()

            view = await r.env.layer.run(run_id)
            assert (view.state, view.error_class) == ("paused", "identity_revoked")
            assert view.identity is not None and view.identity["subject"] == "svc-flow-ops"
            assert await r.env.marks(run_id) == 0
            assert not (root / "out").exists()
            assert told.locked == [(run_id, "svc-flow-ops")]

    run(body())


def test_the_persons_responsible_for_the_account_are_told(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with api_rig(dsn) as r:
            for person in ("P-dora", "P-ben", "P-gone"):
                await r.env.sql(
                    "INSERT INTO flow_directory.persons (person_id, external_id, user_name,"
                    " active, source) VALUES ($1, $1, $1, $2, 'idp')",
                    person,
                    person != "P-gone",
                )
            rights = ServiceAccountRights(r.env.pool)
            await rights.grant("svc-flow-d1", "assign", "person", "P-dora", "dev", actor="t")
            await rights.grant("svc-flow-d1", "assign", "person", "P-gone", "dev", actor="t")
            # Assigners of another environment are not responsible here.
            await rights.grant("svc-flow-d1", "assign", "person", "P-ben", "prod", actor="t")
            notices = Notifications(r.env.pool, environment="dev")
            for _ in range(2):  # told once per run
                async with r.env.pool.acquire() as con, con.transaction():
                    await notices.account_locked(
                        con,
                        run_id=9,
                        account="svc-flow-d1",
                        workflow="filing",
                        folder="demo",
                        deployment_digest=DIGEST,
                    )
            rows = await r.env.rows(
                "SELECT kind, urgency, recipients, subject, body FROM flow_api.notifications"
                " WHERE run_id = 9"
            )
            assert [(n["kind"], n["urgency"], n["recipients"]) for n in rows] == [
                ("account_locked", "action", 1)
            ]
            assert rows[0]["subject"] is None and rows[0]["body"] is None
            mine = await notices.mine("P-dora")
            assert [m["kind"] for m in mine] == ["account_locked"]
            assert await notices.mine("P-ben") == []

    run(body())
