"""Audit over the platform audit only (FLO-52, PLT-19, PLT-64; ADR 0132).

In the stack Flow hands every audit row to the audit writer of the platform
and has no route that reads audit rows; standalone keeps its own reading.
These tests need no database; the outbox on PostgreSQL is covered by
``test_platform_audit_db.py``.
"""

from __future__ import annotations

import asyncio
import base64
import json
import re
from collections.abc import Collection
from importlib import resources
from pathlib import Path
from typing import Any

import httpx
import pytest
from papaia_kit.audit import validate_event
from papaia_kit.audit.outbox import OutboxStatements, outbox_ddl, prepare_row
from starlette.applications import Starlette

from papaia_flow_access.matrix import Action
from papaia_flow_engine.interface import AuditRow
from papaia_flow_services import api as flow_api
from papaia_flow_services import platform_audit
from papaia_flow_services.api import OPS_BY_NAME, PREFIX, FlowApi, error_response, openapi
from papaia_flow_services.oidc import Principal
from papaia_flow_services.problems import ApiError

SRC = Path(flow_api.__file__).parent
ADMIN = Principal(subject="u-adm", roles=frozenset({"flow-admin"}), person_id="P-adm")
CEM = Principal(subject="u-cem", roles=frozenset({"flow-user"}), person_id="P-cem")


def _api(stack: bool) -> FlowApi:
    """An API without its stores: the refusal of a read route in the stack
    comes before any of them is asked."""
    api = object.__new__(FlowApi)
    api.stack = stack
    api.limits = None
    api.connections = None
    return api


# -- mode ------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("env", "stack"),
    [
        ({}, False),
        ({"PAPAIA_MODE": ""}, False),
        ({"PAPAIA_MODE": "standalone"}, False),
        ({"PAPAIA_MODE": "suite"}, True),
        ({"PAPAIA_MODE": " suite "}, True),
    ],
)
def test_the_stack_is_the_mode_suite(env: dict[str, str], stack: bool) -> None:
    assert platform_audit.stack_mode(env) is stack


def test_an_unknown_mode_stops_the_start() -> None:
    # A typing error must not silently turn the stack into a standalone Flow
    # that reads its own audit rows.
    with pytest.raises(platform_audit.ModeError):
        platform_audit.stack_mode({"PAPAIA_MODE": "Suite!"})


# -- no read route in the stack (FLO-52-A6 as changed, PLT-64-A1) ------------------------


def test_the_read_route_answers_forbidden_or_not_found_in_the_stack() -> None:
    async def body() -> None:
        api = _api(stack=True)
        for who in (ADMIN, CEM):
            with pytest.raises(ApiError) as refused:
                await api.invoke(OPS_BY_NAME["list_audit"], who, {}, {}, {}, None)
            assert refused.value.status == 404  # noqa: PLR2004
            answer = json.loads(bytes(error_response(refused.value).body))
            assert answer["class"] == "forbidden_or_not_found"
            assert answer["code"] == "FLOW-API-NOT-FOUND"
            # No word on whether rows exist, and none of them.
            assert answer["detail"] == ""

    asyncio.run(body())


def test_the_read_route_answers_over_http_in_the_stack() -> None:
    async def body() -> None:
        api = _api(stack=True)

        async def signed_in(_request: Any, _surface: str = "") -> Principal:
            return ADMIN

        api.authenticate = signed_in  # type: ignore[method-assign,assignment]
        app = Starlette(routes=api.routes())
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://flow") as http:
            for path in ("/audit", "/audit?run=1"):
                answer = await http.get(PREFIX + path)
                assert answer.status_code == 404, path  # noqa: PLR2004
                assert answer.headers["content-type"] == "application/problem+json"
                assert answer.json()["class"] == "forbidden_or_not_found"
            described = (await http.get(PREFIX + "/openapi.json")).json()
            assert PREFIX + "/audit" not in described["paths"]
            assert PREFIX + "/runs/{run_id}/logs" in described["paths"]

    asyncio.run(body())


