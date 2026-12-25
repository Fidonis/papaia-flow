"""What a submission for review would be, before it is sent (FL-06,
FLO-07-A1, FLO-27-A4, FL-36; ADR 0163, addendum of FLOW-092).

:func:`preview` is the block ``submission`` of the plan answer
(``POST /workflows/plan``). It is computed by the same
:func:`papaia_flow_services.releases.prepare` and the same checks as
``POST /releases`` (no second rule set): risk level and its reasons, the
approval slots, the change class, whether a deputy is needed and the one
stored, the changes in plain words and the text compare against the active
version. ``allowed`` says whether the caller may submit it now; when not,
``reason`` is one code of :data:`REASONS`.

:func:`row_state` is ``may_submit`` of a library row: the right to store
drafts in every folder of the workflow, a draft newer than the active
version, and no release of it in review.

Both only read. They write nothing, send no command to flow-control and
write no audit row. A caller without the right to store drafts in every
folder of the workflow gets no level, no slot, no deputy and no compare; a
caller who may not see the active version gets no compare against it.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from papaia_flow_access.matrix import Action
from papaia_flow_definition.errors import DefinitionError
from papaia_flow_definition.strict_yaml import load
from papaia_flow_services import four_eyes, inventory, responsibility_api, review_view, workflows
from papaia_flow_services.problems import ApiError
from papaia_flow_services.releases import Prepared, ReleaseError
from papaia_flow_services.responsibility import Deputies

if TYPE_CHECKING:
    from papaia_flow_services.api import Call, FlowApi

NO_EDIT_RIGHT = "no_edit_right"
DEPUTY_MISSING = "deputy_missing"
CLASS_OUTSIDE_ROLE = "class_outside_role"
SERVICE_ACCOUNT_NOT_SELECTABLE = "service_account_not_selectable"
ALREADY_IN_REVIEW = "already_in_review"
DEFINITION_INVALID = "definition_invalid"
# The change is adopted or self-approved by its editor (level G or a change
# outside the behaviour digest, SE-56 a): flow-control answers a submission
# with FLOW-RELEASE-NOT-NEEDED.
REVIEW_NOT_NEEDED = "review_not_needed"
# Library rows only: no draft newer than the active version.
NO_DRAFT = "no_draft"

# The closed list of reasons; the console has a plain text for each.
REASONS = (
    NO_EDIT_RIGHT,
    DEPUTY_MISSING,
    CLASS_OUTSIDE_ROLE,
    SERVICE_ACCOUNT_NOT_SELECTABLE,
    ALREADY_IN_REVIEW,
    DEFINITION_INVALID,
    REVIEW_NOT_NEEDED,
    NO_DRAFT,
)


def _empty(four_eyes_on: bool) -> dict[str, Any]:
    return {
        "allowed": False,
        "reason": None,
        "risk_level": None,
        "risk_reasons": [],
        "slots": [],
        "deputy_required": False,
        "deputy": None,
        "four_eyes": four_eyes_on,
        "change_class": None,
        "changes": None,
        "compare": None,
        # Why the release check refused a draft that plans (``definition_invalid``):
        # its codes and the places they point to, so the console can name them.
        "refused": [],
    }


def may_edit(api: FlowApi, call: Call, folders: set[str]) -> bool:
    """The right of ``POST /releases``: ``edit_draft`` in every folder."""
    return all(call.guard.allows(Action.EDIT_DRAFT, api._wf(f)) for f in sorted(folders))  # noqa: SLF001


async def _prepared(api: FlowApi, call: Call, text: str) -> Prepared | ReleaseError:
    try:
        return await api.prepare_only(call, text)
    except ReleaseError as exc:
        return exc


def refusal_of(exc: ReleaseError) -> list[dict[str, str]]:
    """The codes and places of a refused release check, without its detail text."""
    found = [
        {"code": str(i.get("code", exc.code)), "path": str(i.get("path", ""))}
        for i in (exc.issues or [])
        if isinstance(i, dict)
    ]
    return found[:20] or [{"code": exc.code, "path": ""}]


async def _first_refusal(
    api: FlowApi, call: Call, text: str, name: str, prepared: Prepared
) -> str | None:
    """The checks of the submission in its order, as reason codes."""
    if await api.releases.pending(name, api.environment.name):
        return ALREADY_IN_REVIEW
    try:
        responsibility_api.require_class(api, call, text)
    except ApiError:
        return CLASS_OUTSIDE_ROLE
    try:
        api._account_selectable(call, text)  # noqa: SLF001
    except ApiError:
        return SERVICE_ACCOUNT_NOT_SELECTABLE
    try:
        await responsibility_api.require_deputy(api, call, name, prepared.planned["capabilities"])
    except ApiError:
        return DEPUTY_MISSING
    alone = prepared.change == "cosmetic" or prepared.assessment.level == "G"
    if alone and not prepared.second_person:
        return REVIEW_NOT_NEEDED
    return None


async def _compare(
    api: FlowApi, call: Call, name: str, text: str
) -> tuple[list[dict[str, Any]] | None, dict[str, Any] | None]:
    """Changes and text compare against the active version; none when the
    caller may not see it (SE-16)."""
    active = await api.deployments.active(name)
    if active is not None and not call.guard.allows(
        Action.VIEW_WORKFLOW,
        api._wf(active["folder"], name),  # noqa: SLF001
    ):
        return None, None
    old = None if active is None else str(active["definition"])
    try:
        before = None if old is None else load(old).data
        after = load(text).data
    except DefinitionError:
        return None, None
    return review_view.changes(before, after), review_view.compare(old, text)


async def preview(api: FlowApi, call: Call, text: str) -> dict[str, Any]:
    """The block ``submission`` of the plan answer for ``text``."""
    out = _empty(await four_eyes.in_force(api.deployments.pool))
    name = workflows.workflow_name(text)
    try:
        meta = workflows.metadata(text) if name else None
    except (DefinitionError, KeyError, TypeError, ValueError):
        meta = None
    if not name or meta is None:
        out["reason"] = DEFINITION_INVALID
        return out
    history = await api.deployments.history(name)
    if not may_edit(api, call, {meta["folder"]} | {str(h["folder"]) for h in history}):
        out["reason"] = NO_EDIT_RIGHT
        return out
    prepared = await _prepared(api, call, text)
    if isinstance(prepared, ReleaseError):
        out["reason"] = DEFINITION_INVALID
        out["refused"] = refusal_of(prepared)
        return out
    release = prepared.release
    capabilities = prepared.planned["capabilities"]
    out |= {
        "risk_level": release["risk_level"],
        "risk_reasons": list(release["risk_reasons"]),
        "slots": list(release["slots"]),
        "change_class": release["change_class"],
        "deputy_required": inventory.writes(capabilities),
        "deputy": await Deputies(api.access.pool).of(name) or None,
    }
    out["changes"], out["compare"] = await _compare(api, call, name, text)
    out["reason"] = await _first_refusal(api, call, text, name, prepared)
    out["allowed"] = out["reason"] is None
    return out


async def row_state(api: FlowApi, call: Call, workflow: str) -> dict[str, Any]:
    """``may_submit`` of one library row and, when false, its reason."""
    history = await api.deployments.history(workflow)
    if not history or not may_edit(api, call, {str(h["folder"]) for h in history}):
        return {"may_submit": False, "reason": NO_EDIT_RIGHT}
    if history[0]["state"] != "draft":
        return {"may_submit": False, "reason": NO_DRAFT}
    if await api.releases.pending(workflow, api.environment.name):
        return {"may_submit": False, "reason": ALREADY_IN_REVIEW}
    return {"may_submit": True, "reason": None}
