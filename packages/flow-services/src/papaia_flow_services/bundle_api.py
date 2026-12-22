"""Operations of the API on bundles: export, publisher keys, import and
clone (ADR 0114). The handlers live here and are registered in
:mod:`papaia_flow_services.api`.

An import only ever creates drafts. flow-api reads the bundle strictly,
checks its digests and its signature against the trust store, checks the
caller's rights in every folder a definition belongs to, and stores the
drafts with their origin in one transaction. A bundle that does not hold
creates nothing and leaves an entry in the governance chain.
"""

from __future__ import annotations

import hashlib
import secrets
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

import asyncpg
from starlette.responses import Response

from papaia_flow_access.matrix import Action
from papaia_flow_definition.strict_yaml import load
from papaia_flow_definition.validator import validate_text
from papaia_flow_release import bundle
from papaia_flow_release.versioning import VersionError
from papaia_flow_services import assignee_check, governance, workflows
from papaia_flow_services.approvals import in_group
from papaia_flow_services.bundles import (
    OWN,
    Origin,
    Origins,
    Publishers,
    Signer,
    closure,
    export_key,
    exported_deployment,
    signer_of,
)
from papaia_flow_services.problems import ApiError
from papaia_flow_services.recertification import Recertification

if TYPE_CHECKING:
    from papaia_flow_services.api import Call, FlowApi

# Findings of the plan that say "not here yet", not "wrong definition".
_REQUIREMENT = "FLOW-REL-"
_NAMED = frozenset(
    {"FLOW-REL-UNKNOWN-CAPABILITY", "FLOW-REL-KIND-MISMATCH", "FLOW-REL-UNKNOWN-CONNECTION"}
)


def _text(body: dict[str, Any], name: str) -> str:
    value = body.get(name)
    if not isinstance(value, str) or not value:
        raise ApiError("FLOW-API-INVALID-REQUEST", f"{name} must be a text")
    return value


# -- export and keys -----------------------------------------------------------------


async def _see(api: FlowApi, call: Call, name: str) -> None:
    history = await api.deployments.history(name)
    if not history:
        raise ApiError("FLOW-API-NOT-FOUND")
    for folder in {h["folder"] for h in history}:
        call.guard.visible(Action.VIEW_WORKFLOW, api._wf(folder))


async def _see_all(api: FlowApi, call: Call, name: str, version: str | None) -> list[str]:
    """Sight of every definition a bundle of ``name`` carries: the workflow
    and the subflows it pins, which may live in other folders. The refusal
    is the access code alone; it names no workflow and no folder."""
    await _see(api, call, name)
    try:
        root = await exported_deployment(api.deployments.pool, api.deployments, name, version)
    except VersionError as exc:
        raise ApiError("FLOW-API-INVALID-REQUEST", str(exc)) from exc
    if root is None or root["workflow"] != name:
        raise ApiError("FLOW-API-NOT-FOUND")
    carried = await closure(api.deployments, root)
    for dep in carried[1:]:
        call.guard.require(Action.VIEW_WORKFLOW, api._wf(dep["folder"]))
    return [str(dep["workflow"]) for dep in carried]


async def _exported(  # noqa: PLR0913 - the facts of one export
    api: FlowApi,
    call: Call,
    name: str,
    version: str | None,
    *,
    checked: list[str] | None = None,
    persons: str | None = None,
) -> dict[str, Any]:
    args: dict[str, Any] = {
        "workflow": name,
        "version": version,
        "actor": api._actor(call),
        "persons": persons,
    }
    if checked is not None:
        # flow-control builds no bundle that carries more than was checked.
        args["checked"] = checked
    # Never stored by flow-control, so any fresh command id serves.
    out: dict[str, Any] = await api.control.send("export_bundle", args, secrets.token_hex(32))
    return out


async def export_bundle(api: FlowApi, call: Call) -> tuple[int, Any]:
    """The signed bundle of a workflow as a file: its canonical bytes. A
    definition that states person identifiers itself leaves only with
    ``include_persons=true``; the bundle is marked and the chain records it."""
    name = call.params["name"]
    version = call.query.get("version") or None
    checked = await _see_all(api, call, name, version)
    include = call.query.get("include_persons") or "false"
    if include not in {"true", "false"}:
        raise ApiError("FLOW-API-INVALID-REQUEST", "include_persons is true or false")
    out = await _exported(
        api,
        call,
        name,
        version,
        checked=checked,
        persons="acknowledged" if include == "true" else None,
    )
    return 200, Response(
        out["bundle"].encode("utf-8"),
        media_type="application/json",
        headers={"X-Flow-Bundle-Digest": out["bundle_digest"]},
    )


