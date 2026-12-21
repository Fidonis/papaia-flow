"""Shipped provider ``sql`` (AR-51, SE-44, T-48; R3): parameterised statements
only, table range from the connection, read-only queries, secret per call.

The unit tests run against a recording stand-in of the driver connection.
``test_against_postgresql`` runs the same rules against a real server when
``FLOW_SQL_PROVIDER_DSN`` names a throw-away database (skipped otherwise)."""

from __future__ import annotations

import asyncio
import datetime as dt
import decimal
import json
import os
import socket
import threading
from typing import Any

import asyncpg
import httpx
import pytest

from papaia_flow_providers import sql
from papaia_flow_sdk import ActionFailure
from papaia_flow_sdk.conformance import Target, run_suite

CONFIG = {"host": "db.example.com", "database": "erp", "user": "flow", "tables": ["orders"]}


class FakeConn:
    def __init__(self, touched: list[str], rows: list[dict[str, Any]] | None = None) -> None:
        self.touched = touched
        self.rows = rows if rows is not None else [{"id": 1, "amount": decimal.Decimal("2.50")}]
        self.log: list[tuple[str, Any]] = []
        self.closed = False

    def transaction(self, readonly: bool = False) -> Any:
        conn = self

        class Tx:
            async def __aenter__(self) -> None:
                conn.log.append(("begin", readonly))

            async def __aexit__(self, *exc: Any) -> None:
                conn.log.append(("end", exc[0] is None))

        return Tx()

    async def execute(self, text: str, *values: Any) -> str:
        self.log.append(("execute", (text, values)))
        return "UPDATE 2"

    async def fetchval(self, text: str, *values: Any) -> str:
        self.log.append(("explain", (text, values)))
        plans = [
            {"Relation Name": r.split(".")[1], "Schema": r.split(".")[0]} for r in self.touched
        ]
        return json.dumps([{"Plan": {"Node Type": "Append", "Plans": plans}}])

    async def fetch(self, text: str, *values: Any) -> list[dict[str, Any]]:
        self.log.append(("fetch", (text, values)))
        if text.startswith("SELECT * FROM ("):
            return self.rows[: values[-1]]
        return self.rows

    async def close(self, **_: Any) -> None:
        self.closed = True


def _connect(conn: FakeConn, seen: list[dict[str, Any]] | None = None) -> Any:
    async def connect(**kwargs: Any) -> FakeConn:
        if seen is not None:
            seen.append(kwargs)
        return conn

    return connect


def _run(provider: sql.SqlProvider, action: str, data: Any, config: Any = None) -> Any:
    call = {"connection": {"config": config or CONFIG, "secrets": {"password": "pw"}}}
    return asyncio.run(provider.run(action, data, call, 5.0))


# -- statement rules ---------------------------------------------------------------


def test_prepare_maps_named_parameters() -> None:
    text, values, verb = sql.prepare(
        'SELECT "a:b", x::int FROM orders WHERE id = :id AND y = :y OR id = :id',
        {"id": 7, "y": "o'hara; DROP TABLE orders"},
    )
    assert text == 'SELECT "a:b", x::int FROM orders WHERE id = $1 AND y = $2 OR id = $1'
    assert values == [7, "o'hara; DROP TABLE orders"]
    assert verb == "select"


@pytest.mark.parametrize(
    ("statement", "match"),
    [
        ("SELECT * FROM orders WHERE n = 'x'", "string literals"),
        ("SELECT E'\\x41'", "string literals"),
        ("SELECT $$x$$", "dollar"),
        ("SELECT * FROM orders WHERE id = $1", "dollar"),
        ("SELECT 1; DROP TABLE orders", "one statement"),
        ("SELECT 1 -- x", "comments"),
        ("SELECT /* x */ 1", "comments"),
        ('SELECT "open', "unbalanced"),
        ("", "required"),
    ],
)
def test_prepare_refuses_anything_but_parameters(statement: str, match: str) -> None:
    with pytest.raises(ActionFailure, match=match) as info:
        sql.prepare(statement, {})
    assert info.value.error_class == "invalid_input"


@pytest.mark.parametrize(
    "statement",
    [
        # T-48: functions that run SQL from a parameter or reach past the
        # table range are refused; EXPLAIN would show no relation for them.
        "SELECT query_to_xml(:q, true, false, :x)",
        "SELECT * FROM dblink(:conn, :q) AS t(a int)",
        "SELECT pg_read_file(:path)",
        "SELECT pg_catalog.lower(:x)",
        'SELECT "query_to_xml"(:q, true, false, :x)',
        "SELECT set_config(:k, :v, false)",
        "SELECT LOWER (:x), lo_import(:p)",
    ],
)
def test_prepare_refuses_functions_outside_the_list(statement: str) -> None:
    params = {n: "x" for n in ("q", "x", "conn", "path", "k", "v", "p") if f":{n}" in statement}
    with pytest.raises(ActionFailure, match="function") as info:
        sql.prepare(statement, params)
    assert info.value.error_class == "invalid_input"


