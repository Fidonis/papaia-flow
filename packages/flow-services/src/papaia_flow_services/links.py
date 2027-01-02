"""Links of add-ons: the registry and its decisions (ADR 0115, OP-108).

An add-on of the platform declares, in the ``flow:`` section of its manifest
``papaia-app.yaml``, events that start or signal a flow and actions a flow
can call (:mod:`papaia_flow_contract.link`). flow-control reads the add-on
directory (``FLOW_ADDON_DIR/<add-on>/papaia-app.yaml``):

* a new or changed declaration is a **proposal** (``link.proposed``); what a
  second person approved stays in force until the new digest is decided;
* an approval turns the declaration into the provider registration derived
  from it; from then on validation, plan, catalogue, subscriptions and the
  worker protocol know its types. Nothing of an unapproved link is usable;
* when the add-on or its section is gone the link is **suspended**
  (``link.suspended``, with the workflows that use it) and, after the grace
  time, **retired**; a suspended or retired link comes back only by a new
  decision.

The file never approves anything. A file that is not sound has no effect
and leaves one entry ``link.invalid``. The proposer of a link is the file
(``file:addon/<add-on>/papaia-app.yaml``, as in ADR 0068); a decision needs
a person with the right to approve providers.

In the stack the declarations come from the platform catalog instead
(:mod:`papaia_flow_services.platform_catalog`, ADR 0136): one link per
entry, proposed by ``catalog:<link>``. Both sources are handled in one pass,
and the catalog comes first where both name a link. A capability of such a
link that changed gets no call before the new declaration is approved, and
a link whose entry is gone answers that the block is no longer available.
An entry of the catalog that has no declaration (it cannot be named, shares
its name, refers outside itself, ...) keeps nothing in use either: while the
catalog declares the link so, no action approved before gets a call.

Who releases a proposal follows the rule of four eyes (E-18, ADR 0141,
ADR 0205): with the platform setting on (always under ``kritis``) the first
person asks (``link.release_requested``) and a second, other person
releases; with it off one person releases alone, whatever the data class of
a function, and the chain flags ``selbstfreigabe``. The same holds for the
resumption of a link a person suspended.

A release names the functions (actions) it covers (FLO-58-A2, ADR 0174):
what is released goes into force, every other function of the declaration
stays a proposal ("Vorschlag") with what an earlier release approved of it,
and the link stays pending until each function is decided. The request of
the first person names its functions; a second person releases exactly
those.

The signing secret of a link's receiver lives in the secret store under a
connection name of its own; it is set by an administrator and never shown.
"""

from __future__ import annotations

import asyncio
import base64
import binascii
import copy
import dataclasses
import hashlib
import json
import logging
import time
from collections import Counter
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import asyncpg
import yaml

from papaia_flow_contract import link, spec
from papaia_flow_contract.registry import Registry as ProviderRegistry
from papaia_flow_contract.roles import ROLE_NAME
from papaia_flow_contract.signing import SECRET_MIN_BYTES
from papaia_flow_definition.schema import DATA_CLASSES
from papaia_flow_release.registry import Registry
from papaia_flow_services import event_secrets, governance, link_install
from papaia_flow_services.four_eyes import person_rule
from papaia_flow_services.secret_store import BuiltinSecrets, SecretError

log = logging.getLogger("papaia.flow.links")

MANIFEST_NAME = "papaia-app.yaml"
FILE_MAX_BYTES = 1024 * 1024
SCHEMA_MAX_BYTES = 256 * 1024
# Canonical size of one resolved declaration: what the digest covers and
# what the registry keeps per add-on.
DECLARATION_MAX_BYTES = 512 * 1024
# How long one pass waits for the files; a read that takes longer goes on
# beside the tick and is picked up by a later pass.
READ_DEADLINE_S = 5.0
GRACE_S = 7 * 24 * 3600.0
QUARANTINE_KEEP_S = 30 * 24 * 3600.0
ACTOR = "flow-control"
# Proposer of a link derived from the platform catalog (ADR 0136).
CATALOG_AUTHOR = "catalog:"
REMOVED = "removed"
SECRET_CONNECTION = "flow-link-"  # noqa: S105 - prefix of a name in the secret store
SECRET_NAMES = ("signing", "signing_previous")
REFUSAL_CODES = link.REFUSAL_CODES
ERROR_CODES = {
    "unknown": "FLOW-API-NOT-FOUND",
    "not_proposed": "FLOW-LINK-NOT-PROPOSED",
    "changed": "FLOW-LINK-DECLARATION-CHANGED",
    "same_person": "FLOW-LINK-SAME-PERSON",
    "not_active": "FLOW-LINK-NOT-ACTIVE",
    "not_quarantined": "FLOW-LINK-NOT-QUARANTINED",
    "not_declared": "FLOW-API-INVALID-REQUEST",
    "invalid_secret": "FLOW-API-INVALID-REQUEST",
    "no_secret_store": "FLOW-API-CONFLICT",
}
# Commands whose effect belongs to the governance chain (SE-60).
GOVERNED: dict[str, tuple[str, str, Callable[[dict[str, Any]], object]]] = {
    "decide_link": ("link.decided", "link", lambda a: f"{a['addon']}={a['decision']}"),
    # The outcome, with digest, version and person, is chained in the
    # transaction of the approval (``link.approved_at_install``, ADR 0122).
    "approve_link_at_install": ("link.install_approval", "link", lambda a: a["addon"]),
    "suspend_link": ("link.suspended", "link", lambda a: a["addon"]),
    "set_link_secret": ("link.secret_set", "link", lambda a: a["addon"]),
    "replay_link_event": ("link.event_replay", "link", lambda a: f"{a['addon']}/{a['event']}"),
    "discard_link_event": ("link.event_discard", "link", lambda a: f"{a['addon']}/{a['event']}"),
}
_COLUMNS = (
    "addon, provider, state, pending, addon_version, declaration, declaration_digest,"
    " proposed_by, proposed_at, rejected_digest, approved_version, approved_declaration,"
    " approved_digest, approved_by, approved_at, decision_reason, suspended_by, suspended_at,"
    " suspended_reason, missing_since, retired_at, secret_set_at, source_unsound,"
    " release_requested_by, release_requested_digest, release_requested_functions"
)


# Put a declaration in force: as a whole, it is the pending one and nothing
# is left to decide; a part leaves the pending declaration to decide.
_ACTIVATE_WHOLE = (
    "UPDATE flow_api.links SET state = 'active', pending = false, declaration = $2,"
    " declaration_digest = $3, addon_version = $4,"
    " approved_declaration = $2, approved_digest = $3, approved_version = $4,"
    " approved_by = $5, approved_at = clock_timestamp(), decision_reason = $6,"
    " rejected_digest = NULL, suspended_by = NULL, suspended_at = NULL,"
    " suspended_reason = NULL, missing_since = NULL, retired_at = NULL,"
    " release_requested_by = NULL, release_requested_digest = NULL,"
    " release_requested_at = NULL, release_requested_functions = NULL WHERE addon = $1"
)
_ACTIVATE_PART = (
    "UPDATE flow_api.links SET state = 'active',"
    " approved_declaration = $2, approved_digest = $3, approved_version = $4,"
    " approved_by = $5, approved_at = clock_timestamp(), decision_reason = $6,"
    " rejected_digest = NULL, suspended_by = NULL, suspended_at = NULL,"
    " suspended_reason = NULL, missing_since = NULL, retired_at = NULL,"
    " release_requested_by = NULL, release_requested_digest = NULL,"
    " release_requested_at = NULL, release_requested_functions = NULL WHERE addon = $1"
)