async def get_export_key(api: FlowApi, _call: Call) -> tuple[int, Any]:
    key = await export_key(api.deployments.pool)
    if key is None:
        raise ApiError("FLOW-API-NOT-FOUND")
    return 200, key


async def list_publishers(api: FlowApi, _call: Call) -> tuple[int, Any]:
    return 200, {"publishers": await Publishers(api.deployments.pool).listing()}


async def propose_publisher(api: FlowApi, call: Call) -> tuple[int, Any]:
    args = {
        "name": _text(call.body, "name"),
        "public_key": _text(call.body, "public_key"),
        "actor": api._actor(call),
    }
    return 201, await api.control.send("propose_publisher", args, call.command)


async def decide_publisher(api: FlowApi, call: Call) -> tuple[int, Any]:
    key_id = call.params["key_id"]
    if await Publishers(api.deployments.pool).get(key_id) is None:
        raise ApiError("FLOW-API-NOT-FOUND")
    decision = _text(call.body, "decision")
    if decision not in {"approve", "reject"}:
        raise ApiError("FLOW-API-INVALID-REQUEST", "decision must be approve or reject")
    args = {
        "key_id": key_id,
        "decision": decision,
        "reason": _text(call.body, "reason"),
        "actor": api._actor(call),
    }
    return 200, await api.control.send("decide_publisher", args, call.command)


# -- requirements --------------------------------------------------------------------


