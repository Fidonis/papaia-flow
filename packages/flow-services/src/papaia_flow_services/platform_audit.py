"""Audit over the platform audit (FLO-52, PLT-19, PLT-64; ADR 0132).

In the stack (``PAPAIA_MODE=suite``) the audit store ``papaia-audit`` is the
only place where audit rows are read. Flow then

* hands every entry of its governance chain and every operator action of the
  execution layer to the audit writer of the platform kit as one
  ``papaia.audit/1`` row, in the transaction of the entry itself
  (:func:`forward`, called by :func:`papaia_flow_services.governance.append`);
* delivers the outbox from flow-control over mutual TLS with the audit client
  certificate of the source ``papaia-flow``, which the core issues from the
  ingest CA of papaia-audit (:func:`delivery`, :func:`ingest_transport`);
* has no route that reads audit rows (:data:`AUDIT_READ_OPERATIONS`).

Standalone nothing changes: the chain, its export and the read route stay.

A row names who did what on which object. It carries no detail of the chain,
no reason and no payload; a value that is not a plain identifier appears as
its SHA-256 only (FLO-52-A7, PLT-19-A4). The one exception is the flag
``selbstfreigabe`` of an approval by the author while four eyes are off
(E-18, ADR 0151). The chain in ``flow_gov`` stays the
origin record with the full entry.
"""

from __future__ import annotations

import asyncio
import contextvars
import datetime as dt
import functools
import hashlib
import logging
import os
import re
import sys
from collections.abc import AsyncIterator, Awaitable, Callable, Iterator, Mapping, Sequence
from contextlib import asynccontextmanager, contextmanager
from dataclasses import dataclass
from pathlib import Path, PurePath
from typing import Any, Protocol
from urllib.parse import urlsplit

import asyncpg
from papaia_kit.audit import audit_schema
from papaia_kit.audit.outbox import OutboxError, OutboxStatus
from papaia_kit.audit.transport import (
    INGEST_URL,
    AsyncIngestTransport,
    HttpsIngestTransport,
    IngestError,
)
from papaia_kit.audit.writer import AsyncAuditWriter, DeliveryResult
from papaia_kit.catalog import SELF_APPROVAL_FLAG
from papaia_kit.correlation import (
    CORRELATION_HEADER,
    correlation_id_from_headers,
    is_valid_correlation_id,
    new_correlation_id,
)

from papaia_flow_engine.run_identity import is_service_account
from papaia_flow_services import names

__all__ = [
    "AUDIT_CLIENT_ENV",
    "AUDIT_CLIENT_FILES",
    "AUDIT_READ_OPERATIONS",
    "AUDIT_SOURCE",
    "CHANNEL_AZP",
    "CHANNEL_SERVICE",
    "CLIENT_MISSING",
    "CLIENT_UNUSABLE",
    "EVENTS",
    "FLO_52_A1",
    "OPERATOR_ACTIONS",
    "STEP_CALL",
    "TRIAL_EXCHANGE",
    "TRIAL_PURPOSE",
    "AuditClientTransport",
    "Delivery",
    "Forwarder",
    "IngestError",
    "ModeError",
    "OutboxConnection",
    "OutboxError",
    "attach",
    "channel_headers",
    "configure",
    "correlation_of",
    "current_correlation",
    "delivery",
    "forward",
    "forward_rows",
    "forwarder",
    "from_channel",
    "ingest_transport",
    "numbered",
    "outbox_grants",
    "outbox_status",
    "delivery_grants",
    "record_step_call",
    "request",
    "reset",
    "stack_mode",
    "step_call",
    "submission",
    "trial_exchange",
    "version_of",
    "writer_name",
]

MODE_ENV = "PAPAIA_MODE"
STACK = "suite"
STANDALONE = ("", "standalone")
INGEST_URL_ENV = "PAPAIA_AUDIT_INGEST_URL"
FORMAT = "papaia.audit/1"
# The prefix of Flow's catalog ids (``flow.<object kind>``).
SOURCE = "flow"
# Flow's audit source at papaia-audit: the common name of the client
# certificate the core issues for it. papaia-audit takes the source from that
# certificate and stores a row only when its writer names the same source.
AUDIT_SOURCE = "papaia-flow"
# flow-control's copy of the audit client folder the core writes for the
# source (``infra/audit/clients/papaia-flow``): the client certificate and key
# of the ingest CA, and that CA, against which the server is checked.
AUDIT_CLIENT_ENV = "FLOW_AUDIT_CLIENT_DIR"
AUDIT_CLIENT_FILES = ("ca.crt", "client.crt", "client.key")
# The detail of a delivery that cannot open TLS for want of these files
# (IngestError "tls"); the kit's writer logs it at every attempt.
CLIENT_MISSING = "audit_client_missing"
CLIENT_UNUSABLE = "audit_client_unusable"

