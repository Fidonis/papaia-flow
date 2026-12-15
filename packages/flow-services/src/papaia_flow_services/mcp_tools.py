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
  tool server that persons use, in the form of the kit's conformance
  contract (V-05): which workflows the caller may see and start, and, for up
  to :data:`CHECK_MAX` named resources, whether the caller has one right on
  each. A workflow is the resource type ``workflow``; seeing it is the right
  ``read``, starting a run of it the right ``write``, and no caller has
  ``delete`` here. Names and rights only, never titles or content; a
  workflow the caller may not see is not allowed, whether it exists or not.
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
# The standard operations of the surface use (ADR 0070): the rights of the
# kit's contract and the Flow right behind each; ``delete`` has none.
RIGHTS = ("read", "write", "delete")
FLOW_RIGHTS = {"read": "read", "start": "write"}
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


def _as_of() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


async def _held(api: FlowApi, who: Principal) -> list[tuple[str, tuple[str, ...]]]:
    """The visible workflows with the contract rights the caller has on each."""
    return [
        (
            row["id"],
            tuple(r for r in RIGHTS if r in {FLOW_RIGHTS[f] for f in row["rights"]}),
        )
        for row in await _workflow_access(api, who)
    ]


async def describe_access(api: FlowApi, who: Principal, args: dict[str, Any]) -> Any:
    """``{scopes, as_of}``: one scope per set of rights, naming the workflows
    that carry it, at most :data:`ACCESS_MAX` workflows in all."""
    grouped: dict[tuple[str, ...], list[str]] = {}
    for name, rights in (await _held(api, who))[:ACCESS_MAX]:
        grouped.setdefault(rights, []).append(name)
    return {
        "scopes": [
            {"resource_type": RESOURCE_TYPE, "ids_or_pattern": ids, "rights": list(rights)}
            for rights, ids in sorted(grouped.items())
        ],
        "as_of": _as_of(),
    }


def _resource(item: Any) -> tuple[str, str] | None:
    if not isinstance(item, dict) or set(item) != {"type", "id"}:
        return None
    kind, name = item["type"], item["id"]
    if not all(isinstance(v, str) and 0 < len(v) <= TEXT_MAX for v in (kind, name)):
        return None
    return kind, name


async def check_access(api: FlowApi, who: Principal, args: dict[str, Any]) -> Any:
    """``{results}``: for each asked resource, in the asked order, whether the
    caller has the right; anything but a visible workflow is not allowed."""
    resources, right = args.get("resources"), args.get("right")
    asked = [_resource(r) for r in resources] if isinstance(resources, list) else []
    if not 1 <= len(asked) <= CHECK_MAX or None in asked:
        raise ApiError(
            "FLOW-API-INVALID-REQUEST", f"resources: 1 to {CHECK_MAX} objects of type and id"
        )
    if right not in RIGHTS:
        raise ApiError("FLOW-API-INVALID-REQUEST", f"right is one of {', '.join(RIGHTS)}")
    held = dict(await _held(api, who))
    return {
        "results": [
            {
                "type": kind,
                "id": name,
                "allowed": kind == RESOURCE_TYPE and right in held.get(name, ()),
            }
            for kind, name in (r for r in asked if r is not None)
        ]
    }