def test_every_read_route_of_audit_rows_is_named() -> None:
    # The only handlers that read audit rows of the execution layer are the
    # ones the stack refuses or strips; a new one has to be added to the list.
    text = (SRC / "api.py").read_text(encoding="utf-8")
    readers = set(
        re.findall(
            r"async def (\w+)\([^)]*\)[^:]*:(?:(?!\n    async def ).)*?layer\.audit\(", text, re.S
        )
    )
    assert readers == {"list_audit", "run_logs"}
    assert frozenset({"list_audit"}) == platform_audit.AUDIT_READ_OPERATIONS


def test_standalone_keeps_the_read_route_for_the_audit_role() -> None:
    op = OPS_BY_NAME["list_audit"]
    assert (op.method, op.path, op.action) == ("GET", "/audit", Action.AUDIT)
    assert PREFIX + "/audit" in openapi()["paths"]
    assert PREFIX + "/audit" not in openapi(stack=True)["paths"]
    assert len(openapi(stack=True)["paths"]) == len(openapi()["paths"]) - 1
    # The description names what the merged view shows and the row shape.
    summary = openapi()["paths"][PREFIX + "/audit"]["get"]["summary"]
    for word in ("run.started", "approval.decided", "display name", "actor_name", "no detail"):
        assert word in summary, word


class _Layer:
    def __init__(self) -> None:
        self.asked: list[int | None] = []
        # The limit and filters each read of the run audit asked the store for.
        self.pages: list[tuple[int | None, str | None, frozenset[str] | None]] = []
        # Runs the read function of the chain was asked for.
        self.decisions: list[int | None] = []

    async def journal(self, run_id: int) -> list[Any]:
        return [{"seq": 1, "run_id": run_id}]

    async def audit(
        self,
        run_id: int | None = None,
        *,
        limit: int | None = None,
        action: str | None = None,
        actors: Collection[str] | None = None,
    ) -> list[AuditRow]:
        self.asked.append(run_id)
        self.pages.append((limit, action, None if actors is None else frozenset(actors)))
        return [AuditRow("cancel", "P-dana", "reason", run_id, None, None)]

    async def run(self, run_id: int) -> _View:
        return _View()


class _View:
    run_id = 7
    # No trigger data: no secret form value to redact (FLO-53-A6).
    input = None
    deployment_digest = ""


class _Call:
    def __init__(self, query: dict[str, str] | None = None) -> None:
        self.query = query or {}


def _reading(stack: bool) -> tuple[FlowApi, _Layer]:
    api = _api(stack)
    layer = _Layer()
    api.layer = layer  # type: ignore[assignment]

    async def visible(_call: Any) -> _View:
        return _View()

    async def decisions(run_id: int | None, _actors: Any, _limit: int) -> list[Any]:
        layer.decisions.append(run_id)
        return []

    async def nobody(_value: Any) -> dict[str, str]:
        return {}

    async def unnamed(_name: str) -> set[str]:
        return set()

    api._visible_run = visible  # type: ignore[method-assign,assignment]
    api._audit_decisions = decisions  # type: ignore[method-assign,assignment]
    api._display_names = nobody  # type: ignore[method-assign,assignment]
    api._persons_named = unnamed  # type: ignore[method-assign,assignment]
    return api, layer


def test_run_logs_carry_no_audit_rows_in_the_stack() -> None:
    async def body() -> None:
        api, layer = _reading(stack=True)
        status, answer = await api.run_logs(_Call())  # type: ignore[arg-type]
        assert status == 200  # noqa: PLR2004
        assert set(answer) == {"journal"}
        assert layer.asked == []
        assert "P-dana" not in json.dumps(answer)

        api, layer = _reading(stack=False)
        _, answer = await api.run_logs(_Call())  # type: ignore[arg-type]
        assert set(answer) == {"journal", "audit"}
        assert layer.asked == [7]

    asyncio.run(body())


def test_standalone_lists_the_audit_rows_of_one_run_or_all() -> None:
    async def body() -> None:
        api, layer = _reading(stack=False)
        status, answer = await api.list_audit(_Call())  # type: ignore[arg-type]
        assert status == 200  # noqa: PLR2004
        assert answer["audit"][0]["actor"] == "P-dana"
        await api.list_audit(_Call({"run": "7"}))  # type: ignore[arg-type]
        assert layer.asked == [None, 7]
        assert layer.decisions == [None, 7]
        for bad in ("", "-1", "1e3", "7 ", "9" * 19, "x"):
            with pytest.raises(ApiError) as refused:
                await api.list_audit(_Call({"run": bad}))  # type: ignore[arg-type]
            assert refused.value.code == "FLOW-API-INVALID-REQUEST"
        assert layer.asked == [None, 7]
        assert layer.decisions == [None, 7]

    asyncio.run(body())


