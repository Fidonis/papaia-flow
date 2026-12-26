"""``flow-doctor --bundle``: the diagnosis of the installed bundle in the stack
(FLO-44-A2, FL-31).

The action ``doctor`` of the manifest runs it in the stack. It holds no
credential and reads no file of the operator (P33, T58: no token file on the
host); everything it reads is public or the core's, read-only:

* ``catalog``: the platform catalog the core renders is readable and valid
  against the kit's schema, and lists Flow (``flow.console``, ``flow.runs``)
  in the state ``running`` the core sets on ``addon start``;
* ``roles``: the roles Flow declares for the realm sync are in the catalog;
* ``realm``: the discovery document of the realm offers the scope
  ``aud-flow`` the realm sync creates for confirmed pairings;
* ``halt``: the halt folder of the core is there and, when it holds
  ``halt.json``, that file is readable;
* ``directory``: what flow-control reports of its last reconciliation with
  the persons of the realm. An installation without the client
  ``flow-directory`` is a note, not a fault: the platform does not create it.

The realm itself belongs to the core; ``papaia-ctl realm sync --check``
compares it in full. Lines never carry values of an answer or an address
of a failed connection.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path

from papaia_kit import catalog as kit

from papaia_flow_services import directory_report, names

CHECKS = ("catalog", "roles", "realm", "halt", "directory")
PROVIDER = "papaia-flow"
ENTRIES = ("flow.console", "flow.runs")
CONSOLE = "flow.console"
HALT_FILE = "halt.json"
TIMEOUT_S = 10.0

# What the realm answers is checked here, whatever its shape.
Discovery = Callable[[], object]


@dataclass(frozen=True)
class Result:
    name: str
    ok: bool
    detail: str
    # Green, with something the administrator should know.
    note: bool = False


def _read_catalog(path: Path) -> tuple[kit.Catalog | None, str]:
    try:
        with path.open("rb") as handle:
            data = handle.read(kit.MAX_BYTES + 1)
    except OSError:
        return None, f"{path} is not readable"
    if len(data) > kit.MAX_BYTES:
        return None, f"{path} is larger than {kit.MAX_BYTES} bytes"
    try:
        return kit.parse_services(data), ""
    except kit.CatalogError as exc:
        return None, f"{path} is not valid: {exc}"


def _catalog(catalog: kit.Catalog | None, problem: str) -> Result:
    if catalog is None:
        return Result("catalog", False, problem)
    found = {
        entry_id: catalog.entries[entry_id]
        for entry_id in ENTRIES
        if entry_id in catalog.entries and catalog.entries[entry_id].provider == PROVIDER
    }
    missing = [entry_id for entry_id in ENTRIES if entry_id not in found]
    if missing:
        return Result("catalog", False, f"no entry {', '.join(missing)} of {PROVIDER}")
    not_running = sorted(
        f"{entry_id} {entry.state.value if entry.state else 'without state'}"
        for entry_id, entry in found.items()
        if entry.state != kit.State.RUNNING
    )
    if not_running:
        return Result("catalog", False, ", ".join(not_running))
    return Result("catalog", True, f"{', '.join(ENTRIES)} listed, state running")


def _roles(catalog: kit.Catalog | None) -> Result:
    if catalog is None or CONSOLE not in catalog.entries:
        return Result("roles", False, "the catalog lists no roles of Flow")
    declared = catalog.entries[CONSOLE].data.get("roles") or ()
    present = {r.get("name") for r in declared if isinstance(r, Mapping)}
    missing = [role for role in names.CATALOG_ROLES if role not in present]
    if missing:
        return Result("roles", False, f"missing in the catalog: {', '.join(missing)}")
    return Result("roles", True, ", ".join(names.CATALOG_ROLES))


class UnreachableError(OSError):
    """The discovery was not read; ``reason`` says why in words fit to print."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


UNTRUSTED = (
    "its certificate is not trusted: set PAPAIA_FLOW_SSL_CERT_FILE to the CA file"
    " of the platform, /certs/local-ca.crt, and start Flow again"
)