def test_prepare_keeps_ordinary_functions_and_keywords() -> None:
    text, _, _ = sql.prepare(
        "SELECT count(*), coalesce(sum(o.total), 0), lower(o.name) FROM orders o"
        " WHERE o.id IN (:a, :b) AND EXISTS (SELECT 1 FROM items i WHERE i.o = o.id)"
        " AND o.at > now() - CAST(:age AS interval) GROUP BY lower(o.name)",
        {"a": 1, "b": 2, "age": "1 day"},
    )
    assert text.startswith("SELECT count(*)")
    assert sql.prepare("INSERT INTO orders (id, n) VALUES (:id, :n)", {"id": 1, "n": 2})[2] == (
        "insert"
    )


def test_prepare_checks_parameter_names() -> None:
    with pytest.raises(ActionFailure, match="missing parameters: id"):
        sql.prepare("SELECT * FROM orders WHERE id = :id", {})
    with pytest.raises(ActionFailure, match="unused parameters: z"):
        sql.prepare("SELECT 1", {"z": 1})
    assert sql.prepare("SELECT 1;", None)[0] == "SELECT 1"


def test_table_range() -> None:
    assert sql.table_range({"tables": ["orders", "sales.items"]}) == {
        ("public", "orders"),
        ("sales", "items"),
    }
    with pytest.raises(ActionFailure, match="no table range"):
        sql.table_range({})
    with pytest.raises(ActionFailure, match="invalid table"):
        sql.table_range({"tables": ["a.b.c"]})


# -- execution ---------------------------------------------------------------------


def test_query_runs_read_only_with_the_secret_of_the_call() -> None:
    conn = FakeConn(["public.orders"])
    seen: list[dict[str, Any]] = []
    provider = sql.SqlProvider(_connect(conn, seen))
    out = _run(
        provider, "query", {"statement": "SELECT * FROM orders WHERE id = :id", "params": {"id": 1}}
    )
    assert out == {"rows": [{"id": 1, "amount": "2.50"}], "row_count": 1, "truncated": False}
    assert seen[0]["password"] == "pw"
    assert seen[0]["ssl"] is not False
    assert conn.log[0] == ("begin", True)
    assert conn.log[1][1][0].startswith("SET LOCAL statement_timeout")
    assert conn.log[3] == (
        "fetch",
        (
            "SELECT * FROM (SELECT * FROM orders WHERE id = $1) AS flow_query LIMIT $2",
            (1, 10_000 + 1),
        ),
    )
    assert conn.closed


def test_statement_outside_the_table_range_never_runs() -> None:
    conn = FakeConn(["public.orders", "public.users"])
    provider = sql.SqlProvider(_connect(conn))
    with pytest.raises(ActionFailure, match="outside the table range: public.users") as info:
        _run(provider, "query", {"statement": "SELECT * FROM orders, users"})
    assert info.value.error_class == "forbidden"
    assert not any(kind == "fetch" for kind, _ in conn.log)
    assert conn.closed


def test_query_and_execute_keep_to_their_verbs() -> None:
    provider = sql.SqlProvider(_connect(FakeConn(["public.orders"])))
    with pytest.raises(ActionFailure, match="reading statements only"):
        _run(provider, "query", {"statement": "DELETE FROM orders"})
    for statement in ("DROP TABLE orders", "GRANT ALL ON orders TO x", "SELECT 1"):
        with pytest.raises(ActionFailure, match="INSERT, UPDATE or DELETE only"):
            _run(provider, "execute", {"statement": statement})


def test_execute_counts_changed_rows_and_returns_rows() -> None:
    conn = FakeConn(["public.orders"], rows=[{"id": 4}])
    provider = sql.SqlProvider(_connect(conn))
    out = _run(provider, "execute", {"statement": "UPDATE orders SET s = :s", "params": {"s": "x"}})
    assert out == {"row_count": 2, "rows": []}
    assert conn.log[0] == ("begin", False)
    out = _run(
        provider,
        "execute",
        {"statement": "INSERT INTO orders (s) VALUES (:s) RETURNING id", "params": {"s": "x"}},
    )
    assert out == {"row_count": 1, "rows": [{"id": 4}]}