def test_the_view_asks_the_store_for_one_limited_filtered_page() -> None:
    """The run audit grows with every start: the view never reads it whole,
    it hands the limit and the filters to the store; a log of one run reads
    that run only."""

    async def body() -> None:
        api, layer = _reading(stack=False)
        await api.list_audit(_Call())  # type: ignore[arg-type]
        await api.list_audit(_Call({"limit": "3", "action": "cancel"}))  # type: ignore[arg-type]
        await api.list_audit(_Call({"actor": "P-dana", "run": "7"}))  # type: ignore[arg-type]
        assert layer.pages == [
            (200, None, None),
            (3, "cancel", None),
            (200, None, frozenset({"P-dana"})),
        ]
        # The decisions are not run-audit rows: a filter on them skips the store.
        await api.list_audit(_Call({"action": "approval.decided"}))  # type: ignore[arg-type]
        assert len(layer.pages) == 3  # noqa: PLR2004

    asyncio.run(body())


# -- one papaia.audit/1 row per entry ----------------------------------------------------


def _actions() -> set[str]:
    """Every action name the services write into the governance chain."""
    found: set[str] = set()
    for path in SRC.glob("*.py"):
        text = path.read_text(encoding="utf-8")
        for call in re.finditer(r"governance\.append\(\s*\w+,\s*\"([a-z_.]+)\"", text):
            found.add(call.group(1))
    return found


def _row(action: str, **over: Any) -> dict[str, Any]:
    fields: dict[str, Any] = {
        "object_kind": "folder",
        "object_id": "/sales/emea",
        "actor": "P-anna",
        "writer": "flow/api",
    }
    return platform_audit.submission(action, **(fields | over))


def test_every_action_of_the_chain_gives_a_valid_row() -> None:
    actions = _actions()
    assert len(actions) > 40, actions  # noqa: PLR2004 - the search still finds them
    for action in sorted(actions | set(platform_audit.OPERATOR_ACTIONS)):
        row = _row(action)
        # Exactly what the writer of the kit checks before the outbox.
        prepare_row(row, 1)
        assert row["format"] == "papaia.audit/1"
        assert row["writer"] == "flow/api"
        assert row["event"] in platform_audit.EVENTS.values() or row["event"] == "operation"


def test_an_operation_names_who_did_what() -> None:
    row = _row("release.submitted", object_kind="release", object_id="41")
    assert row["event"] == "operation"
    assert (row["role"], row["sub"], row["identity_kind"]) == ("server", "P-anna", "person")
    assert row.get("service_account") is None
    assert (row["catalog_id"], row["operation"]) == ("flow.release", "release.submitted")
    assert (row["effect"], row["result"]) == ("write", "allowed")
    assert row["object_ref"] == {"type": "release", "id": "41"}
    assert re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\.\d{3}Z", row["time"])


@pytest.mark.parametrize(
    ("action", "event"),
    [
        ("delegation.created", "delegation_granted"),
        ("delegation.ended", "delegation_revoked"),
        ("binding.created", "role_changed"),
        ("binding.revoked", "role_changed"),
        ("kill_on", "emergency_stop_set"),
        ("kill_off", "emergency_stop_lifted"),
    ],
)
def test_events_the_platform_names_keep_their_name(action: str, event: str) -> None:
    assert _row(action)["event"] == event


@pytest.mark.parametrize(
    ("action", "effect", "result"),
    [
        ("run.erased", "delete", "allowed"),
        ("access.simulated", "check", "allowed"),
        ("person.data_exported", "read", "allowed"),
        ("webhook.answered", "send", "allowed"),
        ("bundle.refused", "write", "denied"),
        ("link.event_refused", "write", "denied"),
        ("restore.reapply_failed", "write", "error"),
    ],
)
def test_effect_and_result_follow_the_action(action: str, effect: str, result: str) -> None:
    row = _row(action)
    assert (row["effect"], row["result"]) == (effect, result)


