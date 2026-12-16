"""Channels of notifications over the API (ADR 0113, ADR 0118).

A channel hands messages to persons outside the task list. Whoever may
register providers proposes one; it is in force at once only while it stays
inside the installation with a ceiling of at most ``internal``. A channel
marked ``external``, a ceiling above ``internal`` and every change of a
channel that has either wait for a decision by a person with the right to
approve providers. The proposer decides it only while the four-eyes setting
of the platform is off, flagged ``selbstfreigabe`` (E-18, ADR 0186). Turning
a channel off reduces what leaves and takes one person.

Whatever its ceiling, an external channel sends the text of a message only
up to ``internal`` (:func:`papaia_flow_services.notifications.text_ceiling`).

A channel of kind ``webhook`` may name an internal target: one whole address
inside the installation its signed events go to (ADR 0120). Such a channel is
always a proposal, and the deciding person names the address they approve;
a decision that names none, or another, decides nothing. ``http`` is possible
only where the address says so and the profile is not ``kritis``.

flow-api reads channels and proposals with its own role; every change is a
command to flow-control (ADR 0044), chained in the transaction that makes it.
"""

from __future__ import annotations

import re
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

import asyncpg

from papaia_flow_access.matrix import Action
from papaia_flow_definition.schema import DATA_CLASSES
from papaia_flow_providers import internal_target as targets
from papaia_flow_services import governance
from papaia_flow_services.four_eyes import person_rule
from papaia_flow_services.notifications import TASKLIST, WEBHOOK_PROVIDER, above
from papaia_flow_services.problems import ApiError

if TYPE_CHECKING:
    from papaia_flow_services.api import Call, FlowApi

KINDS = ("mail", "webhook")
# Provider whose approved connection a channel of the kind delivers through.
PROVIDER_OF = {"mail": "mail", "webhook": WEBHOOK_PROVIDER}
INSIDE_CEILING = "internal"
LIST_MAX = 100
_NAME = re.compile(r"[a-z][a-z0-9_-]{0,62}")
_REASON_MAX = 500
INVALID = "FLOW-NOTIFY-CHANNEL-INVALID"
TARGET_CHANGED = "FLOW-NOTIFY-CHANNEL-TARGET-CHANGED"


@dataclass(frozen=True)
class Spec:
    kind: str
    connection: str
    max_data_class: str
    external: bool
    # One whole address inside the installation (ADR 0120); None: the
    # address of the connection.
    internal_target: str | None = None

    @property
    def reviewed(self) -> bool:
        """Needs a second person: it leaves the installation, texts above
        ``internal`` would leave through it, or it lifts the rule against
        internal addresses for one address."""
        return (
            self.external
            or above(self.max_data_class, INSIDE_CEILING)
            or self.internal_target is not None
        )


def _internal_target(
    body: Mapping[str, Any], kind: object, external: bool, strict: bool
) -> str | None:
    named = body.get("internal_target")
    if named is None:
        return None
    if kind != "webhook":
        raise ApiError(INVALID, "internal_target: only a channel of kind webhook has one")
    if external:
        raise ApiError(
            INVALID, "internal_target: a channel inside the installation is not external"
        )
    try:
        target = targets.canonical(named)
    except ValueError as exc:
        raise ApiError(INVALID, f"internal_target: {exc}") from exc
    if strict and targets.is_clear_text(target):
        raise ApiError(INVALID, "internal_target: the profile kritis refuses http")
    return target


def spec_of(
    body: Mapping[str, Any], connections: Mapping[str, Any], *, strict: bool = False
) -> Spec:
    """The channel a request describes, checked against the connections in
    force. ``strict``: the security profile ``kritis``."""
    unknown = sorted(
        set(body) - {"kind", "connection", "max_data_class", "external", "internal_target"}
    )
    if unknown:
        raise ApiError(INVALID, f"unknown field {unknown[0]}")
    kind, connection = body.get("kind"), body.get("connection")
    ceiling = body.get("max_data_class", INSIDE_CEILING)
    external = body.get("external", True)
    if kind not in KINDS:
        raise ApiError(INVALID, f"kind is one of {', '.join(KINDS)}")
    if ceiling not in DATA_CLASSES:
        raise ApiError(INVALID, "max_data_class is no data class")
    if not isinstance(external, bool):
        raise ApiError(INVALID, "external is true or false")
    binding = connections.get(connection) if isinstance(connection, str) else None
    if binding is None or getattr(binding, "provider", None) != PROVIDER_OF[kind]:
        raise ApiError(INVALID, f"connection is no approved connection of {PROVIDER_OF[kind]}")
    target = _internal_target(body, kind, external, strict)
    return Spec(str(kind), str(connection), str(ceiling), external, target)