log = logging.getLogger("papaia.flow.audit")

# Operations of the API that answer with audit rows. In the stack they are
# refused for everyone (ISB-P16, RE-29): reading goes over papaia-audit.
AUDIT_READ_OPERATIONS = frozenset({"list_audit"})

# Entries the platform format names as events of their own; every other
# entry is an ``operation``.
EVENTS = {
    "delegation.created": "delegation_granted",
    "delegation.ended": "delegation_revoked",
    # The delegation flow.run of a person (FL-15, D-09; ADR 0137).
    "run_delegation.granted": "delegation_granted",
    "run_delegation.redeemed": "delegation_redeemed",
    "run_delegation.revoked": "delegation_revoked",
    "run_delegation.expired": "delegation_revoked",
    "binding.bootstrapped": "role_changed",
    "binding.created": "role_changed",
    "binding.revoked": "role_changed",
    # Persons and their role at the bundled identity provider (flowctl persons).
    "person.added": "role_changed",
    "person.changed": "role_changed",
    "person.removed": "role_changed",
    # Rights on service accounts of workflows (ADR 0152).
    "service_account_right.granted": "role_changed",
    "service_account_right.revoked": "role_changed",
    # The module actions of a restore in the stack (ADR 0160).
    "restore.erasure_replayed": "erasure_replayed",
    "restore.post_restore_applied": "post_restore_applied",
    # Shares of the library (FL-03, ADR 0156).
    "share.created": "role_changed",
    "share.revoked": "role_changed",
    # The check grant of the check folder (FLO-20-A3, ADR 0176).
    "check_grant.granted": "role_changed",
    "check_grant.revoked": "role_changed",
    "kill_on": "emergency_stop_set",
    "kill_off": "emergency_stop_lifted",
}
# Operator actions of the execution layer (its audit table, AR-48), and the
# start of a run, which the layer reports through the same hook.
OPERATOR_ACTIONS = (
    "cancel",
    "continue",
    "erase",
    "kill_off",
    "kill_on",
    "restrict_off",
    "restrict_on",
    "run.started",
)
# Operation of the row for a call of a step to a target (FLO-52-A1, PLT-19-A1).
STEP_CALL = "step.call"
# The ten actions of FLO-52-A1 and the operation of the one row each gives.
# Creating and changing a draft are both a stored draft; the version in the
# object reference tells them apart.
FLO_52_A1 = {
    "create_workflow": "workflow.draft_saved",
    "change_workflow": "workflow.draft_saved",
    "submit_release": "release.submitted",
    "approve_release": "release.decided",
    "activate_release": "workflow.activated",
    "share_workflow": "share.created",
    "start_run": "run.started",
    "decide_approval": "approval.decided",
    "write_to_target": STEP_CALL,
    "set_kill_switch": "kill_on",
}
# Headers of the command channel from flow-api to flow-control (ADR 0044):
# the correlation id under its platform name, the authorized party of the
# token and the service identity that called flow-api. flow-control takes
# them from the client certificate ``service/api`` only.
CHANNEL_AZP = "X-Flow-Azp"
CHANNEL_SERVICE = "X-Flow-Service"

_EFFECTS = {
    "access.simulated": "check",
    "erase": "delete",
    "notification.redelivered": "send",
    # A notice sent on the next channel after a 404 (ADR 0150).
    "notification.fallback": "send",
    "person.data_exported": "read",
    "person.notifications_erased": "delete",
    "restore.erasure_replayed": "delete",
    "restore.post_restore_applied": "write",
    "run.erased": "delete",
    "secret.delivered": "read",
    "state.erased": "delete",
    "support.view_opened": "read",
    "webhook.answered": "send",
}
_DENIED = ("refused", "blocked", "invalid")
_FAILED = ("failed",)
# Actors that are parts of Flow itself, not persons.
_COMPONENTS = re.compile(r"^(flow-[a-z-]+|bootstrap)$|^(flow-[a-z-]+|service|worker|provider)/")