def test_query_truncates_at_max_rows() -> None:
    conn = FakeConn(["public.orders"], rows=[{"id": i} for i in range(5)])
    out = _run(
        sql.SqlProvider(_connect(conn)),
        "query",
        {"statement": "SELECT id FROM orders", "max_rows": 2},
    )
    assert out == {"rows": [{"id": 0}, {"id": 1}], "row_count": 2, "truncated": True}


def test_values_become_json() -> None:
    row = {"d": dt.date(2026, 1, 2), "b": b"\x01", "j": [decimal.Decimal("1.0")]}
    assert sql._row(row) == {"d": "2026-01-02", "b": "01", "j": ["1.0"]}


@pytest.mark.parametrize(
    ("error", "action", "error_class"),
    [
        (asyncpg.UniqueViolationError, "execute", "conflict"),
        (asyncpg.InsufficientPrivilegeError, "query", "forbidden"),
        (asyncpg.SerializationError, "execute", "retryable"),
        (asyncpg.UndefinedTableError, "query", "invalid_input"),
        (asyncpg.QueryCanceledError, "query", "retryable"),
        (asyncpg.QueryCanceledError, "execute", "unknown_outcome"),
        (ConnectionResetError, "execute", "unknown_outcome"),
        (ConnectionResetError, "query", "retryable"),
    ],
)
def test_driver_errors_become_error_classes(
    error: type[Exception], action: str, error_class: str
) -> None:
    class Failing(FakeConn):
        async def execute(self, text: str, *values: Any) -> str:
            if text.startswith("SET"):
                return "SET"
            raise error("x")

        async def fetch(self, text: str, *values: Any) -> Any:
            raise error("x")

    provider = sql.SqlProvider(_connect(Failing(["public.orders"])))
    statement = "SELECT * FROM orders" if action == "query" else "DELETE FROM orders"
    with pytest.raises(ActionFailure) as info:
        _run(provider, action, {"statement": statement})
    assert info.value.error_class == error_class


def test_sign_in_failures() -> None:
    async def refused(**_: Any) -> Any:
        raise asyncpg.InvalidPasswordError("no")

    async def down(**_: Any) -> Any:
        raise OSError("unreachable")

    with pytest.raises(ActionFailure) as info:
        _run(sql.SqlProvider(refused), "query", {"statement": "SELECT 1"})
    assert info.value.error_class == "auth"
    with pytest.raises(ActionFailure) as info:
        _run(sql.SqlProvider(down), "query", {"statement": "SELECT 1"})
    assert info.value.error_class == "retryable"
    with pytest.raises(ActionFailure, match="dialect"):
        _run(
            sql.SqlProvider(down),
            "query",
            {"statement": "SELECT 1"},
            {**CONFIG, "dialect": "mysql"},
        )


@pytest.mark.parametrize("action", ["query", "execute"])
def test_sql_passes_core(action: str) -> None:
    app = sql.create_app(_connect(FakeConn(["public.orders"])))
    statement = (
        "SELECT * FROM orders WHERE n = :n" if action == "query" else "UPDATE orders SET n = :n"
    )
    target = Target(
        action=action,
        input={"statement": statement, "params": {"n": "{n}"}},
        invalid_input={"statement": "SELECT 'x'"},
        connection=CONFIG,
    )

    async def go() -> Any:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://provider") as http:
            return await run_suite(http, target, ["core"])

    report = asyncio.run(go())
    assert report.passed, [r for r in report.results if not r.passed]


# -- real server ---------------------------------------------------------------------

DSN = os.environ.get("FLOW_SQL_PROVIDER_DSN")
CHANGE_IN_QUERY = "WITH d AS (DELETE FROM sqlp_orders RETURNING id) SELECT id FROM d"