@pytest.mark.parametrize(
    "actor", ["flow-control", "flow-control/approvals", "service/api", "worker/w-1", "bootstrap"]
)
def test_a_component_of_flow_is_a_service_identity(actor: str) -> None:
    row = _row("run.stuck", actor=actor)
    assert row["identity_kind"] == "service"
    assert row["service_account"] == row["sub"] == actor.replace("/", ":")
    validate_event(row | {"source_seq": 1})


# Shaped like a signed token, built here so that no token-like literal is in the tree.
JWT = ".".join(
    base64.urlsafe_b64encode(part).rstrip(b"=").decode()
    for part in (b'{"alg":"RS256"}', b'{"sub":"u-1"}', b"signature")
)
SECRET_SHAPES = [JWT, "Bearer abc", "sk-" + "a" * 24, "-----BEGIN PRIVATE KEY-----"]


@pytest.mark.parametrize("value", [*SECRET_SHAPES, "line\nbreak", "ü" * 300, "", " ", "a b"])
def test_values_that_are_no_identifier_appear_only_as_a_checksum(value: str) -> None:
    # FLO-52-A7, PLT-19-A4: user data as a reference or checksum, no secrets.
    for field in ("actor", "object_id", "object_kind"):
        row = _row("workflow.cloned", **{field: value})
        prepare_row(row, 1)
        text = json.dumps(row, ensure_ascii=False)
        if value.strip():
            assert value not in text, field


def test_the_row_carries_no_detail_of_the_chain() -> None:
    # The chain keeps its detail; the platform format takes counters only.
    row = _row("binding.created")
    assert set(row) <= {
        "format", "time", "correlation_id", "writer", "result", "event", "role", "sub",
        "identity_kind", "service_account", "azp", "catalog_id", "operation", "effect",
        "object_ref", "context",
    }  # fmt: skip


def test_a_run_is_named_in_the_context() -> None:
    assert _row("run.erased", object_kind="run", object_id="88")["context"] == {"run": "88"}
    assert "context" not in _row("run.erased", object_kind="folder", object_id="/x")
    assert "context" not in _row("run.erased", object_kind="run", object_id="no id")


def test_the_request_gives_correlation_id_and_azp() -> None:
    lonely = _row("release.submitted")
    assert re.fullmatch(r"[0-9a-f-]{36}", lonely["correlation_id"])
    assert lonely["azp"] == "flow"
    with platform_audit.request(correlation_id="c0a8-4e2f-91", azp="flow-console"):
        row = _row("release.submitted")
        assert (row["correlation_id"], row["azp"]) == ("c0a8-4e2f-91", "flow-console")
    for bad in (JWT, "x" * 65, "a b", "AKIA" + "A" * 16):
        with platform_audit.request(correlation_id=bad, azp="flow-console"):
            row = _row("release.submitted")
            # A value from outside that is no id is replaced, never repaired.
            assert bad not in json.dumps(row)
            prepare_row(row, 1)
    for bad in (JWT, "x" * 129, "a b", "AKIA" + "A" * 16, ""):
        with platform_audit.request(correlation_id="c0a8-4e2f-91", azp=bad):
            row = _row("release.submitted")
            assert row["azp"] == "flow"
            prepare_row(row, 1)
    assert _row("release.submitted")["correlation_id"] != lonely["correlation_id"]


def test_the_accepted_correlation_id_of_a_request_reaches_the_row() -> None:
    assert platform_audit.correlation_of({"x-papaia-correlation-id": "abc-123"}) == "abc-123"
    replaced = platform_audit.correlation_of({"x-papaia-correlation-id": JWT})
    assert replaced != JWT
    assert re.fullmatch(r"[0-9a-f-]{36}", replaced)
    assert re.fullmatch(r"[0-9a-f-]{36}", platform_audit.correlation_of({}))


@pytest.mark.parametrize(
    ("program", "writer"),
    [
        ("/opt/flow/bin/flow-api", "flow/api"),
        ("flow-control", "flow/control"),
        ("flow-ingress", "flow/ingress"),
        ("pytest", "flow"),
        ("flow-" + "x" * 80, "flow"),
        ("flow-A B", "flow"),
    ],
)
def test_the_writer_names_the_component(program: str, writer: str) -> None:
    assert platform_audit.writer_name(program) == writer


# -- the outbox of the kit on asyncpg ----------------------------------------------------