_SUBJECT = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:@|+-]{0,254}")
_CLIENT = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,127}")
_REFERENCE = _CLIENT
_OBJECT_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:/@+-]{0,255}")
_TYPE = re.compile(r"[a-z][a-z0-9_]{0,63}")
_OPERATION = re.compile(r"[a-z][a-z0-9_]*(\.[a-z][a-z0-9_]*)*")
_OPERATION_MAX = 64
_COMPONENT = re.compile(r"flow-([a-z][a-z0-9_.-]{0,62})")
_VERSION = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,99}")
_RESULTS = ("allowed", "denied", "error")
_ERROR_CODE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}")
# Effects of a step that change something at the target; a read gives no row.
_STEP_EFFECTS = {"write": "write", "send": "send", "delete": "delete"}
_STEP_RESULTS = {"ok": "allowed", "forbidden": "denied", "auth": "denied", "refused": "denied"}
_CATALOG_PART = re.compile(r"[a-z0-9][a-z0-9_-]{0,62}")
_ROLE_NAME = re.compile(r"[a-z_][a-z0-9_]{0,62}")


class ModeError(RuntimeError):
    """``PAPAIA_MODE`` or a setting the stack needs is unusable; the start is refused."""


def stack_mode(env: Mapping[str, str] | None = None) -> bool:
    """True in the stack. An unknown value is refused: a typing error must not
    turn the stack into a standalone Flow that reads its own audit rows."""
    value = (os.environ if env is None else env).get(MODE_ENV, "").strip()
    if value == STACK:
        return True
    if value in STANDALONE:
        return False
    raise ModeError(f"{MODE_ENV} must be 'suite', 'standalone' or unset")


def writer_name(program: str | None = None) -> str:
    """``papaia-flow/<component>`` from the name of the program (``flow-api``),
    else ``papaia-flow``: the writer names the audit source of the client
    certificate, or papaia-audit refuses the row and every later one waits."""
    name = PurePath(sys.argv[0] if program is None else program).name
    match = _COMPONENT.fullmatch(name)
    return f"{AUDIT_SOURCE}/{match.group(1)}" if match else AUDIT_SOURCE


# -- what the request says ---------------------------------------------------------------


@dataclass(frozen=True)
class _Request:
    correlation_id: str | None = None
    azp: str | None = None
    # The token subject of a service identity that calls the API.
    service: str | None = None


_REQUEST: contextvars.ContextVar[_Request | None] = contextvars.ContextVar(
    "papaia_flow_audit_request", default=None
)


@contextmanager
def request(
    *, correlation_id: str | None = None, azp: str | None = None, service: str | None = None
) -> Iterator[None]:
    """Correlation id and authorized party of the request in which rows are written."""
    token = _REQUEST.set(_Request(correlation_id, azp, service))
    try:
        yield
    finally:
        _REQUEST.reset(token)


def current_correlation() -> str | None:
    """The correlation id of the request in which rows are written now."""
    asked = _REQUEST.get()
    return None if asked is None else asked.correlation_id


def correlation_of(headers: Mapping[str, str]) -> str:
    """The accepted ``X-Papaia-Correlation-Id`` of a request; a missing or
    invalid value is replaced by a new id and recorded nowhere."""
    return correlation_id_from_headers(headers)


def _client(value: object) -> str | None:
    """A client id as the platform format takes it, else None."""
    if isinstance(value, str) and _CLIENT.fullmatch(value) and not _token_shape().search(value):
        return value
    return None


def channel_headers() -> dict[str, str]:
    """What flow-api hands to flow-control with a command: the correlation id
    and the authorized party of the request, so the rows flow-control writes
    for the command carry them (ADR 0132, open point closed by FLO-072)."""
    asked = _REQUEST.get()
    if asked is None:
        return {}
    headers: dict[str, str] = {}
    if is_valid_correlation_id(asked.correlation_id):
        headers[CORRELATION_HEADER] = asked.correlation_id
    for name, value in ((CHANNEL_AZP, asked.azp), (CHANNEL_SERVICE, asked.service)):
        checked = _client(value)
        if checked is not None:
            headers[name] = checked
    return headers


def from_channel(headers: Mapping[str, str]) -> dict[str, str | None]:
    """The arguments of :func:`request` from the headers of a command. An
    invalid correlation id is replaced by a new one, an invalid client id is
    dropped (the row then names Flow's own client)."""
    return {
        "correlation_id": correlation_of(headers),
        "azp": _client(headers.get(CHANNEL_AZP.lower(), headers.get(CHANNEL_AZP))),
        "service": _client(headers.get(CHANNEL_SERVICE.lower(), headers.get(CHANNEL_SERVICE))),
    }


# -- one row -----------------------------------------------------------------------------


@functools.cache
def _token_shape() -> re.Pattern[str]:
    pattern: str = audit_schema()["$defs"]["token_free"]["not"]["pattern"]
    return re.compile(pattern)