def _realm(discovery: Discovery, realm: str) -> Result:
    try:
        document = discovery()
    except (OSError, ValueError, RuntimeError) as exc:
        reason = exc.reason if isinstance(exc, UnreachableError) else type(exc).__name__
        return Result("realm", False, f"discovery of realm {realm} not reachable ({reason})")
    scopes = document.get("scopes_supported") if isinstance(document, Mapping) else None
    if not isinstance(scopes, list) or not all(isinstance(s, str) for s in scopes):
        return Result("realm", False, f"discovery of realm {realm} lists no scopes")
    if names.API_SCOPE not in scopes:
        return Result(
            "realm",
            False,
            f"realm {realm} offers no scope {names.API_SCOPE} (realm sync of the core)",
        )
    return Result("realm", True, f"realm {realm} offers {names.API_SCOPE}")


def _halt(folder: Path) -> Result:
    if not folder.is_dir():
        return Result("halt", False, f"{folder} is no folder")
    path = folder / HALT_FILE
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return Result("halt", True, "readable, no halt")
    except (OSError, UnicodeDecodeError):
        return Result("halt", False, f"{path} is not readable")
    try:
        state = json.loads(text)
    except ValueError:
        return Result("halt", False, f"{path} is no JSON")
    if not isinstance(state, dict):
        return Result("halt", False, f"{path} is no object")
    return Result("halt", True, "readable")


def _directory(path: Path) -> Result:
    try:
        state, at = directory_report.read(path)
    except FileNotFoundError:
        return Result("directory", True, "flow-control has not reported yet", note=True)
    except (OSError, ValueError):
        return Result("directory", False, f"{path} is not readable")
    last = f" (last round {at})" if at else ""
    if state == directory_report.NO_ACCOUNT:
        return Result(
            "directory",
            True,
            "no client flow-directory in the realm: notifications reach nobody, no deputy can"
            " be chosen in the personal area, a person who leaves causes no follow-up tasks;"
            f' see "Person directory" in the README{last}',
            note=True,
        )
    if state == directory_report.FAILING:
        return Result(
            "directory",
            False,
            f"the reconciliation with the realm fails, the log of flow-control says why{last}",
        )
    return Result("directory", True, f"reconciled with the realm{last}")


def check(
    *,
    catalog: Path,
    halt_dir: Path,
    discovery: Discovery,
    directory_state: Path,
    realm: str = "papaia",
) -> list[Result]:
    """The results in the order of :data:`CHECKS`."""
    parsed, problem = _read_catalog(catalog)
    return [
        _catalog(parsed, problem),
        _roles(parsed),
        _realm(discovery, realm),
        _halt(halt_dir),
        _directory(directory_state),
    ]


def fetch_discovery(idp: str, realm: str) -> Discovery:  # pragma: no cover - needs an IdP
    """The public discovery document of ``realm`` at ``idp``; no credential."""
    import httpx  # noqa: PLC0415 - only the realm check needs it

    def fetch() -> object:
        url = f"{idp.rstrip('/')}/realms/{realm}/.well-known/openid-configuration"
        try:
            answer = httpx.get(url, timeout=TIMEOUT_S, follow_redirects=False)
            answer.raise_for_status()
            document = answer.json()
        except httpx.HTTPError as exc:
            # The class alone, never the text: it may carry the address.
            untrusted = "CERTIFICATE_VERIFY_FAILED" in str(exc)
            raise UnreachableError(UNTRUSTED if untrusted else type(exc).__name__) from None
        if not isinstance(document, dict):
            raise ValueError("no object")
        return document

    return fetch


def report(results: list[Result]) -> tuple[list[str], int]:
    """The printed lines and the exit code (0 all green, 1 otherwise)."""
    lines = [
        f"{'ERROR' if not r.ok else 'NOTE ' if r.note else 'OK   '} {r.name}: {r.detail}"
        for r in results
    ]
    failed = sum(1 for r in results if not r.ok)
    notes = sum(1 for r in results if r.ok and r.note)
    if failed:
        lines.append(f"ERROR bundle: {failed} of {len(results)} checks failed")
    else:
        noted = f", {notes} with a note" if notes else ""
        lines.append(f"OK    bundle: all {len(results)} checks passed{noted}")
    return lines, 1 if failed else 0
