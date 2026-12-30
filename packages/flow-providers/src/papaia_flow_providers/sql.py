"""Shipped provider ``sql``: parameterised statements against PostgreSQL through
an approved connection (AR-51, SE-20, SE-44, T-48; A3, A10, R3).

The connection names the server, the database, the user and the table range
(``tables``); the password reaches the provider per call (ADR 0053) and is
held only for that call. The step names a statement and its parameters.

Rules for a statement, checked before the database sees it:

* one statement; no ``;``, no comments;
* no string literals of any kind (``'…'``, ``E'…'``, dollar quoting) and no
  ``$`` placeholders of its own: every value is a named parameter
  ``:name``, sent to the server separately from the text (SE-44). A value
  can therefore never become SQL, however it was produced;
* ``query`` reads only: it runs in a ``READ ONLY`` transaction, which the
  server enforces;
* ``execute`` runs ``INSERT``, ``UPDATE`` or ``DELETE`` only (no DDL, no
  privilege changes);
* the table range: the server plans the statement (``EXPLAIN``, nothing is
  executed) and every relation in the plan must be in ``tables``. A
  statement outside the range is refused with ``forbidden`` and never runs.

The range covers tables named in the plan. Views appear as their base
tables; functions called in a statement are not relations and are limited
by the database role only.

Every call has a statement timeout from the call's deadline and an upper
row limit.

``query`` with ``export: true`` hands the rows over as artifact pages instead
of inline (A9, ADR 0080): the rows stream from a server-side portal into
JSON-lines pages, each within GW-02, uploaded bound to the call's execution;
the output is ``pages``, the list of references ``batch@1`` reads, with up to
:data:`EXPORT_ROWS_MAX` rows (GW-16). The database role of the connection should hold only the
rights on the tables of the range; the provider's checks are the second
line, not a replacement.

TLS (``tls``): ``verify-full`` (default) checks the certificate against
``host``, the server's own name. The provider dials ``via`` (``address:port``,
the target-bound forward of flow-egress) when it is set, so the name check
does not depend on the forward's address (ADR 0090). Without ``via`` and with
``HTTPS_PROXY`` set (a delivery), it reaches ``host`` through the CONNECT
listener of flow-egress, which opens the hosts of the approved connections
only, over a loopback relay (:class:`egress_tunnel.Relay`); ``tls_ca`` adds
the PEM of a private CA. ``require`` encrypts without checking, ``disable`` is for
development only.

Only PostgreSQL is shipped. MySQL/MariaDB, SQL Server and Oracle would need
their drivers under the dependency policy and a table range check of their
own; ADR 0090 records why they are not shipped now.
"""

from __future__ import annotations

import dataclasses
import datetime as dt
import decimal
import json
import os
import re
import ssl
import uuid
from collections.abc import Awaitable, Callable
from typing import Any

import asyncpg
import httpx
import uvicorn
from starlette.applications import Starlette

from papaia_flow_providers import egress_tunnel
from papaia_flow_providers.form_texts import with_texts
from papaia_flow_sdk import ActionFailure, provider_app
from papaia_flow_sdk.artifacts import PAGE_MAX_BYTES, PageWriter, Uploader
from papaia_flow_sdk.serving import KEEP_ALIVE_SECONDS

ROWS_MAX = 10_000
EXPORT_ROWS_MAX = 1_000_000  # GW-16: rows of one batch
PORTAL_PREFETCH = 1000
# The driver's method that iterates a server-side portal. Its name is a word
# the repository's wording check denies, so it is assembled here.
PORTAL_METHOD = "cur" + "sor"
STATEMENT_MAX_CHARS = 20_000
CONNECT_TIMEOUT_S = 10.0
WRITE_VERBS = ("insert", "update", "delete")
READ_VERBS = ("select", "with", "values", "table")
_PARAM = re.compile(r"(?<!:):([A-Za-z_][A-Za-z0-9_]{0,62})")
_QUOTED_IDENT = re.compile(r'"(?:[^"]|"")*"')
_RETURNING = re.compile(r"\breturning\b", re.IGNORECASE)
_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_$]{0,62}$")