def _checksum(value: str) -> str:
    return "sha256:" + hashlib.sha256(value.encode("utf-8", "surrogatepass")).hexdigest()


def _identifier(value: object, shape: re.Pattern[str]) -> str:
    """``value`` when it is a plain identifier, else its checksum: a name with
    other characters, a text or a secret never enters a row."""
    text = value if isinstance(value, str) else str(value)
    if shape.fullmatch(text) and not _token_shape().search(text):
        return text
    return _checksum(text)


def _operation(action: str) -> str:
    if len(action) <= _OPERATION_MAX and _OPERATION.fullmatch(action):
        return action
    return "sha256_" + hashlib.sha256(action.encode("utf-8", "surrogatepass")).hexdigest()[:48]


def _result(action: str) -> str:
    last = action.rsplit(".", 1)[-1]
    if last.endswith(_FAILED):
        return "error"
    if last.endswith(_DENIED):
        return "denied"
    return "allowed"


def _now() -> str:
    now = dt.datetime.now(dt.UTC)
    return now.strftime("%Y-%m-%dT%H:%M:%S.") + f"{now.microsecond // 1000:03d}Z"


def version_of(detail: Mapping[str, Any]) -> str | None:
    """The version of the object an entry names, from its detail: the
    version of a workflow, else its release, else its stored deployment (a
    draft has no version yet)."""
    for key, prefix in (("version", ""), ("release", "release-"), ("deployment", "deployment-")):
        value = detail.get(key)
        if isinstance(value, bool) or not isinstance(value, int | str):
            continue
        text = f"{prefix}{value}"
        if _VERSION.fullmatch(text):
            return text
    return None


def submission(  # noqa: PLR0913 - the fields of one row
    action: str,
    *,
    object_kind: str,
    object_id: str,
    actor: str,
    writer: str,
    time: str | None = None,
    self_approval: bool = False,
    version: str | None = None,
    result: str | None = None,
    error_code: str | None = None,
) -> dict[str, Any]:
    """The ``papaia.audit/1`` submission of one entry. Total: every input gives
    a row the writer of the kit accepts. ``self_approval``: the entry is an
    approval by the author while four eyes are off (E-18); an allowed row
    then carries ``detail.selbstfreigabe``, the only detail a row names.
    ``version`` is appended to the object id (``<id>@<version>``, FLO-52-A1);
    ``result`` and ``error_code`` replace what the action name says (a
    command that failed)."""
    asked = _REQUEST.get() or _Request()
    correlation = asked.correlation_id
    azp = asked.azp
    kind = object_kind if _TYPE.fullmatch(object_kind) else ""
    component = bool(_COMPONENTS.match(actor))
    service = component or (asked.service is not None and asked.service == actor)
    # A component is named as Flow names it; '/' is no character of a client id.
    who = _identifier(
        actor.replace("/", ":") if component else actor, _CLIENT if service else _SUBJECT
    )
    named = _identifier(object_id, _OBJECT_ID)
    if version is not None and _VERSION.fullmatch(version) and named == object_id:
        named = _identifier(f"{object_id}@{version}", _OBJECT_ID)
    object_ref = {"type": kind or "object", "id": named}
    row: dict[str, Any] = {
        "format": FORMAT,
        "time": time or _now(),
        "correlation_id": correlation
        if is_valid_correlation_id(correlation)
        else new_correlation_id(),
        "writer": writer,
        "result": result if result in _RESULTS else _result(action),
        "event": EVENTS.get(action, "operation"),
        # Flow is the server of its own operations.
        "role": "server",
        "sub": who,
        "identity_kind": "service" if service else "person",
        "azp": azp
        if isinstance(azp, str) and _CLIENT.fullmatch(azp) and not _token_shape().search(azp)
        else names.API,
        "catalog_id": f"{SOURCE}.{kind or 'object'}",
        "operation": _operation(action),
        "effect": _EFFECTS.get(action, "write"),
        "object_ref": object_ref,
    }
    if service:
        row["service_account"] = who
    if row["result"] != "allowed" and error_code is not None and _ERROR_CODE.fullmatch(error_code):
        row["error_code"] = error_code
    if self_approval and row["result"] == "allowed":
        row["detail"] = {SELF_APPROVAL_FLAG: True}
    if kind == "run" and _REFERENCE.fullmatch(object_id) and not _token_shape().search(object_id):
        row["context"] = {"run": object_id}
    return row