class LinkError(Exception):
    """A change of a link that is not possible; ``reason`` is a key of
    :data:`ERROR_CODES`."""

    def __init__(self, reason: str, detail: str = "") -> None:
        super().__init__(f"{reason}: {detail}" if detail else reason)
        self.reason = reason
        self.detail = detail


def _iso(value: Any) -> str | None:
    return None if value is None else value.isoformat()


def _resumable(row: asyncpg.Record) -> bool:
    """A link a person suspended, with nothing proposed: an approval puts
    the approved declaration back into force."""
    return not row["pending"] and row["state"] == "suspended" and row["missing_since"] is None


def _decision_digest(row: asyncpg.Record) -> str | None:
    """The digest a decision is about now (None: nothing to decide). A
    decision names it, so what was not read is never decided."""
    if row["pending"]:
        return str(row["declaration_digest"])
    return str(row["approved_digest"]) if _resumable(row) else None


def requested_by(row: asyncpg.Record | Mapping[str, Any]) -> str | None:
    """The person who asked to release the pending declaration (None:
    nobody did). A request for another digest counts for nothing."""
    digest = row["release_requested_digest"]
    if not row["pending"] or digest is None or digest != row["declaration_digest"]:
        return None
    return str(row["release_requested_by"])


def _entries(declaration: Mapping[str, Any] | None, name: str) -> list[dict[str, Any]]:
    """Every entry of the action ``name`` (all its versions) in ``declaration``."""
    return [a for a in (declaration or {}).get("actions", []) if a["name"] == name]


def function_names(declaration: Mapping[str, Any] | None) -> list[str]:
    """The functions of ``declaration``: the names of its actions, in order."""
    return list(dict.fromkeys(a["name"] for a in (declaration or {}).get("actions", [])))


def released(row: asyncpg.Record | Mapping[str, Any]) -> frozenset[str]:
    """Functions of the pending declaration that are in force as declared:
    an active link whose approved declaration has the same entries."""
    if row["state"] != "active":
        return frozenset()
    approved = row["approved_declaration"]
    return frozenset(
        name
        for name in function_names(row["declaration"])
        if _entries(approved, name) == _entries(row["declaration"], name)
    )


def proposed(row: asyncpg.Record | Mapping[str, Any]) -> list[str]:
    """Functions of the pending declaration that wait for a release."""
    if not row["pending"]:
        return []
    done = released(row)
    return [n for n in function_names(row["declaration"]) if n not in done]


def requested_functions(row: asyncpg.Record | Mapping[str, Any]) -> list[str] | None:
    """The functions the request of the first person covers, sorted (None:
    nobody asked). A request without names covers every function."""
    if requested_by(row) is None:
        return None
    named = row["release_requested_functions"]
    return sorted(named if named is not None else function_names(row["declaration"]))


def functions(row: asyncpg.Record | Mapping[str, Any]) -> list[dict[str, Any]]:
    """Each function of the pending declaration with its state:
    ``released`` (in force as declared), ``requested`` (a first person asked
    to release it) or ``proposed``."""
    done = released(row)
    asked = set(requested_functions(row) or ())
    out = []
    for name in function_names(row["declaration"]):
        latest = _entries(row["declaration"], name)[-1]
        state = "released" if name in done else "requested" if name in asked else "proposed"
        out.append(
            {
                "name": name,
                "title": latest.get("title"),
                "effect": latest.get("effect"),
                "data_class_max": latest.get("data_class_max"),
                "state": state,
            }
        )
    return out


def _part(row: asyncpg.Record | Mapping[str, Any], names: Iterable[str]) -> dict[str, Any]:
    """The declaration in force once ``names`` are released: the pending
    entries of what is released, before or now; the approved entries of
    every other function an earlier release put in force (ADR 0115)."""
    pending = row["declaration"]
    approved = row["approved_declaration"] if row["state"] == "active" else None
    keep = released(row) | set(names)
    actions: list[dict[str, Any]] = []
    order = function_names(pending)
    for name in order:
        actions += _entries(pending if name in keep else approved, name)
    for name in function_names(approved):
        if name not in order:
            actions += _entries(approved, name)
    part = {**copy.deepcopy(pending), "actions": copy.deepcopy(actions)}
    if not actions:
        part.pop("actions")
    return part


def held(row: asyncpg.Record | Mapping[str, Any]) -> frozenset[str]:
    """Actions of the approved declaration of a link that get no call and
    are not offered, because the catalog declares them differently now, or
    no longer (ADR 0136). It follows what the source declares, not whether a
    decision is still open: a person rejecting the new declaration approves
    nothing, so the earlier description stays out of use until the catalog
    declares it again or a new declaration is approved. An approved action
    without ``described`` (a link of a copied manifest the catalog took
    over) is held as a whole. While the catalog entry of the link has no
    declaration at all (``source_unsound``) nothing says what the approved
    actions are now, so every one of them is held. Links of sections keep
    the rule of ADR 0115."""
    if row["source_unsound"] is not None:
        return frozenset(link.actions(row["approved_declaration"]))
    if row["declaration_digest"] == row["approved_digest"]:
        return frozenset()
    from_catalog = str(row["proposed_by"]).startswith(CATALOG_AUTHOR)
    declared = link.actions(row["declaration"])
    out = set()
    for name, action in link.actions(row["approved_declaration"]).items():
        if "described" not in action:
            if from_catalog:
                out.add(name)
        elif declared.get(name, {}).get("described") != action["described"]:
            out.add(name)
    return frozenset(out)


def _types(row: asyncpg.Record) -> list[str]:
    """The types a definition may use at present."""
    declaration = row["approved_declaration"] or {}
    stopped = held(row)
    actions = declaration.get("actions", [])
    entries = [
        *declaration.get("events", []),
        *(a for a in actions if link.capability_id(a["name"]) not in stopped),
    ]
    return sorted(link.type_name(row["addon"], e) for e in entries)


def _view(row: asyncpg.Record) -> dict[str, Any]:
    usable = row["state"] == "active"
    return {
        "decision_digest": _decision_digest(row),
        "addon": row["addon"],
        "provider": row["provider"],
        "state": row["state"],
        "pending": row["pending"],
        "addon_version": row["addon_version"],
        "declaration_digest": row["declaration_digest"],
        "proposed_by": row["proposed_by"],
        "proposed_at": _iso(row["proposed_at"]),
        "rejected_digest": row["rejected_digest"],
        "approved_version": row["approved_version"],
        "approved_digest": row["approved_digest"],
        "approved_by": row["approved_by"],
        "approved_at": _iso(row["approved_at"]),
        "decision_reason": row["decision_reason"],
        "suspended_by": row["suspended_by"],
        "suspended_at": _iso(row["suspended_at"]),
        "suspended_reason": row["suspended_reason"],
        "missing_since": _iso(row["missing_since"]),
        "retired_at": _iso(row["retired_at"]),
        "secret_set": row["secret_set_at"] is not None,
        # Why the catalog entry of the link has no declaration at present
        # (None: it has one, or no catalog names the link).
        "source_unsound": row["source_unsound"],
        # The first person of a release with four eyes (ADR 0141) and the
        # functions they asked to release (ADR 0174).
        "release_requested_by": requested_by(row),
        "release_requested_functions": requested_functions(row),
        # Each function of the declaration: released, requested or proposed.
        "functions": functions(row),
        # The types a definition may use: those of the approved declaration.
        # Not those the catalog declares differently now (:func:`held`).
        "types": _types(row) if usable else [],
    }


