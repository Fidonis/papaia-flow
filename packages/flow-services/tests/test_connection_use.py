"""Stored connections are used, never shown, from one source (FL-34, FL-17;
FLO-33, PLT-53; ADR 0158).

At the claim of a step, flow-control checks that the connection of the step
is still shared with the identity of the run before anything is handed out:
a stored secret of Flow's own store only while a right of use names the run's
person, one of their groups or the run's service identity; an account of the
connection registry only in runs of the person who owns it, and only while
the registry hands it over. A withdrawn sharing halts the run before the step
(``connection_withdrawn``); a registry that does not answer fails the step
with ``upstream_unavailable`` and nothing falls back to Flow's own store.

The rule and the registry tests need no database (the registry is the
stand-in of ``test_registry_secrets``); the protocol and store tests need
``FLOW_TEST_DSN`` (``make test-db``).
"""

from __future__ import annotations

import logging
from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from api_support import reset_access
from engine_support import dsn, require_dsn, run  # noqa: F401
from interpreter_support import definition
from papaia_connect.client import ConnectClient
from services_support import rig
from test_registry_secrets import ANNA, BERT, PASSWORD, Builtin, Registry, _link, _store

from papaia_flow_interpreter.evaluator import Evaluator
from papaia_flow_providers import files
from papaia_flow_services import run_view, secret_store
from papaia_flow_services.connection_use import (
    REFUSED,
    UNAVAILABLE,
    WITHDRAWN,
    ConnectionUse,
    Verdict,
)
from papaia_flow_services.connections import UseRights
from papaia_flow_services.control_api import delivery_refusal
from papaia_flow_services.secret_refs import RedemptionRefusedError, SecretReferences
from papaia_flow_services.secret_store import RegistryLink, RegistrySecrets, SecretError

SERVICE = "svc-flow-ops"


class Rights:
    """Rights of use as the store answers them: (connection, kind, subject)."""

    def __init__(self, *granted: tuple[str, str, str]) -> None:
        self.granted = set(granted)
        self.asked: list[tuple[str, str, str]] = []

    async def __call__(self, connection: str, kind: str, subject: str) -> bool:
        self.asked.append((connection, kind, subject))
        return (connection, kind, subject) in self.granted


class NoSecrets(Builtin):
    async def names(self, connection: str) -> list[dict[str, Any]]:
        return []


def _use(
    rights: Rights,
    *,
    links: dict[str, RegistryLink] | None = None,
    reg: Registry | None = None,
    secrets: Any = None,
) -> ConnectionUse:
    store, _ = _store(reg or Registry(), links or {})
    if secrets is not None:
        store.fallback = secrets

    async def link_of(connection: str) -> RegistryLink | None:
        return (links or {}).get(connection)

    return ConnectionUse(store, link_of, rights)


# -- the rule -----------------------------------------------------------------------------


def test_a_connection_without_secrets_needs_no_sharing() -> None:
    """Targets of the catalog work with the exchanged token; nothing is stored."""
    rights = Rights()

    async def body() -> None:
        use = _use(rights, secrets=NoSecrets())
        assert await use.verdict("api", "person", ANNA) == Verdict("", secrets=False)
        assert rights.asked == []

    run(body())


def test_a_stored_secret_is_used_only_while_it_is_shared_with_the_run() -> None:
    """FLO-33-A2: sharing withdrawn, the next step of the run halts."""
    rights = Rights(("crm", "person", ANNA), ("crm", "service", SERVICE))

    async def body() -> None:
        use = _use(rights)
        assert await use.verdict("crm", "person", ANNA) == Verdict("", secrets=True)
        assert await use.verdict("crm", "service", SERVICE) == Verdict("", secrets=True)
        assert (await use.verdict("crm", "person", BERT)).reason == WITHDRAWN
        rights.granted.discard(("crm", "person", ANNA))
        assert (await use.verdict("crm", "person", ANNA)).reason == WITHDRAWN
        # A run without a named identity uses no stored secret at all.
        assert (await use.verdict("crm", None, None)).reason == WITHDRAWN

    run(body())


def test_a_registry_account_is_used_only_in_runs_of_its_person() -> None:
    """PLT-53-A4: Ben names Anna's connection in a workflow; Flow refuses it
    before it asks the registry, whatever rights of use exist in Flow."""
    reg = Registry()
    rights = Rights(("mail", "person", BERT), ("mail", "service", SERVICE))

    async def body() -> None:
        use = _use(rights, links={"mail": _link()}, reg=reg)
        assert (await use.verdict("mail", "person", BERT)).reason == WITHDRAWN
        assert (await use.verdict("mail", "service", SERVICE)).reason == WITHDRAWN
        assert reg.uses == [] and reg.listings == []
        assert await use.verdict("mail", "person", ANNA) == Verdict("", secrets=True)
        assert reg.listings == [{"person": ANNA}]
        assert reg.uses == []  # asked without a hand-over: no use in the registry's journal
        assert rights.asked == []  # the registry is the place where the account is shared

    run(body())