def _catalog_part(value: str) -> str:
    text = value.lower().replace(".", "_")
    return text if _CATALOG_PART.fullmatch(text) else _checksum(value)[7:23]


def caller_identity(
    identity: Mapping[str, Any] | None, started_by: str | None
) -> tuple[str, str | None]:
    """Kind and subject a step call is made as: the named identity of the run
    (FLO-28), else, for a run from before it, the person or service that
    started it. A starter is a service when it is a service account of Flow
    or a client (``service/...``); anybody else is a person, never hashed as
    if it were a client."""
    if identity and identity.get("identity_kind"):
        return str(identity["identity_kind"]), identity.get("subject") or started_by or None
    who = started_by or ""
    if not who or is_service_account(who) or who.startswith("service/"):
        return "service", who or None
    return "person", who


def step_call(  # noqa: PLR0913 - the facts of one call
    *,
    provider: str,
    action: str,
    effect: str,
    outcome: str,
    run_id: int,
    step_id: str,
    identity_kind: str | None,
    subject: str | None,
    writer: str,
    correlation_id: str | None = None,
) -> dict[str, Any] | None:
    """The row of one call of a step to a target, from the side of Flow
    (``role: caller``; PLT-19-A1, FLO-52-A1): target, capability, effect and
    result, never arguments or output. A call that only reads gives none."""
    kind = _STEP_EFFECTS.get(effect)
    if kind is None:
        return None
    service = identity_kind != "person"
    who = subject or "flow"
    row = submission(
        STEP_CALL,
        object_kind="target",
        object_id=provider,
        actor=who,
        writer=writer,
        result=_STEP_RESULTS.get(outcome, "error"),
    )
    if is_valid_correlation_id(correlation_id):
        row["correlation_id"] = correlation_id
    row["role"] = "caller"
    row["effect"] = kind
    row["catalog_id"] = f"{_catalog_part(provider)}.{_catalog_part(action)}"
    row["identity_kind"] = "service" if service else "person"
    if service:
        row["sub"] = row["service_account"] = _identifier(who, _CLIENT)
    else:
        row["sub"] = _identifier(who, _SUBJECT)
        row.pop("service_account", None)
    if row["result"] != "allowed":
        row["error_code"] = outcome if _ERROR_CODE.fullmatch(outcome) else "unknown"
    step = {"run": str(run_id)} if run_id >= 1 else {}
    if _REFERENCE.fullmatch(step_id) and not _token_shape().search(step_id):
        step["step"] = step_id
    if step:
        row["context"] = step
    return row


# The purpose of the exchanges of a test run (ADR 0180): what "In meinem Namen"
# of the personal area names as the purpose of each entry.
TRIAL_PURPOSE = "flow.trial"
TRIAL_EXCHANGE = "trial.exchange"


def trial_exchange(  # noqa: PLR0913 - the facts of one exchange
    *,
    subject: str,
    audience: str,
    workflow: str,
    step: str,
    result: str,
    writer: str,
    error_code: str | None = None,
) -> dict[str, Any]:
    """The row of one exchange of a test run's token for the audience of a
    reading step (PLT-58-A7, FLO-06; ADR 0180): the person, module and
    purpose (``catalog_id`` ``flow.trial``), the audience, the time and the
    correlation id of the start; ``delegation_redeemed`` as a redemption of
    the run delegation is. Never a token, an input or an output."""
    row = submission(
        TRIAL_EXCHANGE,
        object_kind="workflow",
        object_id=workflow,
        actor=subject,
        writer=writer,
        result=result if result in _RESULTS else "error",
        error_code=error_code,
    )
    row["event"] = EVENTS["run_delegation.redeemed"]
    row["role"] = "caller"
    row["identity_kind"] = "person"
    row["sub"] = _identifier(subject, _SUBJECT)
    row.pop("service_account", None)
    row["azp"] = names.ENGINE
    row["aud"] = _identifier(audience, _CLIENT)
    row["catalog_id"] = TRIAL_PURPOSE
    row["effect"] = "read"
    context = {"app": workflow} if _REFERENCE.fullmatch(workflow) else {}
    if _REFERENCE.fullmatch(step) and not _token_shape().search(step):
        context["step"] = step
    if context:
        row["context"] = context
    return row


# -- the outbox of the kit on asyncpg ----------------------------------------------------


def numbered(sql: str) -> str:
    """A statement of the kit (``%s``) with the numbered parameters of asyncpg."""
    parts = sql.split("%s")
    return "".join(
        part + (f"${i}" if i < len(parts) else "") for i, part in enumerate(parts, start=1)
    )