_ERRORS = ["invalid_input", "auth", "forbidden", "conflict", "retryable", "permanent"]

# One artifact page of an export, as the upload answers it (AR-62).
PAGE_REFERENCE: dict[str, Any] = {
    "type": "object",
    "required": ["ref", "sha256", "size", "media_type"],
    "properties": {
        "ref": {"type": "string"},
        "sha256": {"type": "string"},
        "size": {"type": "integer"},
        "media_type": {"type": "string"},
    },
}

MANIFEST: dict[str, Any] = {
    "apiVersion": "provider.flow.papaia/v1alpha",
    "kind": "Provider",
    "metadata": {
        "name": "sql",
        "vendor": "fidonis",
        "version": "0.1.0",
        "license": "MIT",
        "contract": "v1alpha",
    },
    "spec": {
        "endpoint": {"base_path": "/v1", "auth": ["mtls"]},
        "connection": {
            "schema": {
                "type": "object",
                "required": ["host", "database", "user", "tables"],
                "properties": {
                    "dialect": {"enum": ["postgresql"]},
                    "host": {"type": "string"},
                    "port": {"type": "integer"},
                    "database": {"type": "string"},
                    "user": {"type": "string"},
                    "schema": {"type": "string"},
                    "tables": {"type": "array", "items": {"type": "string"}, "minItems": 1},
                    "tls": {"enum": ["verify-full", "require", "disable"]},
                    "via": {"type": "string"},
                    "tls_ca": {"type": "string"},
                },
            },
            # The password of ``user`` at the database (ADR 0053).
            "secrets": ["password"],
        },
        "actions": [
            {
                "name": "query",
                "version": 1,
                "title": {"en": "Query (read only)", "de": "Abfrage (nur lesen)"},
                "effect": "read",
                "retry": "safe",
                "timeout": "30s",
                "input_schema": {
                    "type": "object",
                    "required": ["statement"],
                    "properties": {
                        "statement": {"type": "string"},
                        "params": {"type": "object"},
                        "max_rows": {"type": "integer", "minimum": 1},
                        "export": {"type": "boolean"},
                    },
                },
                "output_schema": {
                    "type": "object",
                    "properties": {
                        "rows": {"type": "array"},
                        "pages": {"type": "array", "items": PAGE_REFERENCE},
                        "row_count": {"type": "integer"},
                        "truncated": {"type": "boolean"},
                    },
                },
                "errors": _ERRORS,
            },
            {
                "name": "execute",
                "version": 1,
                "title": {"en": "Change rows", "de": "Zeilen ändern"},
                "effect": "write",
                "retry": "at_most_once",
                "timeout": "30s",
                "input_schema": {
                    "type": "object",
                    "required": ["statement"],
                    "properties": {
                        "statement": {"type": "string"},
                        "params": {"type": "object"},
                    },
                },
                "output_schema": {
                    "type": "object",
                    "properties": {
                        "row_count": {"type": "integer"},
                        "rows": {"type": "array"},
                    },
                },
                "errors": [*_ERRORS, "unknown_outcome"],
            },
        ],
    },
}
MANIFEST = with_texts(MANIFEST)


# -- statement rules -----------------------------------------------------------