async def _missing_links(
    api: FlowApi, types: list[str], hints: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    """The links of add-ons behind the missing ``types``. A link this
    installation knows is named with its state here (proposed, suspended,
    retired); one it does not know is ``absent`` and named by the bundle
    (``hints``): that names the add-on to install, it grants nothing."""
    rows = await api.deployments.pool.fetch("SELECT provider, addon, state FROM flow_api.links")
    local = {r["provider"]: (r["addon"], r["state"]) for r in rows}
    hinted = {t: str(h["addon"]) for h in hints for t in h["types"]}
    found: dict[str, dict[str, Any]] = {}
    for type_name in types:
        addon, state = local.get(type_name.split("/", 1)[0], (hinted.get(type_name), "absent"))
        if addon is not None:
            entry = found.setdefault(addon, {"addon": addon, "state": state, "types": []})
            entry["types"].append(type_name)
    return [found[addon] for addon in sorted(found)]


async def _lacking(
    api: FlowApi, definitions: list[str], hints: list[dict[str, Any]] | None = None
) -> dict[str, list[Any]]:
    """What ``definitions`` need that this installation does not have now."""
    needs = bundle.requirements([load(text).data for text in definitions], {})
    registry = await api._registry()

    def absent(type_name: str, kind: str) -> bool:
        found = registry.get(type_name)
        return found is None or found.kind != kind

    bound = api.environment.connections
    actions = [t for t in needs["actions"] if absent(t, "action")]
    triggers = [t for t in needs["triggers"] if absent(t, "trigger")]
    return {
        "missing_actions": actions,
        "missing_triggers": triggers,
        "missing_links": await _missing_links(api, sorted({*actions, *triggers}), hints or []),
        "unbound_connections": [c["name"] for c in needs["connections"] if c["name"] not in bound],
        "roles": needs["roles"],
        "groups": needs.get("groups", []),
    }


async def refuse_unmet(api: FlowApi, text: str, planned: dict[str, Any]) -> None:
    """Called when ``text`` does not plan: a definition that came in as a
    bundle or a clone and still lacks a provider action, a trigger type or
    a connection is refused by name instead of as an invalid definition."""
    name = workflows.workflow_name(text)
    if name is None or not validate_text(text, api.checks()).ok:
        return
    if not await Origins(api.deployments.pool).known(name, planned["definition_digest"]):
        return
    lacking = await _lacking(api, [text])
    lacking.pop("roles")
    lacking.pop("groups")
    if any(lacking.values()):
        named = ("missing_actions", "missing_triggers", "unbound_connections")
        listed = [str(x) for key in named for x in lacking[key]]
        raise ApiError(
            "FLOW-IMPORT-REQUIREMENTS-UNMET",
            ", ".join(listed),
            issues=planned["issues"],
            **lacking,
        )


async def _not_here(api: FlowApi, drafts: list[_Draft]) -> dict[str, list[str]]:
    """The failure handlers and notification channels the definitions name
    that this installation does not have. Neither keeps a draft from
    planning: a failure without an active handler is recorded as such and a
    message without its channel stays on the task list."""
    needs = bundle.requirements([load(d.definition).data for d in drafts], {})
    rows = await api.deployments.pool.fetch(
        "SELECT name FROM flow_api.notification_channels WHERE enabled"
    )
    channels = {r["name"] for r in rows}
    return {
        "missing_workflows": [
            name
            for name in needs.get("workflows", [])
            if await api.deployments.active(name) is None
        ],
        "missing_channels": [c for c in needs.get("channels", []) if c not in channels],
    }


async def _unknown_persons(api: FlowApi, drafts: list[_Draft]) -> list[dict[str, Any]]:
    """Where the definitions state persons the directory of this
    installation does not know: the place and how many, never who (the
    identifiers are in the draft and are copied nowhere else)."""
    out = []
    for draft in drafts:
        places = bundle.literal_persons(load(draft.definition).data)
        named = sorted({p for persons in places.values() for p in persons})
        rows = await api.deployments.pool.fetch(
            "SELECT person_id FROM flow_directory.persons WHERE person_id = ANY($1::text[])",
            named,
        )
        known = {r["person_id"] for r in rows}
        for place in sorted(places):
            unknown = len(set(places[place]) - known)
            if unknown:
                out.append({"workflow": draft.workflow, "place": place, "unknown": unknown})
    return out


async def _unknown_groups(api: FlowApi, groups: list[str]) -> list[str]:
    """Groups of the definitions that name no group this installation knows."""
    rows = await api.deployments.pool.fetch(
        "SELECT group_name AS name FROM flow_directory.memberships UNION"
        " SELECT subject FROM flow_access.bindings WHERE kind = 'group'"
    )
    known = [r["name"] for r in rows]
    return [group for group in groups if not in_group(group, known)]


# -- drafts from a bundle ------------------------------------------------------------


@dataclass
class _Draft:
    workflow: str
    folder: str
    role: str
    definition: str
    planned: dict[str, Any]
    collision: bool


async def _draft(api: FlowApi, call: Call, text: str, role: str, *, untrusted: bool) -> _Draft:
    """Check one definition of a bundle: it must be a valid definition, and
    the caller must be allowed to write drafts where it belongs. What the
    environment lacks is a finding of the report, not a refusal."""
    report = validate_text(text, api.checks())
    if not report.ok:
        raise ApiError(
            "FLOW-API-DEFINITION-INVALID", "see issues", issues=[i.to_dict() for i in report.issues]
        )
    meta = workflows.metadata(text)
    history = await api.deployments.history(meta["name"])
    for folder in sorted({meta["folder"]} | {h["folder"] for h in history}):
        call.guard.require(Action.EDIT_DRAFT, api._wf(folder))
        if untrusted:
            # Taking in a definition of unknown origin is a decision of the
            # administrator who owns the folder.
            call.guard.require(Action.MANAGE_BINDINGS, api._wf(folder))
    if await Recertification(api.access.pool).blocked(meta["folder"]):
        raise ApiError("FLOW-ACCESS-RECERT-OVERDUE", meta["folder"])
    planned = workflows.plan(text, await api._registry(), await api._plan_env(text))
    foreign = [i for i in planned["issues"] if not str(i["code"]).startswith(_REQUIREMENT)]
    if foreign:
        raise ApiError("FLOW-API-DEFINITION-INVALID", "see issues", issues=foreign)
    return _Draft(meta["name"], meta["folder"], role, text, planned, bool(history))


async def _report(
    api: FlowApi,
    drafts: list[_Draft],
    contracts: dict[str, str],
    claimed: list[str],
    links: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """What an importer needs to know before the drafts can become active.
    ``claimed`` is the capability list the bundle states; it is shown while
    the definitions do not plan here, the list of the plan otherwise.
    ``links`` is what the bundle says about links of add-ons."""
    lacking = await _lacking(api, [d.definition for d in drafts], links)
    definitions = [load(d.definition).data for d in drafts]
    ready = all(d.planned["ok"] for d in drafts)
    planned = {str(c) for d in drafts for c in d.planned["capabilities"]}
    return {
        "missing_actions": lacking["missing_actions"],
        "missing_triggers": lacking["missing_triggers"],
        "missing_links": lacking["missing_links"],
        "unbound_connections": [
            {"name": name, "contract": contracts.get(name, "")}
            for name in lacking["unbound_connections"]
        ],
        # The values the installation may set before it activates; what is
        # shown is the default of the definition.
        # A default that names a person is counted under unknown_persons
        # and not repeated here: the report names places, never who.
        "settings": [
            s | {"default": None} if s["type"] == "person" else s
            for s in bundle.settings(definitions)
        ],
        "unknown_roles": assignee_check.unknown_roles(lacking["roles"]),
        "unknown_groups": await _unknown_groups(api, lacking["groups"]),
        "unknown_persons": await _unknown_persons(api, drafts),
        **await _not_here(api, drafts),
        "other": [i for d in drafts for i in d.planned["issues"] if i["code"] not in _NAMED],
        "capabilities": sorted(planned if ready else planned | set(claimed)),
        "name_collisions": sorted(d.workflow for d in drafts if d.collision),
        "ready": ready,
    }


async def _store(
    api: FlowApi, drafts: list[_Draft], origin: Origin, result: dict[str, Any], *, record: bool
) -> dict[str, Any] | None:
    """Drafts, their origin, the import record and the chain entry in one
    transaction. None when the bundle was imported in the meantime. A clone
    (no import record) starts a new workflow: its name is taken under a lock
    and looked up again, so of two clones to one name the second is refused."""
    try:
        async with api.deployments.pool.acquire() as con, con.transaction():
            if not record:
                name = drafts[0].workflow
                await con.execute(
                    "SELECT pg_advisory_xact_lock(hashtextextended('flow_api.clone:' || $1, 0))",
                    name,
                )
                if await con.fetchval(
                    "SELECT 1 FROM flow_api.deployments WHERE workflow = $1 LIMIT 1", name
                ):
                    raise ApiError("FLOW-CLONE-NAME-TAKEN", name)
            stored = []
            for draft in drafts:
                dep = await api.deployments.add_on(
                    con,
                    workflow=draft.workflow,
                    folder=draft.folder,
                    state="draft",
                    definition=draft.definition,
                    definition_digest=draft.planned["definition_digest"],
                    deployment_digest=draft.planned["deployment_digest"],
                    lock=draft.planned["lock"],
                    capabilities=draft.planned["capabilities"],
                    actor=origin.imported_by,
                )
                await Origins.record(con, dep, origin)
                stored.append(
                    {
                        "workflow": draft.workflow,
                        "folder": draft.folder,
                        "role": draft.role,
                        "state": "draft",
                        "deployment": dep["id"],
                        "definition_digest": dep["definition_digest"],
                        "deployment_digest": dep["deployment_digest"],
                        "name_collision": draft.collision,
                    }
                )
            result = {**result, "drafts": stored}
            if record:
                await con.execute(
                    "INSERT INTO flow_api.imports (bundle_digest, workflow, signer, untrusted,"
                    " imported_by, result) VALUES ($1, $2, $3, $4, $5, $6)",
                    origin.bundle_digest,
                    result["workflow"],
                    origin.signer.key_id,
                    origin.untrusted,
                    origin.imported_by,
                    result,
                )
            await governance.append(
                con,
                "bundle.imported" if origin.kind == "import" else "workflow.cloned",
                object_kind="workflow",
                object_id=drafts[0].workflow,
                actor=origin.imported_by,
                detail={
                    "bundle": origin.bundle_digest,
                    "signer": origin.signer.key_id,
                    "untrusted": origin.untrusted,
                    "drafts": [d.workflow for d in drafts],
                },
            )
    except asyncpg.UniqueViolationError:
        return None
    return result


async def _refused(api: FlowApi, call: Call, text: str, code: str, reason: str) -> None:
    """SE-60: a bundle that was refused is on record, with who brought it."""
    await governance.append(
        api.deployments.pool,
        "bundle.refused",
        object_kind="bundle",
        object_id="sha256:" + hashlib.sha256(text.encode("utf-8", "replace")).hexdigest(),
        actor=api._actor(call),
        detail={"code": code, "reason": reason},
    )


async def _verified(api: FlowApi, call: Call, text: str) -> tuple[dict[str, Any], Signer]:
    """The document of ``text`` with digests and signature checked."""
    try:
        document = bundle.parse(text)
        bundle.verify_digests(document)
        signer = await signer_of(api.deployments.pool, document)
    except bundle.BundleError as exc:
        code = "FLOW-BUNDLE-TAMPERED" if exc.reason == "tampered" else "FLOW-BUNDLE-INVALID"
        await _refused(api, call, text, code, exc.reason)
        raise ApiError(code, exc.detail or exc.reason) from exc
    return document, signer


async def _imported(api: FlowApi, digest: str) -> dict[str, Any] | None:
    result: dict[str, Any] | None = await api.deployments.pool.fetchval(
        "SELECT result FROM flow_api.imports WHERE bundle_digest = $1", digest
    )
    return result


async def import_bundle(api: FlowApi, call: Call) -> tuple[int, Any]:
    text = call.body.get("bundle")
    accept = call.body.get("accept_untrusted", False)
    if not isinstance(text, str) or not isinstance(accept, bool):
        raise ApiError("FLOW-API-INVALID-REQUEST", "bundle is a text, accept_untrusted a boolean")
    document, signer = await _verified(api, call, text)
    content = document["content"]
    origin = Origin("import", bundle.digest_of(document["manifest"]), signer, api._actor(call))
    drafts = [
        await _draft(
            api, call, item["definition"], item["role"], untrusted=origin.untrusted and accept
        )
        for item in content["definitions"]
    ]
    if origin.untrusted and not accept:
        await _refused(api, call, text, "FLOW-BUNDLE-UNKNOWN-SIGNER", "unknown_signer")
        raise ApiError("FLOW-BUNDLE-UNKNOWN-SIGNER", str(signer.key_id or "no signature"))
    earlier = await _imported(api, origin.bundle_digest)
    if earlier is not None:
        return 201, earlier
    contracts = {c["name"]: c["contract"] for c in content["requires"]["connections"]}
    report = await _report(
        api, drafts, contracts, content["capabilities"], content["requires"].get("links")
    )
    result = {
        "bundle_digest": origin.bundle_digest,
        "workflow": content["workflow"],
        "version": content["version"],
        "origin": {**content["origin"], "environment": content["environment"]},
        "signer": signer.to_dict(),
        "untrusted_origin": origin.untrusted,
        "ready": report["ready"],
        "report": report,
    }
    stored = await _store(api, drafts, origin, result, record=True)
    if stored is None:
        stored = await _imported(api, origin.bundle_digest)
    return 201, stored


async def clone_workflow(api: FlowApi, call: Call) -> tuple[int, Any]:
    """A workflow under a new name: its bundle, imported as one draft that
    names where it comes from. No history, no subscription."""
    name = call.params["name"]
    new_name = _text(call.body, "new_name")
    folder = call.body.get("folder")
    version = call.body.get("version")
    for value in (folder, version):
        if value is not None and not isinstance(value, str):
            raise ApiError("FLOW-API-INVALID-REQUEST", "folder and version are texts")
    # The folder as move takes it ("/sales/eu") or as metadata.folder names
    # it ("sales/eu"); the definition carries the second (ADR 0210).
    if isinstance(folder, str) and folder.startswith("/"):
        folder = folder[1:]
    await _see(api, call, name)
    # The clone stays in this installation: persons a definition names go along.
    exported = await _exported(api, call, name, version, persons="kept")
    document, signer = await _verified(api, call, exported["bundle"])
    if signer.trust != OWN:
        raise ApiError("FLOW-BUNDLE-TAMPERED", "not signed by this installation")
    root = next(d for d in document["content"]["definitions"] if d["role"] == "root")
    try:
        text = bundle.rename(root["definition"], new_name, folder)
    except bundle.BundleError as exc:
        raise ApiError("FLOW-API-INVALID-REQUEST", exc.detail) from exc
    if await api.deployments.history(new_name):
        raise ApiError("FLOW-CLONE-NAME-TAKEN", new_name)
    origin = Origin(
        "clone", exported["bundle_digest"], signer, api._actor(call), exported["source"]
    )
    draft = await _draft(api, call, text, "root", untrusted=False)
    if folder is not None:
        await api.require_folder(call, draft.folder, [])
    report = await _report(api, [draft], {}, document["content"]["capabilities"])
    result = {
        "workflow": new_name,
        "derived_from": exported["source"],
        "ready": report["ready"],
        "report": report,
    }
    stored = await _store(api, [draft], origin, result, record=False)
    assert stored is not None  # noqa: S101 - no import record, nothing to collide with
    return 201, stored
