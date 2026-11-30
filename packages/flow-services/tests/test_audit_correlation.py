"""One row per action, correlation across the command channel, the outbox
metric (FLO-52-A1, PLT-19, PLT-64; ADR 0132).

These tests need no database; the actions on PostgreSQL are covered by
``test_platform_audit_db.py`` and the write of a step by
``test_worker_protocol.py``.
"""

from __future__ import annotations

import asyncio
import datetime as dt
import re
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest
from papaia_kit.audit import validate_event
from papaia_kit.audit.outbox import prepare_row
from starlette.types import Receive, Scope, Send

from papaia_flow_contract.metrics import Registry
from papaia_flow_contract.tls import Revocations
from papaia_flow_engine import pg as engine_pg
from papaia_flow_engine.interface import Claim, RunStart, StepPlan
from papaia_flow_engine.run_identity import RunIdentity
from papaia_flow_services import commands, control_api, governance, platform_audit
from papaia_flow_services import platform_audit as flow_audit_module
from papaia_flow_services.commands import LocalControl, RemoteControl, command_app
from papaia_flow_services.ops_metrics import ControlMetrics
from papaia_flow_services.problems import ApiError

SERVICES = Path(flow_audit_module.__file__).parent
ENGINE = Path(engine_pg.__file__).parent
DIGEST = "sha256:" + "ab12" * 16
NOW = dt.datetime(2026, 11, 23, tzinfo=dt.UTC)


@pytest.fixture
def stack() -> Iterator[None]:
    platform_audit.configure({"PAPAIA_MODE": "suite"}, program="flow-control")
    try:
        yield
    finally:
        platform_audit.reset()


# -- the ten actions of FLO-52-A1 --------------------------------------------------------


def _written_operations() -> set[str]:
    """Every action name written by the sources of the services and the
    execution layer: chain entries, hook calls and the step row."""
    found: set[str] = set()
    for path in [*SERVICES.glob("*.py"), *ENGINE.glob("*.py")]:
        text = path.read_text(encoding="utf-8")
        found |= set(re.findall(r"\"([a-z_]+(?:\.[a-z_]+)+|kill_on)\"", text))
    found |= {f"workflow.{state}_saved" for state in ("draft",)}  # built from the state
    return found


def test_flo52_a1_names_ten_actions_and_each_is_written() -> None:
    actions = platform_audit.FLO_52_A1
    assert len(actions) == 10  # noqa: PLR2004 - the ten actions of the criterion
    written = _written_operations()
    for action, operation in actions.items():
        assert operation in written, action


@pytest.mark.parametrize("action", sorted(platform_audit.FLO_52_A1))
def test_each_row_of_flo52_a1_names_person_time_object_and_version(action: str) -> None:
    operation = platform_audit.FLO_52_A1[action]
    if operation == platform_audit.STEP_CALL:
        row = platform_audit.step_call(
            provider="k2",
            action="create_note",
            effect="write",
            outcome="ok",
            run_id=41,
            step_id="note",
            identity_kind="person",
            subject="P-anna",
            writer="flow/control",
            correlation_id="c-41",
        )
        assert row is not None
        # The write: target, capability, effect, result (FLO-52-A1).
        assert row["object_ref"] == {"type": "target", "id": "k2"}
        assert (row["catalog_id"], row["effect"], row["result"]) == (
            "k2.create_note",
            "write",
            "allowed",
        )
        assert (row["role"], row["correlation_id"]) == ("caller", "c-41")
        assert row["context"] == {"run": "41", "step": "note"}
    else:
        row = platform_audit.submission(
            operation,
            object_kind="workflow",
            object_id="invoice",
            actor="P-anna",
            writer="flow/control",
            version="3",
        )
        assert row["object_ref"] == {"type": "workflow", "id": "invoice@3"}
        assert row["operation"] == operation
    assert (row["sub"], row["identity_kind"]) == ("P-anna", "person")
    assert re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\.\d{3}Z", row["time"])
    prepare_row(row, 1)
    validate_event(row | {"source_seq": 1})