class _Fetching(Protocol):
    async def fetch(self, query: str, *args: Any) -> Sequence[Any]: ...


class _Rows:
    def __init__(self, rows: Sequence[Any]) -> None:
        self._rows = [tuple(r) for r in rows]

    async def fetchone(self) -> tuple[Any, ...] | None:
        return self._rows[0] if self._rows else None

    async def fetchall(self) -> list[tuple[Any, ...]]:
        return list(self._rows)


class OutboxConnection:
    """An asyncpg connection in the shape the async writer of the kit calls.

    ``commit`` does nothing: a row is written in the transaction of the
    caller, which alone ends it; the delivery runs each statement on its own.
    """

    def __init__(self, con: _Fetching) -> None:
        self._con = con

    async def execute(self, sql: str, params: Sequence[Any] = (), /) -> _Rows:
        return _Rows(await self._con.fetch(numbered(sql), *params))

    async def commit(self) -> None:
        return None


def _role(role: str) -> str:
    if not _ROLE_NAME.fullmatch(role):
        raise ValueError(f"invalid role name {role!r}")
    return role


def outbox_grants(role: str) -> list[str]:
    """A role that writes entries appends rows: it takes the next number and
    inserts. It cannot read, change or delete a row."""
    role = _role(role)
    return [
        f"GRANT SELECT (id, last_source_seq) ON public.audit_outbox_state TO {role}",
        f"GRANT UPDATE (last_source_seq) ON public.audit_outbox_state TO {role}",
        f"GRANT INSERT ON public.audit_outbox TO {role}",
    ]


def delivery_grants(role: str) -> list[str]:
    """The delivering role reads the oldest rows and deletes acknowledged ones."""
    role = _role(role)
    return [f"GRANT SELECT, DELETE ON public.audit_outbox TO {role}"]


class _NoIngest:
    """A process that only writes rows delivers none."""

    async def send(self, body: bytes) -> bytes:
        raise IngestError("unreachable", "no delivery in this process")


class _NoConnection:
    """A process that only writes rows uses the connection of its caller."""

    async def __aenter__(self) -> Any:
        raise OutboxError("this writer has no connection of its own")

    async def __aexit__(self, *_exc: object) -> None:
        return None


class Forwarder:
    """Writes rows into the outbox, in the transaction of the caller."""

    def __init__(self, writer: str) -> None:
        self.writer = writer
        self._kit = AsyncAuditWriter(_NoConnection, _NoIngest(), dialect="postgres")

    async def record(
        self,
        con: asyncpg.Connection,
        action: str,
        *,
        object_kind: str,
        object_id: str,
        actor: str,
        self_approval: bool = False,
        version: str | None = None,
        result: str | None = None,
        error_code: str | None = None,
    ) -> int:
        row = submission(
            action,
            object_kind=object_kind,
            object_id=object_id,
            actor=actor,
            writer=self.writer,
            self_approval=self_approval,
            version=version,
            result=result,
            error_code=error_code,
        )
        return await self._kit.write(OutboxConnection(con), row)

    async def write(self, con: asyncpg.Connection, row: Mapping[str, object]) -> int:
        """A submission the kit built; the writer of the kit checks it."""
        return await self._kit.write(OutboxConnection(con), dict(row))


class Delivery:
    """The delivery loop of the outbox; one per installation, in flow-control."""

    def __init__(self, pool: asyncpg.Pool, transport: AsyncIngestTransport) -> None:
        @asynccontextmanager
        async def connect() -> AsyncIterator[OutboxConnection]:
            async with pool.acquire() as con:
                yield OutboxConnection(con)

        self._kit = AsyncAuditWriter(connect, transport, dialect="postgres")

    async def deliver_once(self) -> DeliveryResult:
        return await self._kit.deliver_once()

    async def status(self) -> OutboxStatus:
        return await self._kit.status()

    async def run(self, stop: Any) -> None:
        await self._kit.run(stop)


def delivery(pool: asyncpg.Pool, transport: AsyncIngestTransport) -> Delivery:
    return Delivery(pool, transport)


def _ingest_url(url: str) -> str:
    """The rules of the kit's transport for the address, checked at the start
    already, while the certificate may still be missing: https only, a host,
    no user information, no query or fragment."""
    parts = urlsplit(url)
    if parts.scheme != "https":
        raise ValueError("audit ingest requires an https URL; plaintext is refused")
    if not parts.hostname or parts.username or parts.password:
        raise ValueError("audit ingest URL needs a host and no user information")
    if parts.query or parts.fragment:
        raise ValueError("audit ingest URL must not carry a query or fragment")
    return url