@pytest.mark.parametrize(
    "reg",
    [
        Registry(refusal="CONNECT-NOT-ALLOWED"),
        Registry(refusal="CONNECT-CONSENT-MISSING"),
        Registry(mandate=False),
        Registry(owner=BERT),
    ],
    ids=["not-allowed", "consent-missing", "no-mandate", "not-owner"],
)
def test_a_refusal_of_the_registry_halts_the_run(reg: Registry) -> None:
    """FLO-33-A4: the registry does not let Flow use the account, not only
    Flow refuses it; nothing is handed over."""

    async def body() -> None:
        use = _use(Rights(), links={"mail": _link()}, reg=reg)
        assert (await use.verdict("mail", "person", ANNA)).reason == WITHDRAWN
        assert len(reg.listings) == 1
        assert reg.uses == []

    run(body())


def test_another_refusal_of_the_registry_fails_the_step_as_a_connection_error() -> None:
    """Neither withdrawn nor unavailable: the step does not go on (it used to)."""
    reg = Registry(status=400, refusal="CONNECT-INVALID")

    async def body() -> None:
        use = _use(Rights(), links={"mail": _link()}, reg=reg)
        assert (await use.verdict("mail", "person", ANNA)).reason == REFUSED

    run(body())


def test_a_linked_connection_without_the_registry_is_unavailable() -> None:
    """PLT-53-A4 (rule): without the registry there are no stored credentials
    for a linked connection and no fallback to Flow's own store."""
    builtin = Builtin()

    async def link_of(connection: str) -> RegistryLink | None:
        return _link() if connection == "mail" else None

    async def body() -> None:
        use = ConnectionUse(builtin, link_of, Rights(("crm", "person", ANNA)))
        assert (await use.verdict("mail", "person", ANNA)).reason == UNAVAILABLE
        assert await use.verdict("crm", "person", ANNA) == Verdict("", secrets=True)
        assert builtin.reads == []

    run(body())


def test_a_link_without_consent_of_its_person_halts_the_run() -> None:
    reg = Registry(owner=BERT)

    async def body() -> None:
        links = {"mail": _link(BERT, created_by=ANNA, data_owner=None)}
        use = _use(Rights(), links=links, reg=reg)
        assert (await use.verdict("mail", "person", BERT)).reason == WITHDRAWN
        assert reg.uses == [] and reg.listings == []

    run(body())


@pytest.mark.parametrize("failure", ["down", "keys", "garbled"])
def test_a_registry_that_does_not_answer_fails_the_step_without_fallback(failure: str) -> None:
    """PLT-53-A3: ``upstream_unavailable``; no module falls back to a store of
    its own with the same credentials."""
    reg = {
        "down": Registry(down=True),
        "keys": Registry(status=503, refusal="CONNECT-KEYS"),
        "garbled": Registry(status=500, refusal=""),
    }[failure]

    async def body() -> None:
        builtin = Builtin()
        use = _use(Rights(), links={"mail": _link()}, reg=reg, secrets=builtin)
        assert (await use.verdict("mail", "person", ANNA)).reason == UNAVAILABLE
        assert builtin.reads == []

    run(body())


def test_the_secret_is_in_no_answer_error_or_log(caplog: pytest.LogCaptureFixture) -> None:
    """FLO-33-A1 (module part): the value of a registry account and of a stored
    secret is in no verdict, name list, error text or log line, whatever the
    outcome; only the provider's redemption opens it."""
    caplog.set_level(logging.DEBUG)
    seen: list[str] = []

    async def body() -> None:
        for reg in (
            Registry(),
            Registry(refusal="CONNECT-NOT-ALLOWED"),
            Registry(host="evil.example.test"),
            Registry(status=503, refusal="CONNECT-KEYS"),
        ):
            use = _use(Rights(("crm", "person", ANNA)), links={"mail": _link()}, reg=reg)
            store = use.secrets
            assert isinstance(store, RegistrySecrets)
            for connection in ("mail", "crm"):
                seen.append(repr(await use.verdict(connection, "person", ANNA)))
                try:
                    seen.append(repr(await store.names(connection)))
                    seen.append(repr(await store.read(connection, "password")))
                except SecretError as exc:
                    seen.append(str(exc))
                    seen.append(repr(exc))

    run(body())
    seen.extend(r.getMessage() for r in caplog.records)
    assert seen and all(PASSWORD not in s and "from-the-built-in-store" not in s for s in seen)
    assert any("Secret(***)" in s for s in seen)