@pytest.mark.parametrize(
    ("detail", "version"),
    [
        ({"version": "1.2", "release": 4}, "1.2"),
        ({"release": 41, "slot": "reviewer"}, "release-41"),
        ({"deployment": 7, "folder": "/x"}, "deployment-7"),
        ({"share": 3}, None),
        ({"version": True}, None),
        ({"version": "a b"}, None),
        ({}, None),
    ],
)
def test_the_version_of_the_object_comes_from_the_entry(
    detail: dict[str, Any], version: str | None
) -> None:
    assert platform_audit.version_of(detail) == version


def test_a_version_that_is_no_identifier_is_left_out() -> None:
    row = platform_audit.submission(
        "workflow.draft_saved",
        object_kind="workflow",
        object_id="invoice",
        actor="P-anna",
        writer="flow/api",
        version="Bearer abc",
    )
    assert row["object_ref"]["id"] == "invoice"


def test_a_run_start_names_the_run_and_its_deployment() -> None:
    row = platform_audit.submission(
        "run.started",
        object_kind="run",
        object_id="41",
        actor="P-anna",
        writer="flow/control",
        version=DIGEST,
    )
    assert row["object_ref"] == {"type": "run", "id": f"41@{DIGEST}"}
    assert row["context"] == {"run": "41"}
    prepare_row(row, 1)


def test_a_failed_action_gives_its_result_and_code() -> None:
    row = platform_audit.submission(
        "approval.decided",
        object_kind="approval_task",
        object_id="7",
        actor="P-ben",
        writer="flow/control",
        result="denied",
        error_code="FLOW-API-FORBIDDEN",
    )
    assert (row["result"], row["error_code"]) == ("denied", "FLOW-API-FORBIDDEN")
    prepare_row(row, 1)
    allowed = platform_audit.submission(
        "approval.decided",
        object_kind="approval_task",
        object_id="7",
        actor="P-ben",
        writer="flow/control",
        error_code="FLOW-API-FORBIDDEN",
    )
    assert "error_code" not in allowed


@pytest.mark.parametrize(
    ("effect", "outcome", "result"),
    [
        ("write", "ok", "allowed"),
        ("send", "forbidden", "denied"),
        ("delete", "permanent", "error"),
        ("write", "not_sent", "error"),
    ],
)
def test_a_call_of_a_step_gives_a_caller_row(effect: str, outcome: str, result: str) -> None:
    row = platform_audit.step_call(
        provider="mcp_k2",
        action="notes.create",
        effect=effect,
        outcome=outcome,
        run_id=9,
        step_id="write",
        identity_kind="service",
        subject="svc-invoice",
        writer="flow/control",
    )
    assert row is not None
    assert (row["effect"], row["result"]) == (effect, result)
    assert row["catalog_id"] == "mcp_k2.notes_create"
    assert (row["identity_kind"], row["service_account"]) == ("service", "svc-invoice")
    if result != "allowed":
        assert row["error_code"] == outcome
    prepare_row(row, 1)


def test_a_call_that_only_reads_gives_no_row() -> None:
    assert (
        platform_audit.step_call(
            provider="k2",
            action="list",
            effect="read",
            outcome="ok",
            run_id=1,
            step_id="s",
            identity_kind="person",
            subject="P-anna",
            writer="flow/control",
        )
        is None
    )


def test_the_row_of_a_call_carries_no_value_that_is_no_identifier() -> None:
    row = platform_audit.step_call(
        provider="K2 Notes",
        action="Bearer abc",
        effect="write",
        outcome="ok",
        run_id=1,
        step_id="a b",
        identity_kind="person",
        subject="line\nbreak",
        writer="flow/control",
        correlation_id="x" * 65,
    )
    assert row is not None
    text = repr(row)
    for value in ("K2 Notes", "Bearer abc", "a b", "line\nbreak", "x" * 65):
        assert value not in text
    prepare_row(row, 1)