class _Con:
    def __init__(self, rows: list[tuple[Any, ...]]) -> None:
        self.rows = rows
        self.calls: list[tuple[str, tuple[Any, ...]]] = []

    async def fetch(self, sql: str, *params: Any) -> list[tuple[Any, ...]]:
        self.calls.append((sql, params))
        return self.rows


def test_the_statements_of_the_kit_run_with_numbered_parameters() -> None:
    async def body() -> None:
        sql = OutboxStatements.for_dialect("postgres")
        con = _Con([(3, "{}")])
        outbox = platform_audit.OutboxConnection(con)
        found = await outbox.execute(sql.insert, (3, "t", "{}"))
        numbered_insert = (
            "INSERT INTO audit_outbox (source_seq, created_at, body) VALUES ($1, $2, $3)"
        )
        assert con.calls == [(numbered_insert, (3, "t", "{}"))]
        assert await found.fetchone() == (3, "{}")
        assert await found.fetchall() == [(3, "{}")]
        await outbox.execute(sql.next_seq)
        assert con.calls[2:] == []
        assert [call[0] for call in con.calls] == [numbered_insert, sql.next_seq]
        assert [len(call[1]) for call in con.calls] == [3, 0]
        empty = platform_audit.OutboxConnection(_Con([]))
        assert await (await empty.execute("SELECT 1")).fetchone() is None
        # The transaction belongs to the caller: the writer cannot end it.
        await outbox.commit()
        assert len(con.calls) == 2  # noqa: PLR2004 - commit sends nothing
        for statement in (sql.next_seq, sql.insert, sql.select_batch, sql.delete, sql.status):
            assert "%" not in platform_audit.numbered(statement)

    asyncio.run(body())


def test_the_migration_creates_the_outbox_of_the_kit() -> None:
    text = (
        resources.files("papaia_flow_services")
        .joinpath("governance_migrations", "0010_platform_audit_outbox.sql")
        .read_text(encoding="utf-8")
    )
    plain = " ".join(
        line for line in (raw.strip() for raw in text.splitlines()) if not line.startswith("--")
    )
    statements = [s.strip() for s in plain.split(";") if s.strip()]
    expected = [
        " ".join(s.replace("audit_outbox", "public.audit_outbox").split())
        for s in outbox_ddl("postgres")
    ]
    assert [" ".join(s.split()) for s in statements] == expected


def test_a_writing_role_cannot_read_change_or_delete_rows() -> None:
    grants = " ; ".join(platform_audit.outbox_grants("flow_api"))
    assert "INSERT ON public.audit_outbox TO flow_api" in grants
    assert "UPDATE (last_source_seq) ON public.audit_outbox_state TO flow_api" in grants
    assert "DELETE" not in grants
    assert not re.search(r"(SELECT|UPDATE)[^;]* ON public\.audit_outbox TO", grants)
    with pytest.raises(ValueError, match="role"):
        platform_audit.outbox_grants("flow_api; DROP TABLE x")


# -- delivery over mutual TLS only -------------------------------------------------------


def test_the_stack_needs_the_suite_pki_for_the_delivery() -> None:
    with pytest.raises(platform_audit.ModeError, match="FLOW_SUITE_TLS_DIR"):
        platform_audit.ingest_transport({"PAPAIA_MODE": "suite"})
    with pytest.raises(SystemExit, match="client.crt"):
        platform_audit.ingest_transport(
            {"PAPAIA_MODE": "suite", "FLOW_SUITE_TLS_DIR": "/nonexistent/flow-control"}
        )


def test_the_ingest_address_is_https_only(tmp_path: Path) -> None:
    for name in ("ca.crt", "client.crt", "client.key"):
        (tmp_path / name).write_text("not a certificate", encoding="ascii")
    env = {"PAPAIA_MODE": "suite", "FLOW_SUITE_TLS_DIR": str(tmp_path)}
    with pytest.raises(ValueError, match="https"):
        platform_audit.ingest_transport(env | {"PAPAIA_AUDIT_INGEST_URL": "http://papaia-audit/"})
    # Unusable files stop the start; their content is not in the message.
    with pytest.raises(ValueError) as refused:
        platform_audit.ingest_transport(env)
    assert "not a certificate" not in str(refused.value)