def test_the_hand_over_is_opened_by_the_client_of_the_registry() -> None:
    """PLT-53-A2: Flow carries no code of its own for the sealed hand-over."""
    source = Path(secret_store.__file__).read_text("utf-8")
    assert "hpke" not in source and "mlkem" not in source
    store, _ = _store(Registry(), {"mail": _link()})
    assert isinstance(store.client, ConnectClient)
    assert store.client.service == "flow"


# -- where the credentials are released ----------------------------------------------------


def _refs(use: ConnectionUse, subscribers: dict[str, tuple[str | None, str | None]]) -> Any:
    """The redemption side, without a database: only the sharing is asked."""

    async def view(run_id: int) -> Any:
        identity = {"trigger": "manual", "identity_kind": "person", "subject": ANNA}
        return SimpleNamespace(identity=identity, run_mode="caller", started_by=ANNA)

    async def subscriber(subscription: str) -> tuple[str | None, str | None]:
        return subscribers.get(subscription, (None, None))

    return SecretReferences(
        None,  # no database: only the sharing is asked
        use.secrets,  # type: ignore[arg-type]
        (),
        _no_bindings,
        None,  # type: ignore[arg-type]
        frozenset(),
        None,  # type: ignore[arg-type]
        runs=view,
        use=use,
        subscriber=subscriber,
    )


async def _no_bindings() -> dict[str, Any]:
    return {}


def _row(connection: str, *, run_id: int | None = None, subscription: str | None = None) -> Any:
    step = None if run_id is None else "write"
    return {
        "run_id": run_id,
        "step_id": step,
        "subscription": subscription,
        "connection": connection,
    }


async def _refusal(refs: Any, row: Any) -> str:
    with pytest.raises(RedemptionRefusedError) as refused:
        await refs.sharing(row)
    return refused.value.reason


def test_a_trigger_never_redeems_the_registry_account_of_a_person() -> None:
    """PLT-53-A4 by a trigger: Ben's workflow subscribes with Anna's linked
    connection. Its runs act as its service account, so the poll or the
    lease of the subscription gets nothing, and the registry is not asked."""
    reg = Registry()

    async def body() -> None:
        use = _use(Rights(("mail", "service", SERVICE)), links={"mail": _link()}, reg=reg)
        refs = _refs(use, {"ben.inbox": ("service", SERVICE), "ben.none": (None, None)})
        for sub in ("ben.inbox", "ben.none"):
            assert await _refusal(refs, _row("mail", subscription=sub)) == WITHDRAWN
        # No reference is issued for the poll either, so the registry is not
        # asked for a hand-over that nobody may redeem.
        poll = {"epoch": 1, "connection": "mail", "provider": "imap", "trust": "operator"}
        refs.egress_enforced = frozenset({"imap"})
        assert await refs.issue_for_poll(subscription="ben.inbox", **poll) is None
        assert reg.uses == [] and reg.listings == []

    run(body())


def test_a_trigger_stops_getting_credentials_once_the_right_of_use_is_revoked() -> None:
    """FLO-33-A2 for triggers: a revoked right of use stops the next poll or
    connection setup of the subscription, not only the steps of runs."""
    rights = Rights(("crm", "service", SERVICE))

    async def body() -> None:
        refs = _refs(_use(rights), {"wf.poll": ("service", SERVICE)})
        await refs.sharing(_row("crm", subscription="wf.poll"))
        rights.granted.clear()
        assert await _refusal(refs, _row("crm", subscription="wf.poll")) == WITHDRAWN
        # A trigger whose workflow names no identity gets no stored secret.
        assert await _refusal(refs, _row("crm", subscription="wf.unknown")) == WITHDRAWN
        # Settings of a connection without credentials still go out.
        refs.use.secrets.fallback = NoSecrets()
        await refs.sharing(_row("crm", subscription="wf.unknown"))

    run(body())


def test_a_step_reference_is_redeemed_only_while_shared_with_the_run() -> None:
    """The claim asked already; the redemption asks again with the identity of
    the run, so a sharing withdrawn in between hands nothing over."""
    rights = Rights(("crm", "person", ANNA))
    reg = Registry()

    async def body() -> None:
        refs = _refs(_use(rights, links={"mail": _link()}, reg=reg), {})
        await refs.sharing(_row("crm", run_id=7))
        await refs.sharing(_row("mail", run_id=7))
        rights.granted.clear()
        assert await _refusal(refs, _row("crm", run_id=7)) == WITHDRAWN
        reg.mandate = False
        assert await _refusal(refs, _row("mail", run_id=7)) == WITHDRAWN
        reg.down = True
        assert await _refusal(refs, _row("mail", run_id=7)) == UNAVAILABLE
        assert reg.uses == []

    run(body())