@pytest.mark.parametrize(
    ("identity", "started_by", "kind", "subject"),
    [
        ({"identity_kind": "person", "subject": "P-anna"}, "P-anna", "person", "P-anna"),
        ({"identity_kind": "service", "subject": "svc-flow-x"}, "P-anna", "service", "svc-flow-x"),
        # A run from before the named identity: its starter decides the kind.
        (None, "P-anna|tenant", "person", "P-anna|tenant"),
        (None, "svc-flow-invoice", "service", "svc-flow-invoice"),
        (None, "service/api", "service", "service/api"),
        (None, "", "service", None),
    ],
)
def test_the_caller_of_a_call_is_the_identity_of_the_run(
    identity: dict[str, str] | None, started_by: str, kind: str, subject: str | None
) -> None:
    assert platform_audit.caller_identity(identity, started_by) == (kind, subject)


def test_a_person_of_an_old_run_is_never_hashed_as_a_client() -> None:
    kind, subject = platform_audit.caller_identity(None, "P-anna|tenant")
    row = platform_audit.step_call(
        provider="k2",
        action="create",
        effect="write",
        outcome="ok",
        run_id=1,
        step_id="s",
        identity_kind=kind,
        subject=subject,
        writer="flow/control",
    )
    assert row is not None
    assert (row["identity_kind"], row["sub"]) == ("person", "P-anna|tenant")


class _Forwarding:
    writer = "flow/control"


class _NoTarget:
    async def run(self, _run_id: int) -> Any:
        raise AssertionError("a refused call is never looked up")