async def listing(pool: asyncpg.Pool) -> list[dict[str, Any]]:
    rows = await pool.fetch(f"SELECT {_COLUMNS} FROM flow_api.links ORDER BY addon")  # noqa: S608
    return [_view(r) for r in rows]


async def affected(pool: asyncpg.Pool | asyncpg.Connection, provider: str) -> list[str]:
    """Workflows that use the link: an active subscription to one of its
    events, or an active deployment with one of its capabilities."""
    rows = await pool.fetch(
        "SELECT workflow FROM flow_providers.subscriptions WHERE provider = $1 AND active"
        " UNION SELECT d.workflow FROM flow_api.deployments d WHERE d.state = 'active'"
        " AND EXISTS (SELECT 1 FROM jsonb_array_elements_text(d.capabilities) c"
        "  WHERE starts_with(c, $2)) ORDER BY 1",
        provider,
        f"tool:{provider}/",
    )
    return [r["workflow"] for r in rows]


async def show(pool: asyncpg.Pool, addon: str) -> dict[str, Any] | None:
    """One link with its proposal, what is in force, where its events are
    received and the workflows that use it."""
    row = await pool.fetchrow(
        f"SELECT {_COLUMNS} FROM flow_api.links WHERE addon = $1",  # noqa: S608
        addon,
    )
    if row is None:
        return None
    out = _view(row)
    out["declaration"] = row["declaration"]
    out["approved_declaration"] = row["approved_declaration"]
    out["receiver"] = [
        {"event": e["name"], "path": f"/links/{addon}/events/{e['name']}"}
        for e in (row["approved_declaration"] or {}).get("events", [])
    ]
    out["affected_workflows"] = await affected(pool, row["provider"])
    return out


async def enrich(pool: asyncpg.Pool, registry: Registry) -> Registry:
    """``registry`` as validation, plan and catalogue use it: the types of a
    link that is not active are left out, and so are the actions the catalog
    declares differently than approved (:func:`held`); the actions of an
    active one carry identity and data class limit of the approved
    declaration."""
    rows = await pool.fetch(
        "SELECT provider, state, declaration, declaration_digest, approved_declaration,"
        " approved_digest, proposed_by, source_unsound FROM flow_api.links"
    )
    if not rows:
        return registry
    by_provider = {r["provider"]: r for r in rows}
    kept = []
    for descriptor in registry.descriptors:
        row = by_provider.get(descriptor.provider)
        if row is None:
            kept.append(descriptor)
            continue
        if row["state"] != "active":
            continue
        if descriptor.kind == "action" and descriptor.name in held(row):
            continue
        action = link.actions(row["approved_declaration"]).get(descriptor.name)
        if descriptor.kind == "action" and action is not None:
            descriptor = dataclasses.replace(  # noqa: PLW2901 - the enriched descriptor
                descriptor,
                identity=str(action["identity"]),
                data_class_max=str(action.get("data_class_max", "")),
            )
        kept.append(descriptor)
    return Registry.from_iterable(kept)


async def quarantine(pool: asyncpg.Pool, addon: str, limit: int = 100) -> list[dict[str, Any]]:
    """Events of ``addon`` that reached no subscription, newest first. The
    body of a quarantined event is foreign data and stays untrusted."""
    rows = await pool.fetch(
        "SELECT id, event, state, reason, detail, message_id, body, received_at, decided_by,"
        " decided_at FROM flow_api.link_events WHERE addon = $1 ORDER BY id DESC LIMIT $2",
        addon,
        limit,
    )
    return [
        {
            "id": r["id"],
            "event": r["event"],
            "state": r["state"],
            "reason": r["reason"],
            "detail": r["detail"],
            "message_id": r["message_id"],
            "body": r["body"],
            "trust": "untrusted",
            "received_at": _iso(r["received_at"]),
            "decided_by": r["decided_by"],
            "decided_at": _iso(r["decided_at"]),
        }
        for r in rows
    ]


def ingress_grants(role: str) -> list[str]:
    """The receiver in flow-ingress reads the approved declarations and keeps
    what it could not hand over; it changes no link."""
    if not ROLE_NAME.match(role):
        raise ValueError(f"invalid role name {role!r}")
    return [
        f"GRANT USAGE ON SCHEMA flow_api TO {role}",
        f"GRANT SELECT ON flow_api.links TO {role}",
        f"GRANT SELECT, INSERT ON flow_api.link_events TO {role}",
        f"GRANT UPDATE (state, reason, detail, body) ON flow_api.link_events TO {role}",
        f"GRANT USAGE ON ALL SEQUENCES IN SCHEMA flow_api TO {role}",
    ]


def _resolve(directory: Path, declaration: dict[str, Any]) -> dict[str, Any] | None:
    """``declaration`` with every schema file of the add-on inlined; None
    when a file is outside the add-on, linked, too large or no JSON object."""
    out = copy.deepcopy(declaration)
    root = directory.resolve()
    for event in out.get("events", []):
        name = event.get("data_schema")
        if not isinstance(name, str):
            continue
        path = directory / name
        try:
            inside = path.resolve().is_relative_to(root)
            if not inside or path.is_symlink() or not path.is_file():
                return None
            raw = _head(path, SCHEMA_MAX_BYTES)
            schema = json.loads(raw) if len(raw) <= SCHEMA_MAX_BYTES else None
        except (OSError, ValueError):
            return None
        if not isinstance(schema, dict):
            return None
        event["data_schema"] = schema
    return out


def _head(path: Path, limit: int) -> bytes:
    """At most ``limit + 1`` bytes of ``path``: enough to see that a file is
    too large without reading it."""
    with path.open("rb") as handle:
        return handle.read(limit + 1)


def _aliased(text: str) -> bool | None:
    """Whether a manifest that uses aliases has the section (None: it uses
    none). An alias costs nothing to write and doubles what every later
    walk of the data visits, so such a manifest is never built into data;
    only its top-level keys are looked at."""
    if not any(isinstance(e, yaml.AliasEvent) for e in yaml.parse(text, Loader=yaml.SafeLoader)):
        return None
    root = yaml.compose(text, Loader=yaml.SafeLoader)
    return isinstance(root, yaml.MappingNode) and any(
        isinstance(key, yaml.ScalarNode) and key.value == link.SECTION for key, _ in root.value
    )