def test_a_notification_is_sent_with_credentials_only_as_the_service() -> None:
    """A channel is configured by administrators, but the rule is the same:
    a delivery acts as the service identity, so a registry account of a
    person is never used for it and a stored secret needs a right of use of
    that service."""
    reg = Registry()

    async def body() -> None:
        use = _use(Rights(("crm", "service", SERVICE)), links={"mail": _link()}, reg=reg)
        assert await delivery_refusal(use, "mail", SERVICE) == WITHDRAWN
        assert await delivery_refusal(use, "crm", SERVICE) == ""
        assert await delivery_refusal(use, "crm", "svc-flow-other") == WITHDRAWN
        assert await delivery_refusal(None, "crm", SERVICE) == ""
        assert reg.uses == [] and reg.listings == []

    run(body())


def test_a_registry_account_named_for_another_identity_cannot_wait_for_sharing() -> None:
    """Sharing again cannot hand Anna's account to a service or to Ben, so
    such a step fails instead of waiting for ever (ADR 0158)."""

    async def body() -> None:
        use = _use(Rights(), links={"mail": _link()})
        for kind, subject in (("service", SERVICE), ("person", BERT), (None, None)):
            assert (await use.verdict("mail", kind, subject)).final
        assert not (await use.verdict("mail", "person", ANNA)).final
        assert not (await use.verdict("crm", "person", BERT)).final

    run(body())


# -- at the claim (database) ----------------------------------------------------------------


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
  timeout: 30s
  input: {path: "out/a.txt", text: "hello"}