def _name(name: object) -> str:
    if not isinstance(name, str) or not _NAME.fullmatch(name) or name == TASKLIST:
        raise ApiError(INVALID, "name: lower case letters, digits, '_' and '-'; not tasklist")
    return name


def _reason(value: object) -> str:
    if not isinstance(value, str) or not value.strip() or len(value) > _REASON_MAX:
        raise ApiError("FLOW-API-INVALID-REQUEST", f"reason: 1 to {_REASON_MAX} characters")
    return value.strip()


async def listed(pool: asyncpg.Pool) -> list[dict[str, Any]]:
    """Channels in force and open proposals, by name."""
    rows = await pool.fetch(
        "SELECT coalesce(c.name, p.name) AS name, c.kind, c.connection, c.max_data_class,"
        " c.external, coalesce(c.enabled, false) AS enabled, c.approved_by, c.approved_at,"
        " c.updated_at, c.internal_target, p.kind AS p_kind, p.connection AS p_connection,"
        " p.max_data_class AS p_class, p.external AS p_external, p.proposed_by, p.proposed_at,"
        " p.internal_target AS p_target"
        " FROM flow_api.notification_channels c"
        " FULL JOIN flow_api.notification_channel_proposals p ON p.name = c.name"
        " ORDER BY 1 LIMIT $1",
        LIST_MAX,
    )
    out = []
    for r in rows:
        proposal = None
        if r["proposed_by"] is not None:
            proposal = {
                "kind": r["p_kind"],
                "connection": r["p_connection"],
                "max_data_class": r["p_class"],
                "external": r["p_external"],
                "internal_target": r["p_target"],
                "proposed_by": r["proposed_by"],
                "proposed_at": r["proposed_at"].isoformat(),
            }
        out.append(
            {
                "name": r["name"],
                "kind": r["kind"],
                "connection": r["connection"],
                "max_data_class": r["max_data_class"],
                "external": r["external"],
                "internal_target": r["internal_target"],
                "enabled": r["enabled"],
                "approved_by": r["approved_by"],
                "approved_at": r["approved_at"].isoformat() if r["approved_at"] else None,
                "updated_at": r["updated_at"].isoformat() if r["updated_at"] else None,
                "proposal": proposal,
            }
        )
    return out


_UPSERT = (
    "INSERT INTO flow_api.notification_channels"
    " (name, kind, connection, max_data_class, external, enabled, approved_by, approved_at,"
    " internal_target)"
    " VALUES ($1, $2, $3, $4, $5, true, $6, CASE WHEN $6::text IS NULL THEN NULL"
    " ELSE clock_timestamp() END, $7)"
    " ON CONFLICT (name) DO UPDATE SET kind = $2, connection = $3, max_data_class = $4,"
    " external = $5, enabled = true, approved_by = $6, approved_at = EXCLUDED.approved_at,"
    " internal_target = $7, updated_at = clock_timestamp()"
)