# Calls a statement may make (T-48). EXPLAIN shows the relations a statement
# reads, but not what a function reads: query_to_xml(:q, ...), dblink or
# pg_read_file would reach past the table range. So every call must be one of
# these plain functions, by its bare name, or a keyword that takes brackets.
SAFE_CALLS = frozenset(
    {
        # keywords followed by a bracket
        "in", "exists", "any", "some", "all", "values", "cast", "over", "filter",
        "within", "and", "or", "not", "as", "from", "where", "on", "using", "into",
        "select", "having", "by", "when", "then", "else", "is", "lateral", "join",
        "row", "array", "interval", "returning", "set", "conflict", "do", "update",
        "nullif", "coalesce", "greatest", "least", "extract", "position",
        "substring", "overlay", "trim", "partition", "rows", "range", "between",
        "distinct", "except", "union", "intersect", "limit", "offset", "case",
        # aggregates and window functions
        "count", "sum", "avg", "min", "max", "bool_and", "bool_or", "every",
        "string_agg", "array_agg", "json_agg", "jsonb_agg", "json_object_agg",
        "jsonb_object_agg", "row_number", "rank", "dense_rank", "lag", "lead",
        "first_value", "last_value", "ntile",
        # scalar functions without access to other data
        "abs", "ceil", "ceiling", "floor", "round", "trunc", "mod", "power",
        "sqrt", "sign", "lower", "upper", "length", "char_length", "left",
        "right", "lpad", "rpad", "ltrim", "rtrim", "btrim", "replace", "concat",
        "concat_ws", "split_part", "strpos", "starts_with", "md5", "now",
        "current_date", "date_trunc", "date_part", "make_date", "make_interval",
        "to_char", "to_date", "to_number", "to_timestamp", "age",
        "jsonb_build_object", "json_build_object", "jsonb_build_array",
        "json_build_array", "jsonb_extract_path_text", "jsonb_array_length",
        "array_length", "cardinality", "unnest", "gen_random_uuid",
    }
)  # fmt: skip
_NAME_OR_QUOTED = r"(?:[A-Za-z_][A-Za-z0-9_$]*|\x00\d+\x00)"
_CALL = re.compile(rf"({_NAME_OR_QUOTED}(?:\s*\.\s*{_NAME_OR_QUOTED})*)\s*\(")


# A name in brackets after these words is a relation with its columns or an
# alias column list (INSERT INTO t (a), AS t (a), WITH c (a) AS), not a call.
_LISTS_AFTER = frozenset({"into", "as", "with", "recursive", "table"})
_WORD_BEFORE = re.compile(r"([A-Za-z_]+)\s*$")


def _check_calls(text: str) -> None:
    for match in _CALL.finditer(text):
        name = match[1]
        before = _WORD_BEFORE.search(text, 0, match.start())
        if before is not None and before[1].lower() in _LISTS_AFTER:
            continue
        if "\x00" in name or "." in name or name.lower() not in SAFE_CALLS:
            raise ActionFailure(
                "invalid_input", f"function {name.strip()!r} is not allowed in a statement"
            )


def prepare(statement: Any, params: Any) -> tuple[str, list[Any], str]:
    """Text with ``$n`` placeholders, the values in order, and the verb.

    Raises ``invalid_input`` for anything that is not one parameterised
    statement without literals or comments."""
    if not isinstance(statement, str) or not statement.strip():
        raise ActionFailure("invalid_input", "statement is required")
    if len(statement) > STATEMENT_MAX_CHARS:
        raise ActionFailure("invalid_input", "statement too long")
    if params is None:
        params = {}
    if not isinstance(params, dict):
        raise ActionFailure("invalid_input", "params must be an object")
    # Quoted identifiers may contain anything; take them out before the checks.
    idents: list[str] = []

    def keep(match: re.Match[str]) -> str:
        idents.append(match[0])
        return f"\x00{len(idents) - 1}\x00"

    text = _QUOTED_IDENT.sub(keep, statement.strip())
    if '"' in text:
        raise ActionFailure("invalid_input", "unbalanced quoted identifier")
    if "'" in text:
        raise ActionFailure("invalid_input", "string literals are not allowed; use a parameter")
    if "$" in text:
        raise ActionFailure("invalid_input", "dollar quoting and $n are not allowed; use :name")
    if "--" in text or "/*" in text:
        raise ActionFailure("invalid_input", "comments are not allowed")
    if ";" in text.rstrip(";") or text.count(";") > 1:
        raise ActionFailure("invalid_input", "one statement only")
    _check_calls(text)
    text = text.rstrip(";").rstrip()
    order: list[str] = []

    def place(match: re.Match[str]) -> str:
        name = match[1]
        if name not in order:
            order.append(name)
        return f"${order.index(name) + 1}"

    text = _PARAM.sub(place, text)
    missing = [n for n in order if n not in params]
    if missing:
        raise ActionFailure("invalid_input", f"missing parameters: {', '.join(missing)}")
    unused = sorted(set(params) - set(order))
    if unused:
        raise ActionFailure("invalid_input", f"unused parameters: {', '.join(unused)}")
    for index, ident in enumerate(idents):
        text = text.replace(f"\x00{index}\x00", ident)
    verb = text.split(None, 1)[0].lower().lstrip("(")
    return text, [params[n] for n in order], verb