@pytest.mark.skipif(not DSN, reason="FLOW_SQL_PROVIDER_DSN not set")
def test_against_postgresql() -> None:
    from urllib.parse import urlsplit  # noqa: PLC0415

    parts = urlsplit(str(DSN))
    config = {
        "host": parts.hostname,
        "port": parts.port or 5432,
        "database": parts.path.lstrip("/"),
        "user": parts.username,
        "tables": ["sqlp_orders"],
        "tls": "disable",
    }
    call = {"connection": {"config": config, "secrets": {"password": parts.password}}}

    async def go() -> None:
        admin = await asyncpg.connect(str(DSN))
        try:
            await admin.execute(
                "DROP TABLE IF EXISTS sqlp_orders, sqlp_secret;"
                "CREATE TABLE sqlp_orders (id serial PRIMARY KEY, name text UNIQUE);"
                "CREATE TABLE sqlp_secret (v text); INSERT INTO sqlp_secret VALUES ('s')"
            )
            provider = sql.SqlProvider()
            hostile = "x'); DROP TABLE sqlp_orders; --"
            out = await provider.run(
                "execute",
                {
                    "statement": "INSERT INTO sqlp_orders (name) VALUES (:n) RETURNING id",
                    "params": {"n": hostile},
                },
                call,
                5.0,
            )
            assert out["row_count"] == 1
            rows = await provider.run(
                "query", {"statement": "SELECT name FROM sqlp_orders"}, call, 5.0
            )
            assert rows["rows"] == [{"name": hostile}]
            with pytest.raises(ActionFailure, match="outside the table range"):
                await provider.run("query", {"statement": "SELECT v FROM sqlp_secret"}, call, 5.0)
            # T-48: SQL text in a parameter, run by a function, never reaches
            # the table outside the range.
            dynamic = {
                "statement": "SELECT query_to_xml(:q, true, false, :ns)",
                "params": {"q": "SELECT v FROM sqlp_secret", "ns": ""},
            }
            with pytest.raises(ActionFailure, match="function"):
                await provider.run("query", dynamic, call, 5.0)
            with pytest.raises(ActionFailure) as info:
                await provider.run(
                    "query",
                    {"statement": CHANGE_IN_QUERY},
                    call,
                    5.0,
                )
            # a change inside a query is refused by the server, never run
            assert info.value.error_class in ("forbidden", "invalid_input")
            with pytest.raises(ActionFailure) as info:
                await provider.run(
                    "execute",
                    {
                        "statement": "INSERT INTO sqlp_orders (name) VALUES (:n)",
                        "params": {"n": hostile},
                    },
                    call,
                    5.0,
                )
            assert info.value.error_class == "conflict"
            assert await admin.fetchval("SELECT count(*) FROM sqlp_orders") == 1
        finally:
            await admin.execute("DROP TABLE IF EXISTS sqlp_orders, sqlp_secret")
            await admin.close()

    asyncio.run(go())


# -- way out (ADR 0090) -------------------------------------------------------------


def _fake_proxy(answer: bytes, seen: list[bytes]) -> Any:
    server = socket.socket()
    server.bind(("127.0.0.1", 0))
    server.listen(1)

    def serve() -> None:
        con, _ = server.accept()
        with con:
            data = b""
            while not data.endswith(b"\r\n\r\n"):
                data += con.recv(1)
            seen.append(data)
            con.sendall(answer)

    threading.Thread(target=serve, daemon=True).start()
    return server


def test_without_via_the_database_is_reached_through_flow_egress(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: list[bytes] = []
    server = _fake_proxy(b"HTTP/1.1 200 Connection established\r\n\r\n", seen)
    monkeypatch.setenv("HTTPS_PROXY", f"http://127.0.0.1:{server.getsockname()[1]}")
    dialled: list[dict[str, Any]] = []
    provider = sql.SqlProvider(_connect(FakeConn(["public.orders"]), dialled))
    _run(provider, "query", {"statement": "SELECT * FROM orders"})
    server.close()
    assert seen[0].startswith(b"CONNECT db.example.com:5432 HTTP/1.1\r\n")
    assert dialled[0]["host"] == "127.0.0.1"
    assert dialled[0]["port"] != 5432  # noqa: PLR2004
    # verify-full still checks the server's own name, not the relay.
    assert dialled[0]["ssl"].server_name == "db.example.com"


def test_a_refused_way_out_is_forbidden(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[bytes] = []
    server = _fake_proxy(b"HTTP/1.1 403 Forbidden\r\nX-Papaia-Error: not_approved\r\n\r\n", seen)
    monkeypatch.setenv("HTTPS_PROXY", f"http://127.0.0.1:{server.getsockname()[1]}")
    provider = sql.SqlProvider(_connect(FakeConn(["public.orders"])))
    with pytest.raises(ActionFailure) as refused:
        _run(provider, "query", {"statement": "SELECT * FROM orders"})
    server.close()
    assert refused.value.error_class == "forbidden"


def test_a_forward_via_wins_over_the_proxy(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HTTPS_PROXY", "http://127.0.0.1:9")
    dialled: list[dict[str, Any]] = []
    provider = sql.SqlProvider(_connect(FakeConn(["public.orders"]), dialled))
    forward = {**CONFIG, "via": "10.231.27.10:15432"}
    _run(provider, "query", {"statement": "SELECT * FROM orders"}, forward)
    assert (dialled[0]["host"], dialled[0]["port"]) == ("10.231.27.10", 15432)