def test_a_call_refused_before_it_was_handed_out_gives_no_row(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(platform_audit, "forwarder", _Forwarding)
    protocol = object.__new__(control_api.WorkerProtocol)
    protocol.layer = _NoTarget()  # type: ignore[assignment]

    async def target(_plan: Any) -> Any:
        raise AssertionError("a refused call is never resolved")

    protocol._target = target  # type: ignore[method-assign,assignment]
    written: list[Any] = []

    async def record(_pool: Any, row: Any) -> None:
        written.append(row)

    monkeypatch.setattr(platform_audit, "record_step_call", record)
    claim = Claim(
        run_id=3,
        idx=0,
        step_id="write",
        fence=1,
        attempt=1,
        repeatability="at_most_once",
        worker="w",
        lease_until=NOW,
        deadline=NOW,
        plan=StepPlan(id="write"),
    )
    asyncio.run(protocol._audit_call(claim, "permanent", refused="FLOW-LINK-NOT-ACTIVE"))
    assert written == []


# -- one row per governed command ---------------------------------------------------------


def _control() -> LocalControl:
    control = object.__new__(LocalControl)
    control.pool = None
    return control


@pytest.fixture
def entries(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    seen: list[dict[str, Any]] = []

    async def append(_con: Any, action: str, **kw: Any) -> int:
        seen.append({"action": action, **kw})
        return len(seen)

    monkeypatch.setattr(governance, "append", append)
    return seen


def _rows(entries: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [e for e in entries if e.get("forward", True)]


def test_a_governed_command_gives_one_row(entries: list[dict[str, Any]]) -> None:
    control = _control()

    async def handler(_args: dict[str, Any]) -> dict[str, Any]:
        return {"ok": True}

    args = {"task": 7, "actor": "P-anna"}
    asyncio.run(control._governed("decide_approval", args, "a" * 64, handler))
    phases = [e["detail"]["phase"] for e in entries]
    assert phases == ["requested", "done"]  # the chain keeps both
    rows = _rows(entries)
    assert len(rows) == 1
    assert rows[0]["action"] == "approval.decided"
    assert rows[0].get("result") is None


def test_a_failed_command_gives_one_row_with_its_code(entries: list[dict[str, Any]]) -> None:
    control = _control()

    async def refused(_args: dict[str, Any]) -> dict[str, Any]:
        raise ApiError("FLOW-API-FORBIDDEN", "not assigned")

    with pytest.raises(ApiError):
        asyncio.run(
            control._governed("decide_approval", {"task": 7, "actor": "P-ben"}, "b" * 64, refused)
        )
    rows = _rows(entries)
    assert len(rows) == 1
    assert (rows[0]["result"], rows[0]["error_code"]) == ("denied", "FLOW-API-FORBIDDEN")


def test_an_unexpected_failure_still_gives_one_row_with_error(
    entries: list[dict[str, Any]],
) -> None:
    control = _control()

    async def broken(_args: dict[str, Any]) -> dict[str, Any]:
        raise RuntimeError("connection lost")

    with pytest.raises(RuntimeError):
        asyncio.run(
            control._governed("decide_approval", {"task": 7, "actor": "P-eva"}, "e" * 64, broken)
        )
    assert [e["detail"]["phase"] for e in entries] == ["requested", "failed"]
    rows = _rows(entries)
    assert len(rows) == 1
    assert (rows[0]["result"], rows[0]["error_code"]) == ("error", commands.INTERNAL_ERROR)
    assert "connection lost" not in str(rows[0])  # no free text of the exception


def test_the_kill_switch_row_is_the_one_of_the_execution_layer(
    entries: list[dict[str, Any]],
) -> None:
    control = _control()

    async def handler(_args: dict[str, Any]) -> dict[str, Any]:
        return {"on": True}

    args = {"scope": "folder:/x", "on": True, "actor": "P-dora"}
    asyncio.run(control._governed("kill_switch", args, "c" * 64, handler))
    assert "kill_switch" in commands.ROW_BY_HANDLER
    assert _rows(entries) == []  # kill_on of the layer is the row (FLO-52-A1)


def test_activating_a_release_gives_the_row_of_the_deployment_only() -> None:
    text = (SERVICES / "releases.py").read_text(encoding="utf-8")
    entry = text[text.index('"release.activated"') :]
    assert "forward=False" in entry[: entry.index(")\n")]


# -- the command channel ------------------------------------------------------------------


class _Peer:
    """The client certificate ``service/api`` the TLS layer would show."""

    def __init__(self, app: Any) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        cert = {
            "subjectAltName": (("DNS", "api.service.flow.internal"),),
            "serialNumber": "01",
            "notAfter": "Jan  1 00:00:00 2099 GMT",
        }
        scope.setdefault("extensions", {})["tls"] = {"papaia.peer": cert}
        await self.app(scope, receive, send)


class _Seen:
    """flow-control as far as the channel goes: what the rows would carry."""

    def __init__(self) -> None:
        self.asked: list[tuple[str | None, str | None, str | None]] = []
        self.links = None

    async def send(self, name: str, args: dict[str, Any], command_id: str) -> Any:
        row = platform_audit.submission(
            "approval.decided",
            object_kind="approval_task",
            object_id="7",
            actor="P-anna",
            writer="flow/control",
        )
        self.asked.append((row["correlation_id"], row["azp"], platform_audit.current_correlation()))
        return {"ok": True}


def _channel(seen: _Seen) -> RemoteControl:
    app = command_app(seen, Revocations(None))  # type: ignore[arg-type]
    transport = httpx.ASGITransport(app=_Peer(app))
    return RemoteControl(httpx.AsyncClient(transport=transport), "http://control")


def test_correlation_id_and_azp_cross_the_command_channel() -> None:
    seen = _Seen()

    async def body() -> None:
        control = _channel(seen)
        with platform_audit.request(correlation_id="c0a8-4e2f-91", azp="papaia-studio"):
            await control.send("decide_approval", {"task": 7}, "d" * 64)
        await control.send("decide_approval", {"task": 7}, "e" * 64)

    asyncio.run(body())
    assert seen.asked[0] == ("c0a8-4e2f-91", "papaia-studio", "c0a8-4e2f-91")
    # Without a request the command gets a new id and Flow's own client.
    lonely, azp, _ = seen.asked[1]
    assert re.fullmatch(r"[0-9a-f-]{36}", lonely or "")
    assert azp == "flow"


class _Refusing(_Seen):
    async def send(self, name: str, args: dict[str, Any], command_id: str) -> Any:
        refused = ApiError("FLOW-API-FORBIDDEN", "not assigned")
        refused.audited = name == "decide_approval"
        raise refused


def test_a_refusal_with_its_row_in_flow_control_is_not_written_twice() -> None:
    async def body() -> None:
        control = _channel(_Refusing())
        for name, audited in (("decide_approval", True), ("submit_release", False)):
            with pytest.raises(ApiError) as caught:
                await control.send(name, {}, "f" * 64)
            assert caught.value.audited is audited
            assert caught.value.code == "FLOW-API-FORBIDDEN"

    asyncio.run(body())


@pytest.mark.parametrize(
    "headers",
    [
        {"X-Papaia-Correlation-Id": "a b", "X-Flow-Azp": "Bearer abc"},
        {"X-Papaia-Correlation-Id": "x" * 65, "X-Flow-Azp": "sk-" + "a" * 24},
        {"X-Papaia-Correlation-Id": "AKIA" + "A" * 16, "X-Flow-Service": "a b"},
    ],
)
def test_values_on_the_channel_that_do_not_hold_are_replaced(headers: dict[str, str]) -> None:
    taken = platform_audit.from_channel({k.lower(): v for k, v in headers.items()})
    assert taken["correlation_id"] not in headers.values()
    assert re.fullmatch(r"[0-9a-f-]{36}", taken["correlation_id"] or "")
    assert taken["azp"] is None
    assert taken["service"] is None


def test_the_channel_carries_nothing_outside_a_request() -> None:
    assert platform_audit.channel_headers() == {}
    with platform_audit.request(correlation_id="abc-1", azp="flow-console", service="svc-ci"):
        assert platform_audit.channel_headers() == {
            "X-Papaia-Correlation-Id": "abc-1",
            "X-Flow-Azp": "flow-console",
            "X-Flow-Service": "svc-ci",
        }


def test_a_run_keeps_the_correlation_id_of_its_start() -> None:
    identity = RunIdentity(trigger="manual", identity_kind="person", subject="P-anna")
    start = RunStart(
        "invoice",
        "/x",
        DIGEST,
        started_by="P-anna",
        run_mode="caller",
        identity=identity,
        correlation_id="c0a8-4e2f-91",
    )
    assert start.correlation_id == "c0a8-4e2f-91"
    for bad in ("a b", "x" * 65, "", "abc\n"):
        with pytest.raises(ValueError, match="correlation_id"):
            RunStart(
                "invoice",
                "/x",
                DIGEST,
                started_by="P-anna",
                run_mode="caller",
                identity=identity,
                correlation_id=bad,
            )


# -- the outbox metric --------------------------------------------------------------------


class _Con:
    def __init__(self, present: bool, depth: int = 0, age: float = 0.0) -> None:
        self.present, self.depth, self.age = present, depth, age

    async def fetch(self, sql: str, *_args: Any) -> list[tuple[Any, ...]]:
        if "to_regclass" in sql:
            return [(self.present,)]
        return [(self.depth, self.age)]


def test_the_outbox_metric_counts_rows_and_the_age_of_the_oldest() -> None:
    metrics = ControlMetrics(None, Registry())

    async def body() -> None:
        await metrics._audit_outbox(_Con(True, 12, 95.5))
        assert metrics.outbox_depth.values[()] == 12  # noqa: PLR2004
        assert metrics.outbox_age.values[()] == 95.5  # noqa: PLR2004
        await metrics._audit_outbox(_Con(False))
        assert metrics.outbox_depth.values[()] == 0
        assert metrics.outbox_age.values[()] == 0

    asyncio.run(body())


def test_the_outbox_metric_names_no_person() -> None:
    registry = Registry()
    ControlMetrics(None, registry)
    for name in ("flow_audit_outbox_depth", "flow_audit_outbox_oldest_seconds"):
        assert registry.metrics[name].labels == ()