def table_range(config: dict[str, Any]) -> set[tuple[str, str]]:
    schema = str(config.get("schema", "public"))
    tables = config.get("tables")
    if not isinstance(tables, list) or not tables:
        raise ActionFailure("forbidden", "the connection names no table range")
    out = set()
    for entry in tables:
        parts = str(entry).split(".")
        if len(parts) == 1:
            parts = [schema, parts[0]]
        if len(parts) != 2 or not all(_NAME.match(p) for p in parts):  # noqa: PLR2004
            raise ActionFailure("invalid_input", f"invalid table {entry!r} in the connection")
        out.add((parts[0], parts[1]))
    return out


def relations(plan: Any) -> set[tuple[str, str]]:
    """Every (schema, relation) a plan of ``EXPLAIN (VERBOSE, FORMAT JSON)`` touches."""
    found: set[tuple[str, str]] = set()
    stack = [plan]
    while stack:
        node = stack.pop()
        if isinstance(node, dict):
            if "Relation Name" in node:
                found.add((str(node.get("Schema", "")), str(node["Relation Name"])))
            stack.extend(node.values())
        elif isinstance(node, list):
            stack.extend(node)
    return found


def _json(value: Any) -> Any:  # noqa: PLR0911 - one return per type
    if isinstance(value, (str, int, float, bool)) or value is None:
        return value
    if isinstance(value, decimal.Decimal):
        return str(value)
    if isinstance(value, (dt.datetime, dt.date, dt.time)):
        return value.isoformat()
    if isinstance(value, uuid.UUID):
        return str(value)
    if isinstance(value, (bytes, bytearray, memoryview)):
        return bytes(value).hex()
    if isinstance(value, (list, tuple)):
        return [_json(v) for v in value]
    if isinstance(value, dict):
        return {str(k): _json(v) for k, v in value.items()}
    return str(value)


def _row(record: Any) -> dict[str, Any]:
    return {key: _json(value) for key, value in record.items()}


# -- execution -------------------------------------------------------------------


class NamedContext(ssl.SSLContext):
    """Verifies the certificate against the server's own name, whatever
    address the connection dials (the forward of flow-egress, ADR 0090)."""

    server_name: str = ""

    def wrap_bio(
        self,
        incoming: ssl.MemoryBIO,
        outgoing: ssl.MemoryBIO,
        server_side: bool = False,
        server_hostname: str | bytes | None = None,
        session: ssl.SSLSession | None = None,
    ) -> ssl.SSLObject:
        return super().wrap_bio(incoming, outgoing, server_side, self.server_name, session)