def _stamp(path: Path) -> tuple[int, int, int]:
    """What changes when a file is replaced or rewritten."""
    found = path.stat()
    return found.st_ino, found.st_mtime_ns, found.st_size


# The state of a transport that has not looked at its folder yet.
_UNCHECKED = "unchecked"


class AuditClientTransport:
    """The transport to the ingest of papaia-audit with Flow's audit client
    folder (``FLOW_AUDIT_CLIENT_DIR``).

    The kit's transport makes the call: https only, the server checked
    against ``ca.crt`` of the folder (the ingest CA of the core) with its
    host name, ``client.crt`` always presented. The files are read at the
    first delivery and again whenever one of them changes, so a certificate
    the core issues or replaces later is used as soon as flow-pki-init has
    copied it, without restarting flow-control.
    Without usable files a delivery fails with :class:`IngestError` ``tls``
    and the detail :data:`CLIENT_MISSING` or :data:`CLIENT_UNUSABLE`: the
    kit keeps the rows in the outbox and logs the reason at every attempt.
    """

    def __init__(self, directory: Path, url: str = INGEST_URL) -> None:
        self.directory = directory
        self.url = _ingest_url(url)
        self._loaded: tuple[tuple[int, int, int], ...] | None = None
        self._transport: HttpsIngestTransport | None = None
        self._reported: str | None = _UNCHECKED

    def _paths(self) -> list[Path]:
        return [self.directory / name for name in AUDIT_CLIENT_FILES]

    def _failed(self, detail: str) -> IngestError:
        self._loaded, self._transport = None, None
        self._report(detail)
        return IngestError("tls", detail)

    def _current(self) -> HttpsIngestTransport:
        ca, cert, key = self._paths()
        try:
            stamp = (_stamp(ca), _stamp(cert), _stamp(key))
        except OSError:
            raise self._failed(CLIENT_MISSING) from None
        if self._transport is None or stamp != self._loaded:
            try:
                self._transport = HttpsIngestTransport(
                    cert_file=cert, key_file=key, ca_file=ca, url=self.url
                )
            except ValueError:
                # The kit's message names no file content; ours names none either.
                raise self._failed(CLIENT_UNUSABLE) from None
            self._loaded = stamp
        self._report(None)
        return self._transport

    def _report(self, problem: str | None) -> None:
        """One line per change of the state, so the log of a long wait names
        the cause once and the kit's lines name it at every attempt."""
        if problem == self._reported:
            return
        self._reported = problem
        if problem is None:
            log.info("audit rows go to %s with the certificate in %s", self.url, self.directory)
        elif problem == CLIENT_MISSING:
            missing = [path.name for path in self._paths() if not path.is_file()]
            log.warning(
                "audit client certificate of %s missing (%s in %s): the audit rows wait in"
                " the outbox until the core issues it",
                AUDIT_SOURCE,
                ", ".join(missing) or "folder unreadable",
                self.directory,
            )
        else:
            log.warning(
                "audit client certificate of %s in %s cannot be loaded: the audit rows wait"
                " in the outbox",
                AUDIT_SOURCE,
                self.directory,
            )

    def check(self) -> str | None:
        """Read the folder now: None when the certificate can be used, else the
        detail a delivery would fail with."""
        try:
            self._current()
        except IngestError as error:
            return error.detail
        return None

    def send_now(self, body: bytes) -> bytes:
        """One batch, blocking; the files are read again when one changed."""
        return self._current().send(body)

    async def send(self, body: bytes) -> bytes:
        return await asyncio.to_thread(self.send_now, body)


def ingest_transport(env: Mapping[str, str]) -> AuditClientTransport:
    """The transport to the ingest of papaia-audit with the audit client
    folder of ``FLOW_AUDIT_CLIENT_DIR`` (:class:`AuditClientTransport`). A
    missing setting or an address that is not https stops the start: both
    are mistakes of the delivery. Missing or unusable files do not: the rows
    wait in the outbox until the core issues the certificate."""
    folder = env.get(AUDIT_CLIENT_ENV, "").strip()
    if not folder:
        raise ModeError(f"{MODE_ENV}=suite needs {AUDIT_CLIENT_ENV} for the delivery of audit rows")
    return AuditClientTransport(Path(folder), env.get(INGEST_URL_ENV, "").strip() or INGEST_URL)


# -- the forwarder of this process -------------------------------------------------------

_UNSET: Any = object()
_forwarder: Any = _UNSET


