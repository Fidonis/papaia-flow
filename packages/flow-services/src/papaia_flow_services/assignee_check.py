"""The check of the assignees of approvals against the installation (FLO-05,
FLO-30; addendum to ADR 0077).

An approval step, the review of a checked pass and an escalation stage name
persons, groups and roles. Before a definition is planned, submitted or
activated, and while the editor shows it, they are compared with what the
installation knows:

* a role that is no role of Flow is an error (:data:`FLOW_ROLES`); other
  roles a directory records for a person, such as the realm's default
  composite roles of the bundled provider, never name who decides;
* where the installation keeps a directory (the bundled provider or SCIM), a
  group or a person it does not know is an error, and so is a step whose
  assignees reach no active person of the directory (the starter of a run is
  never one, so a step that names nobody else can never be decided);
* a directory that does not record the roles of its persons (SCIM: ``roles``
  is NULL, "not recorded", never "none") leaves roles to the token: a role
  no person is recorded with is then the warning
  ``FLOW-APPROVAL-ROLE-UNCHECKED``, never "reaches nobody", and the notices
  of the task cannot name the persons of the role;
* without a directory (an external issuer) only the token knows groups and
  persons: an unknown group is a warning that names the group, a person id
  is not checked.

A value with an expression is decided at run time and not checked. Each
finding names the step, the field ``assignees`` and the kind and name of the
assignee for the plain text of the console (``validation.{de,en}.json``).
"""

from __future__ import annotations

from collections.abc import Iterable, Iterator, Mapping
from typing import Any

import asyncpg

from papaia_flow_access.model import RealmRole
from papaia_flow_services.approvals import directory_in_use, in_group
from papaia_flow_services.check_identity import CHECK_GROUP
from papaia_flow_services.names import CATALOG_ROLES
from papaia_flow_services.notifications import TASKLIST

UNKNOWN = "FLOW-APPROVAL-ASSIGNEE-UNKNOWN"
UNCHECKED = "FLOW-APPROVAL-GROUP-UNCHECKED"
NOBODY = "FLOW-APPROVAL-ASSIGNEE-NOBODY"
ROLE_UNCHECKED = "FLOW-APPROVAL-ROLE-UNCHECKED"
NO_CHANNEL = "FLOW-NOTIFY-NO-CHANNEL"
CODES = (UNKNOWN, UNCHECKED, NOBODY, ROLE_UNCHECKED)
KINDS = ("persons", "groups", "roles")
_KIND = {"persons": "person", "groups": "group", "roles": "role"}
# The roles of Flow in every installation: the realm roles of the access
# check and the person roles of the naming register. Only these name who
# decides; any other role of the realm is no role of the installation.
FLOW_ROLES: frozenset[str] = frozenset(r.value for r in RealmRole) | frozenset(CATALOG_ROLES)


def unknown_roles(roles: Iterable[str]) -> list[str]:
    """The roles of ``roles`` that are no role of Flow, in their order."""
    return [role for role in roles if role not in FLOW_ROLES]


def _literal(value: Any) -> bool:
    return isinstance(value, str) and bool(value) and "${" not in value


def _names(value: Any) -> list[str]:
    if isinstance(value, str):
        value = [value]
    return [v for v in value if _literal(v)] if isinstance(value, list) else []


def _dynamic(spec: Mapping[str, Any]) -> bool:
    """Whether a value of ``spec`` is decided at run time."""
    if "expression" in spec:
        return True
    for kind in KINDS:
        value = spec.get(kind)
        listed = value if isinstance(value, list) else [value]
        if any(isinstance(v, str) and "${" in v for v in listed):
            return True
    return False


