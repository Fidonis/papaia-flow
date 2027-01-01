"""Triggers and blocks from the platform catalog (FLO-26, PLT-46, PLT-49,
PLT-05; ADR 0136).

In the stack the core renders what every add-on and core profile declares
into ``platform/services.json``. flow-control reads that file, read-only,
with the reader of the platform contract package and derives one link per
entry (:mod:`papaia_flow_contract.link`):

* every declared operation is one action (a block), every declared event one
  event (a trigger); an entry that declares neither is no link. Nothing is
  made up: the standard operations of a server and user interfaces are no
  blocks;
* the link is named after the entry id (``.`` and ``_`` become ``-``); an id
  that cannot be named so, and ids that would share a name, are refused and
  never merged;
* every action and event carries ``described``, the digest of its capability
  description (the declared operation or event together with kind, audience
  and identity kinds of the entry). A changed capability therefore changes
  the digest a decision approves, and the registry gives the changed
  capability no call before it is approved again. The address, the state
  (running or stopped) and the approved callers of an entry are no part of
  it: starting or stopping an add-on asks nobody for a new decision.

The catalog is an offer, never a permission: a derived link is a proposal
like every other link, and the target checks the rights of the person on
every call. Flow's own entry (audience ``flow``) is left out; a flow starts
another flow with the step of the engine, not through its own interface for
other modules.

How a derived action is called stays in the catalog entry: an operation
``via: tools`` names the entry as ``server`` and the operation as ``tool``;
an operation ``via: rest`` names the entry as ``server`` with the declared
method and path (ADR 0227). The address is no part of the declaration:
flow-control hands it over with each call (:class:`LinkAddresses`).

The catalog also carries the four-eyes setting of the installation
(``approvals.four_eyes``, E-18), the only one of the platform: Flow keeps
none of its own (:func:`four_eyes_of`, ADR 0141).

Which links get a run token (ADR 0196) follows the confirmed pairings the
core renders as ``azp`` of an entry: an entry that serves persons and names
Flow's exchanging client there is a target with its audience
(:func:`run_token_targets`, :class:`RunTokenTargets`). An add-on cannot
declare ``azp``; what is not paired gets no target. An entry that offers
service identities only is no such target: a service account named among its
callers gets its own token for the entry's audience (:func:`service_targets`,
ADR 0239).
"""

from __future__ import annotations

import logging
import re
from collections import Counter
from collections.abc import Iterator, Mapping
from pathlib import Path
from typing import Any

from papaia_kit import catalog as kit
from papaia_kit import names as kit_names

from papaia_flow_contract import link, spec
from papaia_flow_services import links, names

log = logging.getLogger("papaia.flow.catalog")

SETTING = "FLOW_PLATFORM_CATALOG"
# The release model of Flow knows reading, writing and sending. Deleting is
# rated as writing, a rights check as reading; the declared effect stays part
# of the description digest.
EFFECTS = {"read": "read", "check": "read", "write": "write", "delete": "write", "send": "send"}
_SEPARATORS = re.compile(r"[._-]+")
_DESCRIBING = ("kind", "audience", "identity")


def four_eyes_of(data: Mapping[str, Any]) -> bool:
    """Whether the catalog ``data`` asks for four eyes, by the rule of the
    kit (``papaia_kit.catalog.four_eyes_setting``): on in every profile but
    ``standard`` (``kritis`` always), otherwise when ``approvals.four_eyes``
    is not exactly ``off``. Off is the default; a value that is not
    understood never falls back to it."""
    if data.get("security_profile", "standard") != "standard":
        return True
    approvals = data.get("approvals", {})
    if not isinstance(approvals, Mapping):
        return True
    value = approvals.get("four_eyes", kit.FOUR_EYES_DEFAULT)
    return not (type(value) is str and value == "off")


def link_name(entry_id: str) -> str | None:
    """The name of the link of the entry ``entry_id``; None when the id has
    no such name."""
    name = entry_id.replace(".", "-").replace("_", "-")
    return name if link.ADDON_NAME.match(name) else None