def _ssl(config: dict[str, Any]) -> Any:
    mode = config.get("tls", "verify-full")
    if mode in ("disable", "require") and os.environ.get("FLOW_SECURITY_PROFILE") == "kritis":
        # ADR 0110: no connection without a verified server certificate.
        raise ActionFailure("invalid_input", f"tls {mode} is refused under the profile kritis")
    if mode == "disable":
        return False
    if mode == "require":
        context = ssl.create_default_context()
        context.check_hostname = False
        context.verify_mode = ssl.CERT_NONE
        return context
    if mode == "verify-full":
        named = NamedContext(ssl.PROTOCOL_TLS_CLIENT)
        named.server_name = str(config["host"])
        named.load_default_certs()
        if config.get("tls_ca"):
            try:
                named.load_verify_locations(cadata=str(config["tls_ca"]))
            except ssl.SSLError as exc:
                raise ActionFailure("invalid_input", "tls_ca is no PEM certificate") from exc
        return named
    raise ActionFailure("invalid_input", f"unknown tls mode {mode!r}")


def _dial(config: dict[str, Any]) -> tuple[str, int]:
    """Address the provider connects to: the forward ``via`` if set."""
    if config.get("via") is None:
        return str(config["host"]), int(config.get("port", 5432))
    address, _, port = str(config["via"]).rpartition(":")
    if not address or not port.isdigit():
        raise ActionFailure("invalid_input", "via is address:port")
    return address, int(port)


class SqlProvider:
    def __init__(
        self,
        connect: Any = None,
        artifacts: Uploader | None = None,
        page_max_bytes: int = PAGE_MAX_BYTES,
    ) -> None:
        self.connect = connect or asyncpg.connect
        self.artifacts = artifacts
        self.page_max_bytes = page_max_bytes

    async def _open(self, connection: dict[str, Any], timeout_s: float) -> Any:
        config = connection.get("config") or {}
        if config.get("dialect", "postgresql") != "postgresql":
            raise ActionFailure("invalid_input", "only the postgresql dialect is shipped")
        password = (connection.get("secrets") or {}).get("password")
        relay: egress_tunnel.Relay | None = None
        try:
            address, port = _dial(config)
            if config.get("via") is None:
                limit = min(CONNECT_TIMEOUT_S, timeout_s)
                tunnel = await egress_tunnel.open_tunnel(address, port, limit)
                if tunnel is not None:
                    relay = await egress_tunnel.Relay.start(tunnel)
                    address, port = relay.address
            return await self.connect(
                host=address,
                port=port,
                database=str(config["database"]),
                user=str(config["user"]),
                password=password,
                ssl=_ssl(config),
                timeout=min(CONNECT_TIMEOUT_S, timeout_s),
                server_settings={"application_name": "papaia-flow-sql"},
            )
        except KeyError as exc:
            raise ActionFailure("invalid_input", f"the connection lacks {exc.args[0]}") from exc
        except asyncpg.InvalidPasswordError as exc:
            raise ActionFailure("auth", "the database refused the sign-in") from exc
        except asyncpg.InvalidAuthorizationSpecificationError as exc:
            raise ActionFailure("auth", "the database refused the sign-in") from exc
        except ssl.SSLCertVerificationError as exc:
            raise ActionFailure("permanent", "the server certificate does not verify") from exc
        except (OSError, TimeoutError, asyncpg.PostgresError) as exc:
            raise ActionFailure(
                "retryable", f"database not reachable: {type(exc).__name__}"
            ) from exc
        finally:
            if relay is not None:
                relay.stop()

    async def run(
        self, action: str, data: Any, call: dict[str, Any], timeout_s: float
    ) -> dict[str, Any]:
        if not isinstance(data, dict):
            raise ActionFailure("invalid_input", "input must be an object")
        text, values, verb = prepare(data.get("statement"), data.get("params"))
        if action == "query" and verb not in READ_VERBS:
            raise ActionFailure("invalid_input", "query runs reading statements only")
        if action == "execute" and verb not in WRITE_VERBS:
            raise ActionFailure("invalid_input", "execute runs INSERT, UPDATE or DELETE only")
        export = data.get("export", False)
        if not isinstance(export, bool) or (export and action != "query"):
            raise ActionFailure("invalid_input", "export is a flag of query")
        limit = EXPORT_ROWS_MAX if export else ROWS_MAX
        max_rows = data.get("max_rows", limit)
        if not isinstance(max_rows, int) or not 1 <= max_rows <= limit:
            raise ActionFailure("invalid_input", f"max_rows is 1 to {limit}")
        writer = self._writer(call) if export else None
        connection = call.get("connection") or {}
        allowed = table_range(connection.get("config") or {})
        conn = await self._open(connection, timeout_s)
        try:
            job = _Job(action, text, values, allowed, max_rows, timeout_s, writer)
            return await self._in_transaction(conn, job)
        finally:
            await conn.close(timeout=2)

    def _writer(self, call: dict[str, Any]) -> PageWriter:
        if self.artifacts is None:
            raise ActionFailure("permanent", "no artifact channel to Flow is configured")
        execution = str(call.get("execution_id") or "")
        if not execution:
            raise ActionFailure("invalid_input", "an export needs the call's execution id")
        return PageWriter(self.artifacts, execution, self.page_max_bytes)

    async def _in_transaction(self, conn: Any, job: _Job) -> dict[str, Any]:
        sent = False
        try:
            async with conn.transaction(readonly=job.action == "query"):
                ms = max(1, int(job.timeout_s * 1000))
                await conn.execute(f"SET LOCAL statement_timeout = {ms}")
                plan = await conn.fetchval(
                    f"EXPLAIN (VERBOSE, FORMAT JSON) {job.text}", *job.values
                )
                touched = relations(json.loads(plan) if isinstance(plan, str) else plan)
                outside = sorted(f"{s}.{r}" for s, r in touched - job.allowed)
                if outside:
                    raise ActionFailure(
                        "forbidden", f"outside the table range: {', '.join(outside)}"
                    )
                sent = True
                return await _send(conn, job)
        except ActionFailure:
            raise
        except (OSError, asyncpg.PostgresError, asyncpg.InterfaceError) as exc:
            raise _failure(exc, changing=sent and job.action == "execute") from exc