def _own(step: Mapping[str, Any], here: str) -> Iterator[tuple[str, Mapping[str, Any]]]:
    """``(path, assignees)`` for the places of one step itself."""
    kind = str(step.get("type") or "")
    if kind.startswith("approval@") and isinstance(step.get("assignees"), Mapping):
        yield f"{here}/assignees", step["assignees"]
    review = step.get("review")
    stages = step.get("escalation")
    if kind.startswith("validate@") and isinstance(review, Mapping):
        if isinstance(review.get("assignees"), Mapping):
            yield f"{here}/review/assignees", review["assignees"]
        stages = review.get("escalation")
    for n, stage in enumerate(stages if isinstance(stages, list) else []):
        if isinstance(stage, Mapping) and isinstance(stage.get("add"), Mapping):
            yield f"{here}/escalation/{n}/add", stage["add"]


def _inner(step: Mapping[str, Any], here: str) -> Iterator[tuple[Any, str]]:
    """``(steps, path)`` for the step lists nested in one step."""
    for key, value in step.items():
        if key in {"steps", "default", "catch", "finally", "compensate"}:
            yield value, f"{here}/{key}"
        elif key in {"cases", "branches"} and isinstance(value, list):
            for n, case in enumerate(value):
                inner = case.get("steps") if isinstance(case, Mapping) else case
                yield inner, f"{here}/{key}/{n}/steps"


def places(data: Any) -> Iterator[tuple[str, str, str, Mapping[str, Any]]]:
    """``(path, step id, step name, assignees)`` for every place of a
    definition that names who decides an approval."""

    def walk(steps: Any, path: str) -> Iterator[tuple[str, str, str, Mapping[str, Any]]]:
        if not isinstance(steps, list):
            return
        for index, step in enumerate(steps):
            if not isinstance(step, Mapping):
                continue
            here = f"{path}/{index}"
            sid = str(step.get("id") or "")
            name = str(step.get("title") or sid)
            for where, spec in _own(step, here):
                yield where, sid, name, spec
            for inner, at in _inner(step, here):
                yield from walk(inner, at)

    spec = data.get("spec") if isinstance(data, Mapping) else None
    if isinstance(spec, Mapping):
        yield from walk(spec.get("steps"), "/spec/steps")


async def _known(pool: asyncpg.Pool) -> tuple[set[str], list[str], set[str], bool]:
    """Persons and groups the directory records, the roles it records for
    a person, and whether an active person's roles are not recorded."""
    persons = {
        r["person_id"] for r in await pool.fetch("SELECT person_id FROM flow_directory.persons")
    }
    groups = [
        r["name"]
        for r in await pool.fetch(
            "SELECT DISTINCT group_name AS name FROM flow_directory.memberships"
        )
    ]
    roles = {
        r["role"]
        for r in await pool.fetch(
            "SELECT DISTINCT unnest(roles) AS role FROM flow_directory.persons"
            " WHERE active AND roles IS NOT NULL"
        )
    }
    unrecorded = await pool.fetchval(
        "SELECT EXISTS (SELECT 1 FROM flow_directory.persons WHERE active AND roles IS NULL)"
    )
    # The check group is reached by the check identities of the smoke test
    # through their token, never through the directory (ADR 0176).
    return persons, [*groups, CHECK_GROUP], roles, bool(unrecorded)


def _issue(
    code: str, severity: str, path: str, step: str, title: str, *, kind: str, name: str
) -> dict[str, Any]:
    what = {
        UNKNOWN: "is not known in this installation",
        UNCHECKED: "is not known here; only the token decides",
        NOBODY: "reaches no active person",
        ROLE_UNCHECKED: "is not recorded by the directory; only the token decides",
    }[code]
    return {
        "code": code,
        "severity": severity,
        "path": path,
        "line": None,
        "column": None,
        "step": step,
        "field": "assignees",
        "values": {"step": title, "kind": kind, "name": name},
        "message": f"{kind} {name!r} {what}",
    }


