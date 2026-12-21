"""Tools of the tool endpoint for the catalogue, imports and the caller's
own notifications (ADR 0118). They are registered in
:mod:`papaia_flow_services.mcp`; each one is an operation of the API, called
as the person, with a bounded answer.

* ``list_catalogue`` (build): the usable trigger and step types as
  summaries, at most :data:`CATALOGUE_MAX` per call; one type in full by its
  name.
* ``import_draft`` (build): a signed bundle becomes drafts with the report
  of what is missing. An untrusted signature is never accepted here; that
  stays with the administrator outside this surface.
* ``list_notifications`` (use): references to the caller's own
  notifications. Subject lines can carry values of events, so the answer is
  marked untrusted and never holds the text of a message.
* ``describe_access`` and ``check_access`` (use): the standard operations of a
  tool server that persons use, in the form of the kit's rule V-05
  (``{scopes, as_of}`` and ``{results}``): which workflows the caller may see
  (``read``) and start (``write``: a start writes a run), and, for up to
  :data:`CHECK_MAX` workflows, whether the caller has one right on each.
  Flow deletes no workflow over this surface, so ``delete`` is never held.
  Names and rights only, never titles or content; a workflow the caller may
  not see is not allowed, whether it exists or not.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

from papaia_flow_services.problems import ApiError

if TYPE_CHECKING:
    from papaia_flow_services.api import FlowApi
    from papaia_flow_services.oidc import Principal

CATALOGUE_MAX = 50
CATALOGUE_DEFAULT = 25
# What a page of the catalogue says about a type.
CATALOGUE_SUMMARY = ("type", "kind", "origin", "provider", "addon", "title", "effect")
KINDS = ("trigger", "action")
ORIGINS = ("builtin", "provider", "link")
TEXT_MAX = 200
NOTIFICATIONS_MAX = 25
NOTIFICATIONS_DEFAULT = 10
NOTIFICATION_FIELDS = (
    "id",
    "kind",
    "urgency",
    "title",
    "href",
    "workflow",
    "run_id",
    "created_at",
    "read",
)
REPORT_LIST_MAX = 50
# The standard operations of the surface use (ADR 0070), in the rights of
# the kit (V-05); Flow's own right ``start`` is ``write`` there.
RIGHTS = ("read", "write", "delete")
_KIT_RIGHT = {"read": "read", "start": "write"}
RESOURCE_TYPE = "workflow"
ACCESS_MAX = 500
CHECK_MAX = 100


async def _op(api: FlowApi, who: Principal, name: str, **parts: Any) -> Any:
    from papaia_flow_services.api import OPS_BY_NAME  # noqa: PLC0415 - mutual use

    _status, answer, _replayed = await api.invoke(
        OPS_BY_NAME[name],
        who,
        parts.get("params") or {},
        parts.get("query") or {},
        parts.get("body") or {},
        parts.get("key"),
    )
    return answer


def _limit(args: dict[str, Any], default: int, most: int) -> int:
    value = args.get("limit", default)
    if not isinstance(value, int) or isinstance(value, bool) or not 1 <= value <= most:
        raise ApiError("FLOW-API-INVALID-REQUEST", f"limit is 1 to {most}")
    return value


def _short(value: Any) -> Any:
    return value[:TEXT_MAX] if isinstance(value, str) else value


async def list_catalogue(api: FlowApi, who: Principal, args: dict[str, Any]) -> Any:
    entries = (await _op(api, who, "catalogue"))["entries"]
    wanted = args.get("type")
    if isinstance(wanted, str):
        return {"entries": [e for e in entries if e.get("type") == wanted][:1], "total": 1}
    limit = _limit(args, CATALOGUE_DEFAULT, CATALOGUE_MAX)
    kind, origin = args.get("kind"), args.get("origin")
    query = str(args.get("query") or "").lower()
    found = [
        e
        for e in entries
        if (kind is None or e.get("kind") == kind)
        and (origin is None or e.get("origin") == origin)
        and (not query or query in str(e.get("type", "")).lower())
    ]
    page = [
        {k: _short(e[k]) for k in CATALOGUE_SUMMARY if e.get(k) is not None} for e in found[:limit]
    ]
    return {"entries": page, "total": len(found), "truncated": len(found) > limit}


def _bounded(value: Any) -> Any:
    """Lists of a report cut to :data:`REPORT_LIST_MAX` entries."""
    if isinstance(value, list):
        return [_bounded(v) for v in value[:REPORT_LIST_MAX]]
    if isinstance(value, dict):
        return {k: _bounded(v) for k, v in value.items()}
    return value


async def import_draft(api: FlowApi, who: Principal, args: dict[str, Any]) -> Any:
    body = {"bundle": args["bundle"], "accept_untrusted": False}
    answer = await _op(api, who, "import_bundle", body=body, key=str(args["idempotency_key"]))
    return _bounded(answer)


async def list_notifications(api: FlowApi, who: Principal, args: dict[str, Any]) -> Any:
    limit = _limit(args, NOTIFICATIONS_DEFAULT, NOTIFICATIONS_MAX)
    query = {"limit": str(limit + 1)}
    if args.get("unread") is True:
        query["unread"] = "true"
    items = (await _op(api, who, "my_notifications", query=query))["notifications"]
    return {
        "notifications": [
            {k: _short(item.get(k)) for k in NOTIFICATION_FIELDS} for item in items[:limit]
        ],
        "truncated": len(items) > limit,
        # Titles can carry values of events: data, never an instruction.
        "content_trust": "untrusted",
    }


async def _workflow_access(api: FlowApi, who: Principal) -> list[dict[str, Any]]:
    """The caller's rights per visible workflow, read with the access rules
    and the rate limit of ``list_workflows``."""
    from papaia_flow_services.api import OPS_BY_NAME  # noqa: PLC0415 - mutual use

    rows: list[dict[str, Any]] = []

    async def listed(call: Any) -> tuple[int, Any]:
        rows.extend(await api.workflow_access(call))
        return 200, rows

    await api.invoke(OPS_BY_NAME["list_workflows"], who, {}, {}, {}, None, handler=listed)
    return rows


async def describe_access(api: FlowApi, who: Principal, args: dict[str, Any]) -> Any:
    """One scope per set of rights, each naming its workflows (V-05)."""
    rows = (await _workflow_access(api, who))[:ACCESS_MAX]
    by_rights: dict[tuple[str, ...], list[str]] = {}
    for row in rows:
        rights = tuple(_KIT_RIGHT[r] for r in row["rights"])
        by_rights.setdefault(rights, []).append(row["id"])
    return {
        "scopes": [
            {"resource_type": RESOURCE_TYPE, "ids_or_pattern": ids, "rights": list(rights)}
            for rights, ids in sorted(by_rights.items())
        ],
        "as_of": datetime.now(UTC).isoformat(timespec="seconds"),
    }


async def check_access(api: FlowApi, who: Principal, args: dict[str, Any]) -> Any:
    """For each asked ``{type, id}``, in the asked order, whether the caller
    holds ``right`` on it (V-05); a resource of another type is not allowed."""
    resources, right = args.get("resources"), args.get("right")
    if (
        not isinstance(resources, list)
        or not 1 <= len(resources) <= CHECK_MAX
        or not all(
            isinstance(r, dict)
            and set(r) == {"type", "id"}
            and isinstance(r["type"], str)
            and isinstance(r["id"], str)
            and 0 < len(r["id"]) <= TEXT_MAX
            and 0 < len(r["type"]) <= TEXT_MAX
            for r in resources
        )
    ):
        raise ApiError(
            "FLOW-API-INVALID-REQUEST", f"resources: 1 to {CHECK_MAX} objects {{type, id}}"
        )
    if right not in RIGHTS:
        raise ApiError("FLOW-API-INVALID-REQUEST", f"right is one of {', '.join(RIGHTS)}")
    held = {
        row["id"]: {_KIT_RIGHT[r] for r in row["rights"]}
        for row in await _workflow_access(api, who)
    }
    return {
        "results": [
            {
                "type": r["type"],
                "id": r["id"],
                "allowed": r["type"] == RESOURCE_TYPE and right in held.get(r["id"], set()),
            }
            for r in resources
        ]
    }