def read_addon(directory: Path) -> tuple[str, dict[str, Any] | None, str, bytes] | None:  # noqa: PLR0911, PLR0912, C901 - one return per finding
    """The ``flow:`` section of the add-on in ``directory``: (version,
    resolved declaration or None when it is not sound, reason, raw file).
    None when the add-on has no manifest or no section."""
    manifest = directory / MANIFEST_NAME
    if manifest.is_symlink() or not manifest.is_file():
        return None
    try:
        raw = _head(manifest, FILE_MAX_BYTES)
    except OSError:
        return "", None, "unreadable", b""
    if len(raw) > FILE_MAX_BYTES:
        return "", None, "too_large", raw[:0]
    try:
        text = raw.decode()
        aliased = _aliased(text)
        if aliased is not None:
            return ("", None, "alias", raw) if aliased else None
        data = yaml.safe_load(text)
    except (UnicodeDecodeError, yaml.YAMLError, RecursionError):
        return "", None, "unreadable", raw
    if not isinstance(data, dict) or link.SECTION not in data:
        return None
    version = str(data.get("version", ""))[:64]
    declaration = data[link.SECTION]
    if str(data.get("name", directory.name)) != directory.name:
        return version, None, "name", raw
    if link.declaration_errors(declaration):
        return version, None, "schema", raw
    if link.service_run_token_actions(declaration):
        # The run token of a service account is for actions derived from the
        # platform catalog, which the callers of the entry decide (ADR 0239).
        return version, None, "run_token", raw
    resolved = _resolve(directory, declaration)
    if resolved is None:
        return version, None, "schema_file", raw
    if link.problems(directory.name, resolved):
        return version, None, "clear_text" if link.clear_text(resolved) else "source", raw
    try:
        size = len(spec.canonical(resolved))
    except (TypeError, ValueError, RecursionError):
        return version, None, "schema", raw
    if size > DECLARATION_MAX_BYTES:
        return version, None, "too_large", raw
    return version, resolved, "", raw


def endpoints_from(spec: str) -> Callable[[str], str | None]:
    """``<provider>=https://host:port,...`` (``FLOW_LINK_BRIDGES``): where the
    link bridge of each add-on listens. An add-on without one has events only."""
    known = {}
    for item in spec.split(","):
        name, _, url = item.strip().partition("=")
        if name and url:
            known[name.strip()] = url.strip()
    return known.get


Found = tuple[str, dict[str, Any] | None, str, bytes]


def read_directory(directory: Path) -> list[tuple[str, Found]]:
    """Every add-on below ``directory`` that has a ``flow:`` section, by
    name. Linked directories are skipped."""
    out: list[tuple[str, Found]] = []
    if not directory.is_dir():
        return out
    for sub in sorted(directory.iterdir()):
        if sub.is_symlink() or not sub.is_dir():
            continue
        found = read_addon(sub)
        if found is not None:
            out.append((sub.name, found))
    return out