@dataclass
class Channels:
    """The channel registry of flow-control."""

    pool: asyncpg.Pool

    async def configure(self, name: str, spec: Spec, *, actor: str) -> dict[str, Any]:
        async with self.pool.acquire() as con, con.transaction():
            current = await con.fetchrow(
                "SELECT max_data_class, external, internal_target"
                " FROM flow_api.notification_channels WHERE name = $1 FOR UPDATE",
                name,
            )
            # What is in force was reviewed: leaving that state is reviewed too.
            held = current is not None and (
                current["external"]
                or above(current["max_data_class"], INSIDE_CEILING)
                or current["internal_target"] is not None
            )
            detail: dict[str, Any] = {
                "kind": spec.kind,
                "connection": spec.connection,
                "max_data_class": spec.max_data_class,
                "external": spec.external,
            }
            if spec.internal_target is not None:
                detail["internal_target"] = spec.internal_target

            async def chain(action: str) -> None:
                await governance.append(
                    con, action, object_kind="channel", object_id=name, actor=actor, detail=detail
                )

            if spec.reviewed or held:
                await con.execute(
                    "INSERT INTO flow_api.notification_channel_proposals"
                    " (name, kind, connection, max_data_class, external, proposed_by,"
                    " internal_target)"
                    " VALUES ($1, $2, $3, $4, $5, $6, $7) ON CONFLICT (name) DO UPDATE SET"
                    " kind = $2, connection = $3, max_data_class = $4, external = $5,"
                    " proposed_by = $6, internal_target = $7, proposed_at = clock_timestamp()",
                    name,
                    spec.kind,
                    spec.connection,
                    spec.max_data_class,
                    spec.external,
                    actor,
                    spec.internal_target,
                )
                await chain("channel.proposed")
                return {"name": name, "state": "proposed"}
            await con.execute(
                _UPSERT, name, spec.kind, spec.connection, spec.max_data_class, False, None, None
            )
            await con.execute(
                "DELETE FROM flow_api.notification_channel_proposals WHERE name = $1", name
            )
            await chain("channel.configured")
            return {"name": name, "state": "in_force"}

    async def decide(
        self,
        name: str,
        *,
        approve: bool,
        actor: str,
        reason: str,
        internal_target: str | None = None,
        four_eyes: bool = True,
    ) -> dict[str, Any]:
        """``internal_target`` is the address the deciding person names; an
        approval holds only when it is the proposed one, letter for letter.
        The proposer decides only while ``four_eyes`` is off (ADR 0186)."""
        async with self.pool.acquire() as con, con.transaction():
            row = await con.fetchrow(
                "SELECT kind, connection, max_data_class, external, proposed_by, internal_target"
                " FROM flow_api.notification_channel_proposals WHERE name = $1 FOR UPDATE",
                name,
            )
            if row is None:
                raise ApiError("FLOW-NOTIFY-CHANNEL-NOT-PROPOSED", name)
            rule = person_rule(four_eyes, earlier=[row["proposed_by"]], approver=actor)
            if not rule.allowed:
                # Four eyes on: the proposer never decides.
                raise ApiError("FLOW-NOTIFY-CHANNEL-SAME-PERSON", "the proposer cannot decide")
            if approve and internal_target != row["internal_target"]:
                # The proposal may have changed since the person read it, or
                # the person never saw that it opens an internal address.
                raise ApiError(TARGET_CHANGED, "the decision does not name the proposed address")
            if approve:
                await con.execute(
                    _UPSERT,
                    name,
                    row["kind"],
                    row["connection"],
                    row["max_data_class"],
                    row["external"],
                    actor,
                    row["internal_target"],
                )
            await con.execute(
                "DELETE FROM flow_api.notification_channel_proposals WHERE name = $1", name
            )
            decision = "approve" if approve else "reject"
            await governance.append(
                con,
                "channel.decided",
                object_kind="channel",
                object_id=name,
                actor=actor,
                detail={
                    "decision": decision,
                    "reason": reason,
                    "external": row["external"],
                    **(
                        {"internal_target": row["internal_target"]}
                        if row["internal_target"] is not None
                        else {}
                    ),
                    **rule.detail(),
                },
            )
            return {"name": name, "state": "in_force" if approve else "rejected"}

    async def disable(self, name: str, *, actor: str, reason: str) -> dict[str, Any]:
        async with self.pool.acquire() as con, con.transaction():
            status: str = await con.execute(
                "UPDATE flow_api.notification_channels SET enabled = false,"
                " updated_at = clock_timestamp() WHERE name = $1",
                name,
            )
            if not status.endswith(" 1"):
                raise ApiError("FLOW-API-NOT-FOUND", name)
            await governance.append(
                con,
                "channel.disabled",
                object_kind="channel",
                object_id=name,
                actor=actor,
                detail={"reason": reason},
            )
            return {"name": name, "state": "disabled"}


Command = Callable[[dict[str, Any]], Awaitable[Any]]


def commands(
    pool: asyncpg.Pool,
    connections: Callable[[], Mapping[str, Any]],
    *,
    strict: bool = False,
    four_eyes: Callable[[], bool] = lambda: True,
) -> dict[str, Command]:
    """The commands of flow-control; ``connections`` gives those in force,
    ``strict`` is the security profile ``kritis``, ``four_eyes`` the setting
    flow-control follows (ADR 0186)."""
    registry = Channels(pool)

    async def configure(args: dict[str, Any]) -> Any:
        spec = spec_of(args["channel"], connections(), strict=strict)
        return await registry.configure(_name(args["name"]), spec, actor=str(args["actor"]))

    async def decide(args: dict[str, Any]) -> Any:
        return await registry.decide(
            str(args["name"]),
            approve=args["decision"] == "approve",
            actor=str(args["actor"]),
            reason=str(args["reason"]),
            internal_target=args.get("internal_target"),
            four_eyes=four_eyes(),
        )

    async def disable(args: dict[str, Any]) -> Any:
        return await registry.disable(
            str(args["name"]), actor=str(args["actor"]), reason=str(args["reason"])
        )

    return {
        "configure_notification_channel": configure,
        "decide_notification_channel": decide,
        "disable_notification_channel": disable,
    }