def capability_name(name: str) -> str | None:
    """The name of an operation as a link writes it (lower case, one
    separator at a time); None when there is none. The call keeps the
    spelling of the catalog."""
    out = _SEPARATORS.sub(lambda found: found.group()[0], name.lower()).strip("._-")
    fits = link.ENTRY_NAME.fullmatch(out) and len(out) <= link.ENTRY_NAME_MAX
    return out if fits else None


def _plain(value: Any) -> Any:
    """The read-only data of the reader as plain lists and dictionaries."""
    if isinstance(value, Mapping):
        return {str(key): _plain(item) for key, item in value.items()}
    if isinstance(value, list | tuple):
        return [_plain(item) for item in value]
    return value


def described(entry: kit.Entry, capability: Mapping[str, Any]) -> str:
    """Digest of the capability description of one operation or event."""
    about = {key: entry.data[key] for key in _DESCRIBING if key in entry.data}
    return kit.content_hash({"entry": about, "capability": capability})


def _authored(schema: Any) -> tuple[Any, list[str]]:
    """The input schema an author fills and the fields Flow fills from the
    run (ADR 0227): a top-level property ``data_class`` is the class of the
    run. It leaves the schema of the author; with ``additionalProperties:
    false`` a value the author writes is refused when the definition is
    checked, and flow-control writes the class of the run at every call."""
    if not isinstance(schema, dict):
        return schema, []
    properties = schema.get("properties")
    if not isinstance(properties, dict) or "data_class" not in properties:
        return schema, []
    out = dict(schema)
    out["properties"] = {k: v for k, v in properties.items() if k != "data_class"}
    required = schema.get("required")
    if isinstance(required, list):
        out["required"] = [field for field in required if field != "data_class"]
        if not out["required"]:
            del out["required"]
    return out, ["data_class"]


def _rest_only(entry: kit.Entry) -> bool:
    """Whether every operation of ``entry`` is a REST operation."""
    operations = entry.data.get("operations", ())
    return bool(operations) and all(op.get("via") == "rest" for op in operations)


def _action(name: str, entry: kit.Entry, operation: Mapping[str, Any]) -> dict[str, Any] | None:
    capability = capability_name(str(operation["name"]))
    if capability is None:
        return None
    person = "person" in entry.data.get("identity", ())
    out: dict[str, Any] = {
        "name": capability,
        "version": int(operation["version"]),
        "title": _plain(operation["title"]),
        "via": "tools",
        "server": name,
        "tool": str(operation["name"]),
        "identity": "person" if person else "service",
        "effect": EFFECTS[str(operation["effect"])],
        "retry": str(operation["retry"]),
        "input_schema": _plain(operation["input_schema"]),
        "output_schema": _plain(operation["output_schema"]),
        "data_class_max": str(operation["data_class_max"]),
        "described": described(entry, operation),
    }
    if operation.get("via") == "rest":
        # A REST route of the entry (ADR 0227): method and path are part of
        # the capability; the address is not and comes with each call.
        del out["tool"]
        out |= {
            "via": "rest",
            "method": str(operation["method"]),
            "path": str(operation["path"]),
            "operation": str(operation["name"]),
        }
        out["input_schema"], fields = _authored(out["input_schema"])
        if fields:
            out["run_fields"] = fields
    if "audience" in entry.data and (person or _rest_only(entry)):
        # A person's action names it for the run token of the person; an
        # entry that offers service identities and declares REST operations
        # only names it for the token of the run's service account (ADR
        # 0239; one call of such a bridge is checked against one audience,
        # so an entry that also declares tool calls keeps its secret). The
        # callers the entry admits are read from the catalog at the call and
        # are no part of the declaration (:class:`ServiceTargets`).
        out["audience"] = str(entry.data["audience"])
    if "timeout" in operation:
        out["timeout"] = str(operation["timeout"])
    return out