@dataclass
class Links:
    """The link registry of flow-control."""

    pool: asyncpg.Pool
    providers: ProviderRegistry
    # Built-in secret store (ADR 0051); None: no signing secret can be set.
    secrets: BuiltinSecrets | None = None
    # Address of the link bridge of a provider name; None: not deployed.
    endpoint: Callable[[str], str | None] = lambda _provider: None
    grace_s: float = GRACE_S
    read_deadline_s: float = READ_DEADLINE_S
    # Profile kritis: no declared action calls an address in clear text.
    strict: bool = False
    # Who approves at the installation of an add-on (ADR 0122).
    install: link_install.InstallPolicy = field(default_factory=link_install.InstallPolicy)
    # The four-eyes setting of the platform (ADR 0141); None: no platform
    # catalog, the default off. Always on under kritis.
    four_eyes: Callable[[], bool] | None = None
    # Signing secrets the platform core provisions, by link (ADR 0204); they
    # replace the stored ones of those links.
    provisioned: Callable[[], Mapping[str, event_secrets.Provisioned]] = dict
    # Whether the platform catalog lets the service account (second argument)
    # call the REST operations of the entry behind a provider (first) with its
    # own token (ADR 0239); nothing is admitted without it.
    admits: Callable[[str, str], bool] = lambda _provider, _account: False
    clock: Callable[[], float] = time.time
    _invalid: dict[str, str] = field(default_factory=dict)
    _shadowed: set[str] = field(default_factory=set)
    _reading: tuple[Path, asyncio.Future[list[tuple[str, Found]]]] | None = None

    async def adopt_endpoints(self) -> None:
        """Take the addresses of the bridges as set now. The approval stored
        the one of its moment, and a bridge starts only with the approved
        declaration: without this its address stays empty for good. It is the
        setting of the operator, as at the approval, so nothing is decided."""
        rows = await self.pool.fetch(
            "SELECT p.name, p.endpoint FROM flow_providers.providers p"
            " JOIN flow_api.links l ON l.provider = p.name AND p.registered_by = 'link:' || l.addon"
        )
        for row in rows:
            address = self.endpoint(row["name"])
            if address != row["endpoint"]:
                await self.pool.execute(
                    "UPDATE flow_providers.providers SET endpoint = $2 WHERE name = $1",
                    row["name"],
                    address,
                )
                log.info("link %s: the address of its bridge follows the setting", row["name"])

    # -- reading the add-on directory -------------------------------------------------

    async def scan(
        self, directory: Path | None, catalog: Iterable[tuple[str, Found]] = ()
    ) -> dict[str, int]:
        """One pass over the add-on directory and over what the platform
        catalog offers (``catalog``, by link name); the count per outcome.
        A name both sources declare is the link of the catalog."""
        counts: Counter[str] = Counter()
        found = [] if directory is None else await self._read(directory)
        if found is None:
            # Nothing is known about what is there: nothing is suspended.
            return {"busy": 1}
        declared = {name: (item, CATALOG_AUTHOR + name) for name, item in catalog}
        for name, item in found:
            if name not in declared:
                declared[name] = (item, f"file:addon/{name}/{MANIFEST_NAME}")
                continue
            counts["shadowed"] += 1
            if name not in self._shadowed:
                self._shadowed.add(name)
                log.warning("section of add-on %s not read: the catalog declares it", name[:128])
        for name, (item, author) in sorted(declared.items()):
            counts[await self._one(name, item, author)] += 1
        rows = await self.pool.fetch("SELECT addon FROM flow_api.links ORDER BY addon")
        for row in rows:
            if row["addon"] not in declared:
                try:
                    outcome = await self._missing(row["addon"])
                except Exception:  # noqa: BLE001 - one add-on never stops the others
                    outcome = await self._failed(row["addon"], b"missing")
                counts[outcome] += 1
        return {outcome: n for outcome, n in counts.items() if outcome}

    async def _one(self, name: str, found: Found, author: str) -> str:
        """Handle what one source declares for the link ``name``."""
        version, declaration, reason, raw = found
        try:
            if not link.ADDON_NAME.match(name):
                return await self._unsound(name, "name", raw, author)
            if declaration is None:
                return await self._unsound(name, reason, raw, author)
            if self.strict and link.clear_text(declaration, every=True):
                return await self._unsound(name, "clear_text", raw, author)
            return await self._declared(name, version, declaration, raw, author)
        except Exception:  # noqa: BLE001 - one add-on never stops the others
            return await self._failed(name, raw, author)

    async def _read(self, directory: Path) -> list[tuple[str, Found]] | None:
        """The add-ons below ``directory``, read off the event loop; None
        when the read is not done within the deadline. A read that is still
        going is waited for again, never started a second time."""
        if self._reading is None or self._reading[0] != directory:
            self._reading = (
                directory,
                asyncio.ensure_future(asyncio.to_thread(read_directory, directory)),
            )
        task = self._reading[1]
        done, _ = await asyncio.wait({task}, timeout=self.read_deadline_s)
        if not done:
            return None
        self._reading = None
        return task.result()

    async def _failed(self, addon: str, raw: bytes, author: str = "") -> str:
        """An error nobody foresaw while handling one add-on: logged with
        its type only (the message may carry file content), one entry."""
        log.warning("add-on %s could not be handled", addon[:128], exc_info=True)
        try:
            await self._unsound(addon, "error", raw, author)
        except Exception:  # noqa: BLE001 - the chain may be the part that failed
            log.warning("no chain entry for add-on %s", addon[:128])
        return "error"

    async def _unsound(self, addon: str, reason: str, raw: bytes, author: str = "") -> str:
        """One entry per unsound content. What a section declared and a
        person approved stays in force (ADR 0115). The catalog is different
        (``author`` is ``catalog:<link>``, ADR 0136): its entry is what the
        add-on offers now, so the link is marked and no action approved
        before gets a call until the catalog declares the link again."""
        mark = hashlib.sha256(raw + reason.encode()).hexdigest()
        known = self._invalid.get(addon) == mark
        if not author.startswith(CATALOG_AUTHOR):
            if known:
                return ""
            await self._invalid_entry(self.pool, addon, reason, held=False)
        else:
            async with self.pool.acquire() as con, con.transaction():
                # None: no such link, or it carries this mark already.
                approved = await con.fetchval(
                    "UPDATE flow_api.links SET source_unsound = $2 WHERE addon = $1"
                    " AND source_unsound IS DISTINCT FROM $2"
                    " RETURNING approved_declaration IS NOT NULL",
                    addon,
                    reason[:64],
                )
                if approved is None and known:
                    return ""
                await self._invalid_entry(con, addon, reason, held=bool(approved))
        self._invalid[addon] = mark
        return "invalid"

    @staticmethod
    async def _invalid_entry(
        con: asyncpg.Connection | asyncpg.Pool, addon: str, reason: str, *, held: bool
    ) -> None:
        detail: dict[str, Any] = {"reason": reason}
        if held:
            # The approved actions of the link are out of use from here on.
            detail["held"] = True
        await governance.append(
            con,
            "link.invalid",
            object_kind="link",
            object_id=addon[:128],
            actor=ACTOR,
            detail=detail,
        )

    async def _declared(
        self, addon: str, version: str, declaration: dict[str, Any], raw: bytes, author: str
    ) -> str:
        provider = link.provider_id(addon)
        digest = link.digest(declaration)
        async with self.pool.acquire() as con, con.transaction():
            row = await con.fetchrow(
                "SELECT state, pending, declaration_digest, approved_digest, missing_since,"
                " addon_version, source_unsound FROM flow_api.links WHERE addon = $1 FOR UPDATE",
                addon,
            )
            if row is None:
                taken = await con.fetchval(
                    "SELECT true FROM flow_providers.providers WHERE name = $1"
                    " UNION ALL SELECT true FROM flow_api.links WHERE provider = $1 LIMIT 1",
                    provider,
                )
                if taken:
                    # The name of a registered provider is never taken over.
                    return await self._unsound(addon, "name_taken", raw)
                await con.execute(
                    "INSERT INTO flow_api.links (addon, provider, addon_version, declaration,"
                    " declaration_digest, proposed_by) VALUES ($1, $2, $3, $4, $5, $6)",
                    addon,
                    provider,
                    version,
                    declaration,
                    digest,
                    author,
                )
            else:
                back = row["missing_since"] is not None
                if digest == row["declaration_digest"] and not back:
                    if version != row["addon_version"] or row["source_unsound"] is not None:
                        # A new version with the same section: nothing to
                        # decide, but the installer sees which version was
                        # read. The source declares the link again.
                        await con.execute(
                            "UPDATE flow_api.links SET addon_version = $2,"
                            " source_unsound = NULL WHERE addon = $1",
                            addon,
                            version,
                        )
                        self._invalid.pop(addon, None)
                    return "unchanged"
                in_force = row["state"] in ("active", "suspended") and not back
                if digest == row["approved_digest"] and in_force:
                    # The file is the approved declaration again: nothing to decide.
                    await con.execute(
                        "UPDATE flow_api.links SET declaration = approved_declaration,"
                        " declaration_digest = approved_digest, addon_version = $2,"
                        " pending = false, rejected_digest = NULL, source_unsound = NULL,"
                        " release_requested_by = NULL, release_requested_digest = NULL,"
                        " release_requested_at = NULL, release_requested_functions = NULL"
                        " WHERE addon = $1",
                        addon,
                        version,
                    )
                    self._invalid.pop(addon, None)
                    return "unchanged"
                await con.execute(
                    "UPDATE flow_api.links SET declaration = $2, declaration_digest = $3,"
                    " addon_version = $4, proposed_by = $5, proposed_at = clock_timestamp(),"
                    " pending = true, rejected_digest = NULL, missing_since = NULL,"
                    " source_unsound = NULL, release_requested_by = NULL,"
                    " release_requested_digest = NULL, release_requested_at = NULL,"
                    " release_requested_functions = NULL"
                    " WHERE addon = $1",
                    addon,
                    declaration,
                    digest,
                    version,
                    author,
                )
            await governance.append(
                con,
                "link.proposed",
                object_kind="link",
                object_id=addon,
                actor=ACTOR,
                detail={"digest": digest, "version": version, "by": author},
            )
        self._invalid.pop(addon, None)
        return "proposed"

    async def _missing(self, addon: str) -> str:
        """The add-on or its section is gone (OP-108)."""
        async with self.pool.acquire() as con, con.transaction():
            row = await con.fetchrow(
                "SELECT provider, state, pending, missing_since,"
                " missing_since <= clock_timestamp() - make_interval(secs => $2) AS due"
                " FROM flow_api.links WHERE addon = $1 FOR UPDATE",
                addon,
                float(self.grace_s),
            )
            if row is None:
                return ""
            if row["state"] == "proposed":
                # Never approved and gone: nothing stays behind.
                await con.execute("DELETE FROM flow_api.links WHERE addon = $1", addon)
                return await self._chain(con, "link.withdrawn", addon, "withdrawn")
            if row["state"] == "active":
                workflows = await affected(con, row["provider"])
                await con.execute(
                    "UPDATE flow_api.links SET state = 'suspended', pending = false,"
                    " suspended_by = $2, suspended_at = clock_timestamp(),"
                    " suspended_reason = $3, missing_since = clock_timestamp() WHERE addon = $1",
                    addon,
                    ACTOR,
                    REMOVED,
                )
                await self._provider_state(con, row["provider"], "suspended")
                return await self._chain(
                    con, "link.suspended", addon, "suspended", reason=REMOVED, workflows=workflows
                )
            if row["state"] == "suspended" and row["missing_since"] is None:
                await con.execute(
                    "UPDATE flow_api.links SET missing_since = clock_timestamp(),"
                    " pending = false WHERE addon = $1",
                    addon,
                )
                return ""
            if row["state"] == "suspended" and row["due"]:
                await con.execute(
                    "UPDATE flow_api.links SET state = 'retired', pending = false,"
                    " retired_at = clock_timestamp() WHERE addon = $1",
                    addon,
                )
                # Its subscriptions end; their events stay readable.
                await con.execute(
                    "UPDATE flow_providers.subscriptions SET active = false,"
                    " lease_instance = NULL, lease_until = NULL WHERE provider = $1 AND active",
                    row["provider"],
                )
                return await self._chain(con, "link.retired", addon, "retired")
            if row["state"] == "retired" and row["pending"]:
                await con.execute(
                    "UPDATE flow_api.links SET pending = false WHERE addon = $1", addon
                )
        return ""

    @staticmethod
    async def _chain(
        con: asyncpg.Connection, action: str, addon: str, outcome: str, **detail: Any
    ) -> str:
        await governance.append(
            con, action, object_kind="link", object_id=addon, actor=ACTOR, detail=detail
        )
        return outcome

    @staticmethod
    async def _provider_state(con: asyncpg.Connection, provider: str, state: str) -> None:
        await con.execute(
            "UPDATE flow_providers.providers SET state = $2 WHERE name = $1", provider, state
        )

    # -- decisions --------------------------------------------------------------------

    async def decide(  # noqa: PLR0913 - the parts of one decision
        self,
        addon: str,
        *,
        approve: bool,
        actor: str,
        reason: str,
        digest: str,
        functions: list[str] | None = None,
    ) -> dict[str, Any]:
        """Approve or reject the proposal of ``addon``, or resume a link a
        person suspended. The proposer and the suspending person decide only
        while four eyes are off (ADR 0205).
        ``digest`` is the digest of the declaration the person read
        (``decision_digest`` of the link); it is compared under the row
        lock, so a file that changed in between is not decided unread.
        ``functions`` names the functions an approval releases (None: every
        one still proposed); the others stay proposals (ADR 0174)."""
        async with self.pool.acquire() as con, con.transaction():
            row = await con.fetchrow(
                f"SELECT {_COLUMNS} FROM flow_api.links WHERE addon = $1 FOR UPDATE",  # noqa: S608
                addon,
            )
            if row is None:
                raise LinkError("unknown", addon)
            resume = approve and _resumable(row) and functions is None
            if not row["pending"] and not resume:
                raise LinkError("not_proposed", addon)
            if not digest or digest != _decision_digest(row):
                raise LinkError("changed", addon)
            rule = person_rule(
                self.four_eyes_on(),
                earlier=[row["proposed_by"], row["suspended_by"]],
                approver=actor,
            )
            if not rule.allowed:
                raise LinkError("same_person", addon)
            if not approve:
                if functions is not None:
                    raise LinkError("not_declared", "a rejection names no function")
                await con.execute(
                    "UPDATE flow_api.links SET pending = false,"
                    " rejected_digest = declaration_digest, decision_reason = $2,"
                    " release_requested_by = NULL, release_requested_digest = NULL,"
                    " release_requested_at = NULL, release_requested_functions = NULL"
                    " WHERE addon = $1",
                    addon,
                    reason,
                )
                return {"addon": addon, "state": row["state"], "pending": False}
            if resume:
                # Back into force as approved; with four eyes on the suspending
                # person is the other one.
                declaration, version = row["approved_declaration"], row["approved_version"]
                await self._activate(con, row, declaration, str(version), actor, reason)
                return {"addon": addon, "state": "active", "pending": False, **rule.detail()}
            names = self._named(row, functions)
            persons, needs = self._persons(row, actor, names)
            if needs:
                return await self._ask(con, row, actor, needs, names, at_install=False)
            kept = await self._release(con, row, names, row["addon_version"], actor, reason)
            await governance.append(
                con,
                "link.released",
                object_kind="link",
                object_id=addon,
                actor=actor,
                detail={
                    "digest": row["declaration_digest"],
                    "version": row["addon_version"],
                    "persons": persons,
                    "four_eyes": self.four_eyes_on(),
                    "selbstfreigabe": len(persons) == 1 or rule.self_approval,
                    "at_install": False,
                    "functions": names,
                    "kept": kept,
                },
            )
        return {
            "addon": addon,
            "state": "active",
            "pending": bool(kept),
            "released_by": persons,
            "selbstfreigabe": len(persons) == 1 or rule.self_approval,
            "functions": names,
            "kept": kept,
        }

    def four_eyes_on(self) -> bool:
        """The four-eyes setting in force: always on under kritis, else that
        of the platform catalog; off without a platform."""
        return self.install.kritis or (self.four_eyes is not None and self.four_eyes())

    @staticmethod
    def _named(row: asyncpg.Record, functions: list[str] | None) -> list[str]:
        """The functions a release of ``row`` covers, sorted: those named,
        each declared and still a proposal, or every proposal."""
        waiting = proposed(row)
        if functions is None:
            return sorted(waiting)
        declared = function_names(row["declaration"])
        for name in functions:
            if name not in declared:
                raise LinkError("not_declared", name[:64])
            if name not in waiting:
                raise LinkError("not_proposed", f"{row['addon']}/{name}")
        return sorted(set(functions))

    def _persons(
        self, row: asyncpg.Record, actor: str, names: list[str], *, again: bool = False
    ) -> tuple[list[str], list[str]]:
        """Who releases the functions ``names`` of the pending declaration of
        ``row`` when ``actor`` does: the persons, and why a second one is
        still missing (empty: ``actor`` may release). A first person counts
        for the functions they asked for only; while four eyes are on the
        person who asked never releases them; asking ``again`` keeps them the
        first person."""
        first = requested_by(row)
        part = {"actions": [a for n in names for a in _entries(row["declaration"], n)]}
        needs = link_install.second_person(part, four_eyes=self.four_eyes_on())
        if first is not None and requested_functions(row) == names:
            if first != actor:
                return [first, actor], []
            if needs and not again:
                raise LinkError("same_person", row["addon"])
        return [actor], needs

    @staticmethod
    async def _ask(  # noqa: PLR0913 - the parts of one request
        con: asyncpg.Connection,
        row: asyncpg.Record,
        actor: str,
        needs: list[str],
        names: list[str],
        *,
        at_install: bool,
    ) -> dict[str, Any]:
        """``actor`` is the first person of a release with four eyes of the
        functions ``names``; they stay proposals for a second one."""
        if requested_by(row) != actor or requested_functions(row) != names:
            await con.execute(
                "UPDATE flow_api.links SET release_requested_by = $2,"
                " release_requested_digest = declaration_digest,"
                " release_requested_at = clock_timestamp(), release_requested_functions = $3"
                " WHERE addon = $1",
                row["addon"],
                actor,
                names,
            )
            await governance.append(
                con,
                "link.release_requested",
                object_kind="link",
                object_id=row["addon"],
                actor=actor,
                detail={
                    "digest": row["declaration_digest"],
                    "reasons": needs,
                    "at_install": at_install,
                    "functions": names,
                },
            )
        return {
            "addon": row["addon"],
            "state": row["state"],
            "pending": True,
            "awaiting": "second_person",
            "reasons": needs,
            "requested_by": actor,
            "functions": names,
        }

    async def _release(  # noqa: PLR0913, PLR0917 - the parts of one release
        self,
        con: asyncpg.Connection,
        row: asyncpg.Record,
        names: list[str],
        version: str,
        actor: str,
        reason: str,
    ) -> list[str]:
        """Release the functions ``names``; the declaration as a whole once
        nothing is left to decide. Returns what stays a proposal."""
        kept = sorted(set(proposed(row)) - set(names))
        if kept:
            await self._activate(con, row, _part(row, names), version, actor, reason, whole=False)
        else:
            await self._activate(con, row, row["declaration"], version, actor, reason)
        return kept

    async def _activate(  # noqa: PLR0913, PLR0917 - the parts of one approval
        self,
        con: asyncpg.Connection,
        row: asyncpg.Record,
        declaration: dict[str, Any],
        version: str,
        actor: str,
        reason: str,
        whole: bool = True,
    ) -> None:
        """Put ``declaration`` in force, in the transaction of the decision.
        Not ``whole``: a part of the pending declaration, which stays a
        proposal for the rest."""
        addon = row["addon"]
        await con.execute(
            _ACTIVATE_WHOLE if whole else _ACTIVATE_PART,
            addon,
            declaration,
            link.digest(declaration),
            version,
            actor,
            reason,
        )
        # The approved declaration becomes the registration Flow calls
        # with; the approval of the link is the approval of it.
        await ProviderRegistry._upsert(  # noqa: SLF001 - in the transaction of the decision
            con,
            link.manifest_of(addon, version, declaration),
            state="accepted",
            endpoint=self.endpoint(row["provider"]),
            trust="operator",
            signing_keys=(),
            registered_by=f"link:{addon}",
            publisher=None,
            image_digest=None,
        )
        await con.execute(
            "UPDATE flow_providers.providers SET decided_by = $2,"
            " decided_at = clock_timestamp(), decision_reason = $3 WHERE name = $1",
            row["provider"],
            actor,
            reason,
        )

    async def approve_at_install(
        self, addon: str, *, actor: str, digest: str, version: str, reason: str = ""
    ) -> dict[str, Any]:
        """The administrator who installs ``addon`` releases the proposal
        they were shown (``digest``, of the add-on in ``version``) as far as
        the policy of the installation releases it: every function the
        policy holds (``data_class:``, ``egress:``) stays a proposal, the
        rest is released (FLO-58-A2). Switched off, under kritis or for a
        link a person suspended nothing changes. Where the release needs a
        second person (four eyes on) the installer is the first one."""
        async with self.pool.acquire() as con, con.transaction():
            row = await con.fetchrow(
                f"SELECT {_COLUMNS} FROM flow_api.links WHERE addon = $1 FOR UPDATE",  # noqa: S608
                addon,
            )
            if row is None:
                raise LinkError("unknown", addon)
            if not row["pending"]:
                raise LinkError("not_proposed", addon)
            if digest != row["declaration_digest"] or version != row["addon_version"]:
                raise LinkError("changed", addon)
            if not person_rule(
                self.four_eyes_on(), earlier=[row["proposed_by"]], approver=actor
            ).allowed:
                raise LinkError("same_person", addon)
            declaration = row["declaration"]
            wider = link_install.widened(row["approved_declaration"], declaration)
            reasons = link_install.reasons(declaration, self.install)
            if row["state"] == "suspended" and row["suspended_by"] != ACTOR:
                # Stopped by a person, not because the add-on was gone.
                reasons = [*reasons, "suspended"]
            # A reason names a function after its colon; the others hold all.
            holds = {r.partition(":")[2] for r in reasons}
            names = sorted(set(proposed(row)) - holds)
            if "" in holds or (holds and not names):
                return {
                    "addon": addon,
                    "state": row["state"],
                    "pending": True,
                    "approved_at_install": False,
                    "reasons": reasons,
                    "widened": wider,
                }
            persons, needs = self._persons(row, actor, names, again=True)
            if needs:
                asked = await self._ask(con, row, actor, needs, names, at_install=True)
                return {
                    **asked,
                    "approved_at_install": False,
                    "reasons": [*needs, *reasons],
                    "widened": wider,
                }
            kept = await self._release(con, row, names, version, actor, reason)
            await governance.append(
                con,
                "link.approved_at_install",
                object_kind="link",
                object_id=addon,
                actor=actor,
                detail={
                    "digest": digest,
                    "version": version,
                    "person": actor,
                    "persons": persons,
                    "ceiling": self.install.ceiling,
                    "widened": wider,
                    "four_eyes": self.four_eyes_on(),
                    "selbstfreigabe": len(persons) == 1,
                    "functions": names,
                    "kept": kept,
                },
            )
        return {
            "addon": addon,
            "state": "active",
            "pending": bool(kept),
            "approved_at_install": True,
            "reasons": reasons,
            "widened": wider,
            "released_by": persons,
            "selbstfreigabe": len(persons) == 1,
            "functions": names,
            "kept": kept,
        }

    async def suspend(self, addon: str, *, actor: str, reason: str) -> dict[str, Any]:
        """One person stops a link at once; resuming is a decision."""
        async with self.pool.acquire() as con, con.transaction():
            row = await con.fetchrow(
                "SELECT provider, state FROM flow_api.links WHERE addon = $1 FOR UPDATE", addon
            )
            if row is None:
                raise LinkError("unknown", addon)
            if row["state"] != "active":
                raise LinkError("not_active", addon)
            await con.execute(
                "UPDATE flow_api.links SET state = 'suspended', suspended_by = $2,"
                " suspended_at = clock_timestamp(), suspended_reason = $3 WHERE addon = $1",
                addon,
                actor,
                reason,
            )
            await self._provider_state(con, row["provider"], "suspended")
            workflows = await affected(con, row["provider"])
        return {"addon": addon, "state": "suspended", "affected_workflows": workflows}

    # -- signing secret ---------------------------------------------------------------

    async def set_secret(self, addon: str, value: str, *, actor: str) -> dict[str, Any]:
        """Set the signing secret of the receiver (base64 of at least 32
        bytes). The secret before stays valid until the next change, so the
        application can be switched over without a gap."""
        if self.secrets is None:
            raise LinkError("no_secret_store", addon)
        try:
            raw = base64.b64decode(value, validate=True)
        except (binascii.Error, ValueError) as exc:
            raise LinkError("invalid_secret", "the value is base64") from exc
        if len(raw) < SECRET_MIN_BYTES:
            raise LinkError("invalid_secret", f"at least {SECRET_MIN_BYTES} bytes")
        if not await self.pool.fetchval("SELECT true FROM flow_api.links WHERE addon = $1", addon):
            raise LinkError("unknown", addon)
        connection = SECRET_CONNECTION + addon
        try:
            current = str((await self.secrets.read(connection, SECRET_NAMES[0])).value)
        except SecretError:
            current = ""
        if current and current != value:
            await self.secrets.put(connection, SECRET_NAMES[1], current, actor=actor)
        stored = await self.secrets.put(connection, SECRET_NAMES[0], value, actor=actor)
        await self.pool.execute(
            "UPDATE flow_api.links SET secret_set_at = clock_timestamp() WHERE addon = $1", addon
        )
        return {"addon": addon, "version": stored["version"], "set_at": stored["set_at"]}

    async def signing_secrets(self, addon: str) -> tuple[bytes, ...]:
        """The signing secret of ``addon`` and the one before it. A secret the
        platform core provisions for the link replaces the stored one; its
        predecessor counts until the rotation window ends (ADR 0204)."""
        provisioned = self.provisioned().get(addon)
        if provisioned is not None:
            return provisioned.secrets(self.clock())
        if self.secrets is None:
            return ()
        out = []
        for name in SECRET_NAMES:
            try:
                value = str((await self.secrets.read(SECRET_CONNECTION + addon, name)).value)
                out.append(base64.b64decode(value, validate=True))
            except (SecretError, binascii.Error, ValueError):
                continue
        return tuple(out)

    # -- steps ------------------------------------------------------------------------

    async def refusal(  # noqa: PLR0911, PLR0913 - one return per reason
        self,
        provider: str | None,
        capability: str | None,
        data_class: str,
        mode: str,
        *,
        resource: bool = True,
        identity: str = "",
    ) -> str:
        """Why a step of ``provider`` gets no call (a key of
        :data:`REFUSAL_CODES`), or ``""``. A link of the platform catalog
        whose entry is gone answers ``link_gone``, a capability the catalog
        describes differently than approved ``link_changed`` (ADR 0136).
        Providers that are no link are not this registry's business; for a
        link, what is not known (the action, the data class of the run) is
        refused. ``resource`` says
        whether the installation lists the provider as a resource of run
        tokens: an action that forwards the run's token gets no call
        without one (ADR 0123), whoever the run acts as. ``identity`` is the
        service account the step runs as; only a claim of a run names it
        (ADR 0239), so a test run's read never passes the exception to the
        rule that a REST action of the catalog runs as a person."""
        if not provider:
            return ""
        row = await self.pool.fetchrow(
            "SELECT state, declaration, declaration_digest, approved_declaration,"
            " approved_digest, proposed_by, suspended_by, suspended_reason, source_unsound"
            " FROM flow_api.links WHERE provider = $1",
            provider,
        )
        if row is None:
            return ""
        from_catalog = str(row["proposed_by"]).startswith(CATALOG_AUTHOR)
        if row["state"] != "active":
            # The entry left the catalog and nobody approved it since.
            removed = (row["suspended_by"], row["suspended_reason"]) == (ACTOR, REMOVED)
            gone = from_catalog and removed
            return "link_gone" if gone else "link_suspended"
        action = link.actions(row["approved_declaration"]).get(str(capability))
        if action is None:
            # Not, or no longer, in the approved declaration: a bridge that
            # still serves an older declaration is never called for it.
            return "link_action"
        if str(capability) in held(row):
            # The catalog describes the capability differently now, no
            # longer, or in a way that gives no declaration: no call with
            # the description that was approved, whether a new declaration
            # waits, was rejected or cannot be made.
            return "link_changed"
        if link.carries_run_token(action) and action["identity"] == "service":
            # The run token of a service account exists on one path only: a
            # catalog action of an entry that admits the account. Whatever a
            # stored declaration of another source says, it gets no call
            # (ADR 0239).
            if not (
                from_catalog
                and action.get("via") == "rest"
                and self._service_call(provider, action, mode, identity)
            ):
                return "link_person"
        elif (
            from_catalog
            and action.get("via") == "rest"
            and (action["identity"] != "person" or mode == "service")
        ):
            # A REST operation of the catalog carries the person's token
            # and never a service account's (ADR 0227).
            return "link_person"
        if action["identity"] == "service" and mode != "service":
            return "link_identity"
        # What is not known is refused: a data class nobody defined cannot
        # be below a limit.
        if data_class not in DATA_CLASSES:
            return "link_data_class"
        limit = action.get("data_class_max")
        if limit is not None and (
            limit not in DATA_CLASSES or DATA_CLASSES.index(data_class) > DATA_CLASSES.index(limit)
        ):
            return "link_data_class"
        if action["identity"] == "person" and not resource:
            return "link_token"
        return ""

    async def ceiling(self, provider: str, capability: str) -> str | None:
        """The highest class an action of a link may handle, as approved; empty
        when it names none, None for a provider that is no link."""
        row = await self.pool.fetchrow(
            "SELECT approved_declaration FROM flow_api.links WHERE provider = $1", provider
        )
        if row is None:
            return None
        action = link.actions(row["approved_declaration"]).get(capability, {})
        return str(action.get("data_class_max") or "")

    def _service_call(
        self, provider: str, action: Mapping[str, Any], mode: str, identity: str
    ) -> bool:
        """ADR 0239: a REST action of the catalog may be called by a service
        account when every condition holds: the entry offers service
        identities only (the action says ``service``, a person's entry is
        ``person``), it declares an audience, the step runs as ``service``
        and the entry admits the account of the run among its callers."""
        return (
            action["identity"] == "service"
            and "audience" in action
            and mode == "service"
            and bool(identity)
            and self.admits(provider, identity)
        )

    async def handover(self, provider: str | None, capability: str | None) -> dict[str, Any]:
        """What flow-control hands over with a call of an approved REST action
        of a catalog link (ADR 0227): the name of its entry (``server``) and
        the fields Flow fills from the run (``run_fields``). Empty for every
        other step."""
        if not provider:
            return {}
        row = await self.pool.fetchrow(
            "SELECT state, approved_declaration FROM flow_api.links WHERE provider = $1",
            provider,
        )
        if row is None or row["state"] != "active":
            return {}
        action = link.actions(row["approved_declaration"]).get(str(capability))
        if action is None or action.get("via") != "rest" or "server" not in action:
            return {}
        return {
            "server": str(action["server"]),
            "run_fields": [str(f) for f in action.get("run_fields", ())],
        }

    # -- quarantine -------------------------------------------------------------------

    async def request_replay(self, addon: str, event_id: int, *, actor: str) -> dict[str, Any]:
        """Mark a quarantined event for another try; the receiver handles it
        again against the declaration then in force."""
        status: str = await self.pool.execute(
            "UPDATE flow_api.link_events SET state = 'replay', decided_by = $3,"
            " decided_at = clock_timestamp() WHERE id = $2 AND addon = $1"
            " AND state = 'quarantined'",
            addon,
            event_id,
            actor,
        )
        if not status.endswith(" 1"):
            raise LinkError("not_quarantined", f"{addon}/{event_id}")
        return {"addon": addon, "event": event_id, "state": "replay"}

    async def discard(self, addon: str, event_id: int, *, actor: str) -> dict[str, Any]:
        """Drop a quarantined event for good: its body is deleted at once,
        the row stays as the record of the decision."""
        status: str = await self.pool.execute(
            "UPDATE flow_api.link_events SET state = 'discarded', body = NULL, decided_by = $3,"
            " decided_at = clock_timestamp() WHERE id = $2 AND addon = $1"
            " AND state = 'quarantined'",
            addon,
            event_id,
            actor,
        )
        if not status.endswith(" 1"):
            raise LinkError("not_quarantined", f"{addon}/{event_id}")
        return {"addon": addon, "event": event_id, "state": "discarded"}

    async def housekeeping(self) -> int:
        """Chain refused events (one entry per add-on and reason since the
        last pass) and drop quarantined bodies past their keeping time."""
        async with self.pool.acquire() as con, con.transaction():
            rows = await con.fetch(
                "WITH done AS (UPDATE flow_api.link_events SET chained = true"
                " WHERE state = 'refused' AND NOT chained RETURNING addon, reason)"
                " SELECT addon, reason, count(*) AS n FROM done GROUP BY 1, 2 ORDER BY 1, 2"
            )
            for row in rows:
                await governance.append(
                    con,
                    "link.event_refused",
                    object_kind="link",
                    object_id=row["addon"][:128],
                    actor="flow-ingress",
                    detail={"reason": row["reason"], "count": row["n"]},
                )
            await con.execute(
                "DELETE FROM flow_api.link_events WHERE received_at <"
                " clock_timestamp() - make_interval(secs => $1)",
                QUARANTINE_KEEP_S,
            )
        return len(rows)