def configure(env: Mapping[str, str] | None = None, program: str | None = None) -> Forwarder | None:
    """Decide once per process: a forwarder in the stack, None standalone."""
    global _forwarder  # noqa: PLW0603 - the one mode of the process
    _forwarder = Forwarder(writer_name(program)) if stack_mode(env) else None
    return forwarder()


def forwarder() -> Forwarder | None:
    """The forwarder of this process. Every process that writes entries reads
    the mode from its environment on the first entry, so none can forget it."""
    if _forwarder is _UNSET:
        return configure()
    found: Forwarder | None = _forwarder
    return found


def reset() -> None:
    """Forget the mode (tests)."""
    global _forwarder  # noqa: PLW0603
    _forwarder = _UNSET


async def forward(  # noqa: PLR0913 - the fields of one row
    con: asyncpg.Connection,
    action: str,
    *,
    object_kind: str,
    object_id: str,
    actor: str,
    self_approval: bool = False,
    version: str | None = None,
    result: str | None = None,
    error_code: str | None = None,
) -> None:
    """One row for one entry, inside the open transaction of ``con``; nothing standalone."""
    active = forwarder()
    if active is not None:
        await active.record(
            con,
            action,
            object_kind=object_kind,
            object_id=object_id,
            actor=actor,
            self_approval=self_approval,
            version=version,
            result=result,
            error_code=error_code,
        )


async def forward_rows(con: asyncpg.Connection, rows: Sequence[Mapping[str, object]]) -> None:
    """Rows the kit built itself (the erasure journal), inside the open
    transaction of ``con``; nothing standalone."""
    active = forwarder()
    if active is not None:
        for row in rows:
            await active.write(con, row)


async def record_step_call(pool: asyncpg.Pool, row: Mapping[str, object] | None) -> None:
    """The row of a step call (:func:`step_call`) in a transaction of its own;
    nothing standalone or for a call that only reads."""
    active = forwarder()
    if active is None or row is None:
        return
    async with pool.acquire() as con, con.transaction():
        await active.write(con, row)


async def outbox_status(con: _Fetching) -> tuple[int, float] | None:
    """Rows waiting in the outbox and the age in seconds of the oldest one;
    None where the outbox does not exist (a database without the stack)."""
    found = await con.fetch("SELECT to_regclass('public.audit_outbox') IS NOT NULL AS present")
    if not found or not found[0][0]:
        return None
    rows = await con.fetch(
        "SELECT count(*), coalesce(extract(epoch FROM clock_timestamp()"
        " - min(created_at)::timestamptz), 0)::float8 FROM public.audit_outbox"
    )
    depth, age = rows[0][0], rows[0][1]
    return int(depth), max(0.0, float(age))


class _Audited(Protocol):
    audit_forward: Callable[..., Awaitable[None]] | None
    start_forward: Callable[..., Awaitable[None]] | None
    new_correlation: Callable[[], str] | None


class _Start(Protocol):
    """What the execution layer knows of a new run (``RunStart``)."""

    deployment_digest: str
    started_by: str
    identity: Any
    correlation_id: str | None


def attach(layer: _Audited) -> None:
    """Operator actions of the execution layer (kill switch, cancel, erase)
    and the start of a run give a row as well, in the transaction of the
    action. A run started without a correlation id (a trigger) gets a new
    one, so every later row of the run and the use of a registry account
    carry the id of its start."""

    async def operator(
        con: asyncpg.Connection, action: str, actor: str, run_id: int | None, scope: str | None
    ) -> None:
        await forward(
            con,
            action,
            object_kind="run" if run_id is not None else "scope",
            object_id=str(run_id) if run_id is not None else (scope or "installation"),
            actor=actor,
        )

    layer.audit_forward = operator
    layer.start_forward = started
    layer.new_correlation = new_correlation_id


async def started(con: asyncpg.Connection, run_id: int, start: _Start) -> None:
    """The row of a new run (FLO-52-A1): the person who started it, also for
    a run that acts as a service account; a run nobody started (a trigger)
    names the service account it acts as. The object is the run with the
    deployment it runs."""
    asked = _REQUEST.get() or _Request()
    identity = start.identity
    actor, service = start.started_by, asked.service
    if not actor and identity is not None:
        actor = str(identity.subject)
        if identity.identity_kind == "service":
            service = actor
    correlation = start.correlation_id if is_valid_correlation_id(start.correlation_id) else None
    with request(correlation_id=correlation, azp=asked.azp, service=service):
        await forward(
            con,
            "run.started",
            object_kind="run",
            object_id=str(run_id),
            actor=actor or "flow-control",
            version=start.deployment_digest,
        )