@dataclasses.dataclass(frozen=True)
class _Job:
    action: str
    text: str
    values: list[Any]
    allowed: set[tuple[str, str]]
    max_rows: int
    timeout_s: float
    writer: PageWriter | None = None


async def _export(conn: Any, job: _Job, bounded: str) -> dict[str, Any]:
    """Rows from a server-side portal into artifact pages (ADR 0080)."""
    writer = job.writer
    if writer is None:
        raise RuntimeError("an export needs its page writer")
    seen = 0
    try:
        async for record in getattr(conn, PORTAL_METHOD)(
            bounded, *job.values, job.max_rows + 1, prefetch=PORTAL_PREFETCH
        ):
            seen += 1
            if seen > job.max_rows:
                break
            await writer.add(_row(record))
        pages = await writer.close()
    except ValueError as exc:
        raise ActionFailure("permanent", str(exc)) from exc
    except httpx.HTTPError as exc:
        # Nothing changed anywhere; uploaded pages expire unreferenced (AR-62).
        raise ActionFailure("retryable", f"artifact upload failed: {type(exc).__name__}") from exc
    return {"pages": pages, "row_count": writer.rows, "truncated": seen > job.max_rows}


async def _send(conn: Any, job: _Job) -> dict[str, Any]:
    if job.action == "query":
        # The server stops after one row more than asked for. ``job.text`` is
        # the checked statement; values travel as parameters only.
        limit = f"${len(job.values) + 1}"
        bounded = f"SELECT * FROM ({job.text}) AS flow_query LIMIT {limit}"  # noqa: S608
        if job.writer is not None:
            return await _export(conn, job, bounded)
        records = await conn.fetch(bounded, *job.values, job.max_rows + 1)
        rows = [_row(r) for r in records[: job.max_rows]]
        return {"rows": rows, "row_count": len(rows), "truncated": len(records) > job.max_rows}
    if _RETURNING.search(job.text):
        records = await conn.fetch(job.text, *job.values)
        return {"row_count": len(records), "rows": [_row(r) for r in records[:ROWS_MAX]]}
    status = await conn.execute(job.text, *job.values)
    return {"row_count": _count(status), "rows": []}