"""
)


class Fixed:
    """A verdict of the rule, as the claim sees it."""

    def __init__(self, reason: str, *, final: bool = False) -> None:
        self.reason = reason
        self.final = final
        self.asked: list[tuple[str, str | None, str | None]] = []

    async def verdict(self, connection: str, kind: str | None, subject: str | None) -> Verdict:
        self.asked.append((connection, kind, subject))
        return Verdict(self.reason, secrets=True, final=self.final)


def test_withdrawn_sharing_halts_the_run_before_the_step(
    dsn: str,  # noqa: F811
    tmp_path: Path,
    evaluator: Evaluator,
) -> None:
    """FLO-33-A2, FL-17: nothing is called; the run waits before the step and
    goes on once the connection is shared again."""

    async def body() -> None:
        async with rig(dsn, tmp_path, evaluator) as r:
            root = tmp_path / "share"
            root.mkdir()
            url = await r.provider("files", files.create_app(root))
            await r.registry.register(files.MANIFEST, endpoint=url)
            rule = Fixed(WITHDRAWN)
            r.protocol.connection_use = rule
            worker = await r.worker()
            run_id = await r.start(WRITE)
            assert await r.until(worker, run_id, {"paused", "failed", "succeeded"}) == "paused"
            assert (await r.env.layer.journal(run_id))[-1].cause == WITHDRAWN
            # FLO-33-A2: the run view says why, in plain words.
            view = await r.env.layer.run(run_id)
            assert view.hold_cause == WITHDRAWN
            shown = run_view.decorate(
                {"steps": [{"id": s.id} for s in view.steps]},
                view,
                names={},
                effects={},
                actions=(),
            )
            assert shown["problem"]["code"] == "FLOW-CONNECTION-WITHDRAWN"
            assert shown["problem"]["step"] == "write"
            assert await r.env.marks(run_id) == 0
            assert not (root / "out").exists()
            assert rule.asked == [("share", "service", SERVICE)]
            # Not yet due: a run halted just now stays where it is.
            assert await r.env.layer.release_withdrawn(after_s=3600) == 0
            rule.reason = ""
            assert await r.env.layer.release_withdrawn(after_s=0) == 1
            assert (await r.env.layer.run(run_id)).hold_cause is None
            assert await r.until(worker, run_id, {"failed", "succeeded"}) == "succeeded"
            assert (root / "out" / "a.txt").read_text() == "hello"

    run(body())


def test_a_registry_account_named_for_another_identity_fails_the_step(
    dsn: str,  # noqa: F811
    tmp_path: Path,
    evaluator: Evaluator,
) -> None:
    """A run that sharing again cannot help does not wait and is not put back
    every 300 s: the step fails with ``FLOW-CONNECTION-WITHDRAWN``; nothing
    is sent."""

    async def body() -> None:
        async with rig(dsn, tmp_path, evaluator) as r:
            root = tmp_path / "share"
            root.mkdir()
            url = await r.provider("files", files.create_app(root))
            await r.registry.register(files.MANIFEST, endpoint=url)
            r.protocol.connection_use = Fixed(WITHDRAWN, final=True)
            worker = await r.worker()
            run_id = await r.start(WRITE)
            assert await r.until(worker, run_id, {"paused", "failed", "succeeded"}) == "failed"
            view = await r.env.layer.run(run_id)
            assert view.error_code == "FLOW-CONNECTION-WITHDRAWN"
            assert view.steps[0].error["detail"]["class"] == WITHDRAWN
            assert await r.env.layer.release_withdrawn(after_s=0) == 0
            assert not (root / "out").exists()

    run(body())


def test_a_registry_outage_fails_the_step_with_upstream_unavailable(
    dsn: str,  # noqa: F811
    tmp_path: Path,
    evaluator: Evaluator,
) -> None:
    """PLT-53-A3: the step fails with ``upstream_unavailable``; nothing is sent."""

    async def body() -> None:
        async with rig(dsn, tmp_path, evaluator) as r:
            root = tmp_path / "share"
            root.mkdir()
            url = await r.provider("files", files.create_app(root))
            await r.registry.register(files.MANIFEST, endpoint=url)
            r.protocol.connection_use = Fixed(UNAVAILABLE)
            worker = await r.worker()
            run_id = await r.start(WRITE)
            assert await r.until(worker, run_id, {"paused", "failed", "succeeded"}) == "failed"
            view = await r.env.layer.run(run_id)
            assert view.error_code == "FLOW-UPSTREAM-UNAVAILABLE"
            assert view.steps[0].error["detail"]["class"] == UNAVAILABLE
            assert not (root / "out").exists()

    run(body())


def test_rights_of_use_name_the_person_their_groups_or_the_service(
    dsn: str,  # noqa: F811
    tmp_path: Path,
    evaluator: Evaluator,
) -> None:
    async def body() -> None:
        async with rig(dsn, tmp_path, evaluator) as r:
            await reset_access(dsn)
            pool = r.env.pool
            await pool.execute(
                "INSERT INTO flow_directory.persons"
                " (person_id, external_id, user_name, active, source)"
                " VALUES ($1, $1, $1, true, 'idp')",
                BERT,
            )
            await pool.execute(
                "INSERT INTO flow_directory.memberships (person_id, group_name) VALUES ($1, $2)",
                BERT,
                "sales",
            )
            rights = UseRights(pool)
            anna = await rights.grant("crm", "person", ANNA, "prod", actor="adm1")
            await rights.grant("crm", "group", "sales", "prod", actor="adm1")
            await rights.grant("crm", "service", SERVICE, "dev", actor="adm1")
            assert await rights.shared("crm", "person", ANNA, "prod")
            assert await rights.shared("crm", "person", BERT, "prod")  # through the group
            assert not await rights.shared("crm", "person", "someone", "prod")
            assert not await rights.shared("crm", "service", SERVICE, "prod")
            assert await rights.shared("crm", "service", SERVICE, "dev")
            assert not await rights.shared("crm", "service", ANNA, "prod")  # kinds stay apart
            assert not await rights.shared("other", "person", ANNA, "prod")
            await rights.revoke(anna, actor="adm1")
            assert not await rights.shared("crm", "person", ANNA, "prod")

    run(body())


def test_a_direct_right_of_a_person_no_longer_active_is_not_shared(
    dsn: str,  # noqa: F811
    tmp_path: Path,
    evaluator: Evaluator,
) -> None:
    """A person the directory marks inactive loses a direct right of use as
    well as the rights of their groups (FLO-33-A2, ADR 0158)."""

    async def body() -> None:
        async with rig(dsn, tmp_path, evaluator) as r:
            await reset_access(dsn)
            pool = r.env.pool
            await pool.execute(
                "INSERT INTO flow_directory.persons"
                " (person_id, external_id, user_name, active, source)"
                " VALUES ($1, $1, $1, true, 'idp')",
                BERT,
            )
            rights = UseRights(pool)
            await rights.grant("crm", "person", BERT, "prod", actor="adm1")
            assert await rights.shared("crm", "person", BERT, "prod")
            await pool.execute(
                "UPDATE flow_directory.persons SET active = false WHERE person_id = $1", BERT
            )
            assert not await rights.shared("crm", "person", BERT, "prod")

    run(body())