# -- API ------------------------------------------------------------------------------


async def list_notification_channels(api: FlowApi, call: Call) -> tuple[int, Any]:
    return 200, {"channels": await listed(api.access.pool)}


async def configure_notification_channel(api: FlowApi, call: Call) -> tuple[int, Any]:
    name = _name(call.params["name"])
    args = {"name": name, "channel": dict(call.body), "actor": api._actor(call)}  # noqa: SLF001
    return 200, await api.control.send("configure_notification_channel", args, call.command)


async def decide_notification_channel(api: FlowApi, call: Call) -> tuple[int, Any]:
    decision = call.body.get("decision")
    if decision not in ("approve", "reject"):
        raise ApiError("FLOW-API-INVALID-REQUEST", "decision is approve or reject")
    args = {
        "name": _name(call.params["name"]),
        "decision": decision,
        "reason": _reason(call.body.get("reason")),
        "actor": api._actor(call),  # noqa: SLF001
    }
    named = call.body.get("internal_target")
    if named is not None:
        if not isinstance(named, str) or len(named) > targets.URL_MAX:
            raise ApiError("FLOW-API-INVALID-REQUEST", "internal_target is an address")
        args["internal_target"] = named
    return 200, await api.control.send("decide_notification_channel", args, call.command)


async def disable_notification_channel(api: FlowApi, call: Call) -> tuple[int, Any]:
    args = {
        "name": _name(call.params["name"]),
        "reason": _reason(call.body.get("reason")),
        "actor": api._actor(call),  # noqa: SLF001
    }
    return 200, await api.control.send("disable_notification_channel", args, call.command)


_TEXT = {"type": "string"}
_CHANNEL = {
    "type": "object",
    "required": ["kind", "connection"],
    "properties": {
        "kind": {"enum": list(KINDS)},
        "connection": _TEXT,
        "max_data_class": _TEXT,
        "external": {"type": "boolean"},
        "internal_target": _TEXT,
    },
}
_REASONED = {"type": "object", "required": ["reason"], "properties": {"reason": _TEXT}}

# Keyword arguments of the operations (``papaia_flow_services.api.Op``).
OPERATIONS: tuple[dict[str, Any], ...] = (
    {
        "method": "GET",
        "path": "/notification-channels",
        "name": "list_notification_channels",
        "resource": "tasks",
        "summary": "Channels of notifications in force and proposed (ADR 0118)",
    },
    {
        "method": "POST",
        "path": "/notification-channels/{name}",
        "name": "configure_notification_channel",
        "resource": "tasks",
        "summary": "Set a channel; an external one, or a ceiling above internal, is a"
        " proposal until a second person approves",
        "action": Action.REGISTER_PROVIDER,
        "writes": True,
        "body": _CHANNEL,
    },
    {
        "method": "POST",
        "path": "/notification-channels/{name}/decision",
        "name": "decide_notification_channel",
        "resource": "tasks",
        "summary": "Approve or reject a proposed channel (never the proposer); an approval"
        " names the internal target of the proposal",
        "action": Action.APPROVE_PROVIDER,
        "writes": True,
        "body": {
            "type": "object",
            "required": ["decision", "reason"],
            "properties": {
                "decision": {"enum": ["approve", "reject"]},
                "reason": _TEXT,
                "internal_target": _TEXT,
            },
        },
    },
    {
        "method": "POST",
        "path": "/notification-channels/{name}/disable",
        "name": "disable_notification_channel",
        "resource": "tasks",
        "summary": "Turn a channel off at once",
        "action": Action.REGISTER_PROVIDER,
        "writes": True,
        "body": _REASONED,
    },
)

Handler = Callable[[Any, Any], Awaitable[tuple[int, Any]]]
HANDLERS: dict[str, Handler] = {
    "list_notification_channels": list_notification_channels,
    "configure_notification_channel": configure_notification_channel,
    "decide_notification_channel": decide_notification_channel,
    "disable_notification_channel": disable_notification_channel,
}