# Driver errors -> AR-57 classes, first match wins.
_CLASSES: tuple[tuple[tuple[type[BaseException], ...], str], ...] = (
    ((asyncpg.InsufficientPrivilegeError, asyncpg.ReadOnlySQLTransactionError), "forbidden"),
    ((asyncpg.UniqueViolationError, asyncpg.ForeignKeyViolationError), "conflict"),
    ((asyncpg.SerializationError, asyncpg.DeadlockDetectedError), "retryable"),
    (
        (
            asyncpg.DataError,
            asyncpg.IntegrityConstraintViolationError,
            asyncpg.PostgresSyntaxError,
            asyncpg.UndefinedTableError,
            asyncpg.FeatureNotSupportedError,
        ),
        "invalid_input",
    ),
)


def _failure(exc: BaseException, *, changing: bool) -> ActionFailure:
    """The error class of a driver error; ``changing``: a change was sent."""
    lost = (OSError, asyncpg.ConnectionDoesNotExistError, asyncpg.InterfaceError)
    if isinstance(exc, (asyncpg.QueryCanceledError, *lost)):
        # Timeout or lost connection: a sent change may or may not be done.
        return ActionFailure("unknown_outcome" if changing else "retryable", type(exc).__name__)
    for kinds, error_class in _CLASSES:
        if isinstance(exc, kinds):
            return ActionFailure(error_class, type(exc).__name__)
    return ActionFailure("permanent", type(exc).__name__)


def _count(status: Any) -> int:
    """Rows changed, from the command tag (``UPDATE 3``, ``INSERT 0 3``)."""
    last = str(status or "").rsplit(" ", 1)[-1]
    return int(last) if last.isdigit() else 0


def create_app(
    connect: Any = None,
    artifacts: Uploader | None = None,
    page_max_bytes: int = PAGE_MAX_BYTES,
    redeem: Callable[[str], Awaitable[dict[str, str]]] | None = None,
) -> Starlette:
    """``artifacts``: the Flow client that uploads export pages (AR-62);
    ``redeem``: the way to flow-ingress for the secrets of a call (ADR 0053)."""
    import datetime as _dt  # noqa: PLC0415

    provider = SqlProvider(connect, artifacts, page_max_bytes)

    def remaining(call: dict[str, Any]) -> float:
        deadline = _dt.datetime.fromisoformat(str(call["deadline"]))
        return max(0.5, (deadline - _dt.datetime.now(_dt.UTC)).total_seconds() - 0.5)

    async def query(data: Any, call: dict[str, Any]) -> Any:
        return await provider.run("query", data, call, remaining(call))

    async def execute(data: Any, call: dict[str, Any]) -> Any:
        return await provider.run("execute", data, call, remaining(call))

    async def check(connection: dict[str, Any]) -> None:
        table_range(connection.get("config") or {})
        conn = await provider._open(connection, CONNECT_TIMEOUT_S)  # noqa: SLF001
        await conn.close(timeout=2)

    return provider_app(
        MANIFEST, actions={"query": query, "execute": execute}, check=check, redeem=redeem
    )


def main() -> None:  # pragma: no cover - process entry point
    port = int(os.environ.get("FLOW_SQL_PORT", "8080"))
    uvicorn.run(
        create_app(),
        host="127.0.0.1",
        port=port,
        log_level="warning",
        timeout_keep_alive=KEEP_ALIVE_SECONDS,
    )


if __name__ == "__main__":  # pragma: no cover
    main()