def _event(entry: kit.Entry, event: Mapping[str, Any]) -> dict[str, Any] | None:
    name = str(event["name"])
    # The sender names the event as the catalog does: no other spelling.
    if capability_name(name) != name:
        return None
    return {
        "name": name,
        "version": int(event["version"]),
        "title": _plain(event["title"]),
        # The signed receiver of Flow stays the way in (flow-ingress).
        "delivery": "webhook",
        "auth": "hmac",
        "format": "cloudevents",
        "data_schema": _plain(event["payload_schema"]),
        "data_class_hint": str(event["data_class_max"]),
        "described": described(entry, event),
    }


def declaration(name: str, entry: kit.Entry) -> tuple[dict[str, Any] | None, str]:
    """The link declaration of ``entry`` under the link name ``name`` and
    why there is none (``""``: sound). An entry that declares nothing gives
    ``(None, "")``."""
    operations = entry.data.get("operations", ())
    events = entry.data.get("events", ())
    if not operations and not events:
        return None, ""
    actions = [_action(name, entry, operation) for operation in operations]
    triggers = [_event(entry, event) for event in events]
    if None in actions or None in triggers:
        return None, "name"
    out: dict[str, Any] = {"api": 1, "source": link.SOURCE_PREFIX + name}
    if triggers:
        out["events"] = triggers
    if actions:
        out["actions"] = actions
    if link.declaration_errors(out):
        return None, "schema"
    if link.problems(name, out):
        return None, "source"
    try:
        size = len(spec.canonical(out))
    except (TypeError, ValueError, RecursionError):
        return None, "schema"
    return (out, "") if size <= links.DECLARATION_MAX_BYTES else (None, "too_large")


def offered(
    catalog: kit.Catalog, *, own_audiences: tuple[str, ...] = names.AUDIENCES
) -> list[tuple[str, links.Found]]:
    """What the entries of ``catalog`` declare, by link name. An entry that
    is not sound has no declaration and its reason, as an add-on directory
    that is not sound has. Flow's own entries (any of its audiences: the
    relay's flow.runs and flow-api's flow.use and flow.me, ADR 0183) are no
    link of Flow."""
    named: dict[str, list[kit.Entry]] = {}
    out: dict[str, links.Found] = {}
    for entry_id in sorted(catalog.entries):
        entry = catalog.entries[entry_id]
        if entry.data.get("audience") in own_audiences:
            continue
        if not entry.data.get("operations") and not entry.data.get("events"):
            continue
        name = link_name(entry.id)
        if name is None:
            # Kept apart from every sound name: ``_`` is in no link name.
            out[f"_{entry.id}"[:128]] = (entry.version, None, "name", entry.content_hash.encode())
            continue
        named.setdefault(name, []).append(entry)
    for name, entries in named.items():
        raw = "".join(sorted(e.content_hash for e in entries)).encode()
        if len(entries) > 1:
            out[name] = (entries[0].version, None, "name", raw)
            continue
        declared, reason = declaration(name, entries[0])
        if declared is not None or reason:
            out[name] = (entries[0].version, declared, reason, raw)
    return sorted(out.items())


def run_token_targets(
    catalog: kit.Catalog, client: str, *, own_audiences: tuple[str, ...] = names.AUDIENCES
) -> dict[str, str]:
    """The run-token targets the confirmed pairings of ``client`` give, by
    the provider name of the link, with the audience of the entry (ADR 0196). An entry counts
    when it declares operations, serves persons, names an audience that is
    not Flow's own and names ``client`` among its approved callers
    (``azp``, rendered by the core from the confirmed pairings, never from
    a manifest). Ids that share a link name give no target, as they give
    no link (rule 2 of ADR 0136)."""
    named: Counter[str] = Counter()
    paired: dict[str, str] = {}
    for entry_id in sorted(catalog.entries):
        name = link_name(entry_id)
        if name is None:
            continue
        named[name] += 1
        data = catalog.entries[entry_id].data
        audience = data.get("audience")
        if (
            isinstance(audience, str)
            and audience not in own_audiences
            and data.get("operations")
            and "person" in data.get("identity", ())
            and client in data.get("azp", ())
        ):
            paired[name] = audience
    # Keyed as steps name the provider of a link (its registry name, as
    # ``link.manifest_of`` gives it), not by the link name itself.
    return {
        link.provider_id(name): audience for name, audience in paired.items() if named[name] == 1
    }