async def _reaches(pool: asyncpg.Pool, spec: Mapping[str, Any]) -> bool:
    """Whether the literal assignees of ``spec`` reach an active person of
    the directory. A person whose roles are not recorded (NULL) may hold
    any role through the token, so a named role reaches them."""
    groups = _names(spec.get("groups"))
    if CHECK_GROUP in groups:
        return True
    found = await pool.fetchval(
        "SELECT EXISTS (SELECT 1 FROM flow_directory.persons p WHERE p.active AND ("
        " p.person_id = ANY($4::text[])"
        " OR EXISTS (SELECT 1 FROM flow_directory.memberships m WHERE m.person_id = p.person_id"
        "  AND (m.group_name = ANY($1::text[])"
        "   OR regexp_replace(m.group_name, '^.*/', '') = ANY($2::text[])))"
        " OR (p.roles IS NULL AND cardinality($3::text[]) > 0)"
        " OR p.roles && $3::text[]))",
        [g for g in groups if g.startswith("/")],
        [g for g in groups if not g.startswith("/")],
        _names(spec.get("roles")),
        _names(spec.get("persons")),
    )
    return bool(found)


async def issues(pool: asyncpg.Pool, data: Any) -> list[dict[str, Any]]:
    """The findings about the assignees of ``data`` (a loaded definition),
    in the order of the definition, per place persons, groups, roles."""
    directory = await directory_in_use(pool)
    persons, groups, recorded, unrecorded = await _known(pool)
    out: list[dict[str, Any]] = []
    for path, step, name, spec in places(data):
        found: list[dict[str, Any]] = []
        for index, person in enumerate(_names(spec.get("persons"))):
            if directory and person not in persons:
                found.append(_issue(UNKNOWN, "error", f"{path}/persons/{index}", step, name,
                                    kind="person", name=person))  # fmt: skip
        for index, group in enumerate(_names(spec.get("groups"))):
            if not in_group(group, groups):
                code, severity = (UNKNOWN, "error") if directory else (UNCHECKED, "warning")
                found.append(_issue(code, severity, f"{path}/groups/{index}", step, name,
                                    kind="group", name=group))  # fmt: skip
        for index, role in enumerate(_names(spec.get("roles"))):
            if role not in FLOW_ROLES:
                found.append(_issue(UNKNOWN, "error", f"{path}/roles/{index}", step, name,
                                    kind="role", name=role))  # fmt: skip
            elif directory and unrecorded and role not in recorded:
                found.append(_issue(ROLE_UNCHECKED, "warning", f"{path}/roles/{index}", step,
                                    name, kind="role", name=role))  # fmt: skip
        named = [n for kind in KINDS for n in _names(spec.get(kind))]
        checkable = directory and not errors(found) and named and not _dynamic(spec)
        if checkable and not await _reaches(pool, spec):
            first = next(k for k in KINDS if _names(spec.get(k)))
            found.append(
                _issue(NOBODY, "error", path, step, name, kind=_KIND[first], name=", ".join(named))
            )
        out += found
    return out


def without_channel(data: Any) -> list[dict[str, Any]]:
    """A warning per ``notify@1`` step of ``data``, for an installation
    without any outbound channel: the message is stored and nothing points
    the persons to it (ADR 0113). A step that names the task list as its
    channel asks for that and gets none."""
    out = []

    def walk(steps: Any, path: str) -> None:
        for index, step in enumerate(steps if isinstance(steps, list) else []):
            if not isinstance(step, Mapping):
                continue
            here = f"{path}/{index}"
            if str(step.get("type") or "").startswith("notify@") and (
                step.get("channel") != TASKLIST
            ):
                sid = str(step.get("id") or "")
                out.append(
                    {
                        "code": NO_CHANNEL,
                        "severity": "warning",
                        "path": f"{here}/to",
                        "line": None,
                        "column": None,
                        "step": sid,
                        "field": "to",
                        "values": {"step": str(step.get("title") or sid)},
                        "message": "no channel is set up; the message reaches nobody by itself",
                    }
                )
            for inner, at in _inner(step, here):
                walk(inner, at)

    spec = data.get("spec") if isinstance(data, Mapping) else None
    if isinstance(spec, Mapping):
        walk(spec.get("steps"), "/spec/steps")
    return out


def errors(found: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The findings that keep a definition from being released."""
    return [i for i in found if i["severity"] == "error"]