def _audience_is_its_own(data: Mapping[str, Any], audience: str) -> bool:
    """Whether the entry may name ``audience``: one the naming register of the
    platform kit lists is named only by the modules it lists for it, so an
    entry cannot take the audience of another module (ADR 0239). An audience
    the register does not know (an add-on of another catalog) is the entry's
    own as long as no other entry of the catalog names it."""
    declarers = kit_names.declarers(audience, "audience")
    return declarers is None or str(data.get("provider", "")) in declarers


def service_targets(
    catalog: kit.Catalog, *, own_audiences: tuple[str, ...] = names.AUDIENCES
) -> dict[str, tuple[str, frozenset[str]]]:
    """The entries whose REST operations a service account may call with its
    own run token (ADR 0239), by the provider name of the link: the audience
    and the callers (``azp``) the entry admits. An entry counts when it
    offers exactly the identity ``service`` (an entry that also offers
    ``person`` is a person's entry, ADR 0227), names an audience that is not
    Flow's own, that no other entry of the catalog names and that the naming
    register does not list for another module, and declares REST operations
    only. Ids that share a
    link name give none, as they give no link."""
    named: Counter[str] = Counter()
    audiences = Counter(
        e.data.get("audience") for e in catalog.entries.values() if "audience" in e.data
    )
    found: dict[str, tuple[str, frozenset[str]]] = {}
    for entry_id in sorted(catalog.entries):
        name = link_name(entry_id)
        if name is None:
            continue
        named[name] += 1
        data = catalog.entries[entry_id].data
        audience = data.get("audience")
        callers = data.get("azp", ())
        if (
            isinstance(audience, str)
            and audience not in own_audiences
            and audiences[audience] == 1
            and _audience_is_its_own(data, audience)
            and tuple(data.get("identity", ())) == ("service",)
            and isinstance(callers, (list, tuple))
            and _rest_only(catalog.entries[entry_id])
        ):
            found[name] = (audience, frozenset(str(c) for c in callers))
    return {link.provider_id(n): target for n, target in found.items() if named[n] == 1}


def addresses(
    catalog: kit.Catalog, *, own_audiences: tuple[str, ...] = names.AUDIENCES
) -> dict[str, str]:
    """The addresses of the entries that are links, by the provider name of
    the link (ADR 0227): where a REST operation of the entry is called.
    Entries whose ids share a link name give none, as they give no link."""
    named: Counter[str] = Counter()
    found: dict[str, str] = {}
    for entry_id in sorted(catalog.entries):
        name = link_name(entry_id)
        if name is None:
            continue
        named[name] += 1
        data = catalog.entries[entry_id].data
        address = data.get("address")
        if isinstance(address, str) and data.get("audience") not in own_audiences:
            found[name] = address
    return {link.provider_id(name): url for name, url in found.items() if named[name] == 1}


class PlatformCatalog:
    """The platform catalog as flow-control reads it: the last valid state.
    Every pass of the file reader looks at the file (size, time and inode)
    and reads it again only when it changed."""

    def __init__(self, path: Path) -> None:
        self.reader = kit.ServicesReader(path)
        self._derived: tuple[str, list[tuple[str, links.Found]]] | None = None
        self._waiting = False

    @property
    def status(self) -> kit.ReaderStatus:
        return self.reader.status

    def four_eyes(self) -> bool:
        """The four-eyes setting of the last valid state; on while there is
        none (not rendered yet, never valid): nothing is released by one
        person on a setting nobody read."""
        return kit.four_eyes_required(self.reader.get())

    def offered(self) -> list[tuple[str, links.Found]] | None:
        """The links the catalog offers; None when nothing is known: a file
        that was never valid, or that is not there at the first read (the
        core may not have rendered it yet). Then no link is taken for
        removed. A file that disappears later keeps the last valid state;
        a delivery without a platform does not set the catalog at all."""
        catalog = self.reader.refresh()
        if catalog is None:
            if self.reader.status.absent and not self._waiting:
                self._waiting = True
                log.warning("platform catalog: no file yet, links stay as they are")
            return None
        self._waiting = False
        if self._derived is None or self._derived[0] != catalog.digest:
            found = offered(catalog)
            reasons = Counter(reason for _, (_, _, reason, _) in found if reason)
            log.info("platform catalog: %d links offered, refused: %s", len(found), dict(reasons))
            self._derived = (catalog.digest, found)
        return self._derived[1]


class RunTokenTargets(Mapping[str, str]):
    """The resources of run tokens of flow-control (ADR 0196): ``provider``
    to ``audience``. The targets of the platform catalog for ``client``,
    read anew whenever the file changed, and over them ``configured``
    (``FLOW_OIDC_RESOURCES``), which wins for every provider it names.
    Without a catalog that was ever valid only ``configured`` counts; a file
    that is not valid keeps the last valid state."""

    def __init__(self, configured: Mapping[str, str], source: PlatformCatalog, client: str) -> None:
        self.configured = dict(configured)
        self.source = source
        self.client = client
        self._digest = ""
        self._derived: list[str] | None = None
        self._merged: Mapping[str, str] = self.configured

    def _current(self) -> Mapping[str, str]:
        catalog = self.source.reader.refresh()
        if catalog is None or catalog.digest == self._digest:
            return self._merged
        derived = run_token_targets(catalog, self.client)
        if sorted(derived) != self._derived:
            # Link names only: which links Flow asks tokens for, no token.
            log.info("platform catalog: run tokens for the links %s", sorted(derived))
        self._digest, self._derived = catalog.digest, sorted(derived)
        self._merged = {**derived, **self.configured}
        return self._merged

    def __getitem__(self, provider: str) -> str:
        return self._current()[provider]

    def __iter__(self) -> Iterator[str]:
        return iter(dict(self._current()))

    def __len__(self) -> int:
        return len(self._current())


class LinkAddresses:
    """The address of a link's entry as the catalog names it now (ADR 0227),
    read anew whenever the file changed; a file that is not valid keeps the
    last valid state, and without one there is no address."""

    def __init__(self, source: PlatformCatalog) -> None:
        self.source = source
        self._digest = ""
        self._found: dict[str, str] = {}

    def __call__(self, provider: str) -> str | None:
        catalog = self.source.reader.refresh()
        if catalog is not None and catalog.digest != self._digest:
            self._digest, self._found = catalog.digest, addresses(catalog)
        return self._found.get(provider)


class ServiceTargets:
    """The service-only entries of the platform catalog as flow-control
    reads them now (ADR 0239): ``provider`` to ``(audience, admitted callers)``,
    read anew whenever the file changed; a file that is missing or not valid
    gives no target at all."""

    def __init__(self, source: PlatformCatalog) -> None:
        self.source = source
        self._digest = ""
        self._found: dict[str, tuple[str, frozenset[str]]] = {}

    def get(self, provider: str) -> tuple[str, frozenset[str]] | None:
        """The target of ``provider``. Fail closed (ADR 0239): unlike the other
        readings of the catalog, a file that cannot be read or is not valid
        gives no target at the next call, so a caller the core withdrew never
        keeps a token because the file went bad or away."""
        catalog = self.source.reader.refresh()
        if catalog is None or self.source.reader.status.error is not None:
            self._digest, self._found = "", {}
            return None
        if catalog.digest != self._digest:
            self._digest, self._found = catalog.digest, service_targets(catalog)
        return self._found.get(provider)

    def admits(self, provider: str, account: str) -> bool:
        """Whether the entry of ``provider`` names ``account`` among the
        callers it admits."""
        found = self.get(provider)
        return found is not None and bool(account) and account in found[1]


def from_env(env: Mapping[str, str]) -> PlatformCatalog | None:
    """The catalog named by ``FLOW_PLATFORM_CATALOG`` (unset: none)."""
    path = env.get(SETTING, "").strip()
    return PlatformCatalog(Path(path)) if path else None
