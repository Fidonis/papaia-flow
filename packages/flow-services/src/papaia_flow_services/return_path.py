"""Return path of a named target: ``from`` to an address of the catalog
(oberflaeche 2.5, PLT-74; ADR 0139).

A calling module appends ``<module>:<target>:<key>``; Flow turns it into an
address only through the platform catalog::

    key = "-"                  target pattern without placeholder
        | <id>                 one placeholder, id = [A-Za-z0-9-]{1,64}
        | <id>~<version>       two placeholders, version = [1-9][0-9]{0,8}

Everything else is discarded (``None``): an unknown or stopped module, an
unknown target, a character outside these classes (``/``, ``.``, ``%``, a
scheme, white space, a line break), a key that does not fit the pattern, or
a value longer than :data:`MAX_LENGTH`. An address passed as a parameter is
never evaluated: the result is always ``public_url`` of the catalog joined
with the pattern of the catalog, so it cannot leave the hosts the catalog
names (OWASP Unvalidated Redirects and Forwards).

The rule and its vectors are those of ``resolve_from`` of the platform
contract package; this module applies them until the pinned release of that
package ships the function.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any

from papaia_kit import catalog as kit

MAX_LENGTH = 256
ADMIN_TARGET = "admin"
_FROM = re.compile(
    r"(?P<module>[a-z0-9][a-z0-9._-]{0,127})"
    r":(?P<target>[a-z][a-z0-9_]{0,39})"
    r":(?P<key>[A-Za-z0-9~-]{1,74})"
)
_ID = re.compile(r"[A-Za-z0-9-]{1,64}")
_VERSION = re.compile(r"[1-9][0-9]{0,8}")
_PLACEHOLDER = re.compile(r"\{[a-z][a-z0-9_]{0,39}\}")
_LIST_KEY = "-"
_ID_AND_VERSION = 2


def valid_from(value: object) -> bool:
    """The shape of ``from`` alone, without the catalog."""
    return isinstance(value, str) and len(value) <= MAX_LENGTH and bool(_FROM.fullmatch(value))


def resolve_from(catalog: kit.Catalog | None, value: object) -> str | None:
    """The absolute address for ``value``, or ``None`` to discard it."""
    if catalog is None or not valid_from(value):
        return None
    assert isinstance(value, str)  # noqa: S101 - checked by valid_from
    match = _FROM.fullmatch(value)
    assert match is not None  # noqa: S101 - checked by valid_from
    surface = catalog.surface(match["module"])
    if surface is None or not surface.running:
        return None
    pattern = _pattern(surface.data, match["target"])
    if pattern is None:
        return None
    values = _key_values(match["key"], len(_PLACEHOLDER.findall(pattern)))
    if values is None:
        return None
    filled = iter(values)
    return surface.public_url.rstrip("/") + _PLACEHOLDER.sub(lambda _: next(filled), pattern)


def _pattern(ui: Mapping[str, Any], name: str) -> str | None:
    targets = ui.get("targets") or {}
    if name in targets:
        return str(targets[name]["pattern"])
    if name == ADMIN_TARGET and "admin_url" in ui:
        return str(ui["admin_url"])
    return None


def _key_values(key: str, placeholders: int) -> tuple[str, ...] | None:
    if placeholders == 0:
        return () if key == _LIST_KEY else None
    if placeholders == 1:
        return (key,) if key != _LIST_KEY and _ID.fullmatch(key) else None
    if placeholders == _ID_AND_VERSION:
        ident, sep, version = key.partition("~")
        if not sep or ident == _LIST_KEY or not _ID.fullmatch(ident):
            return None
        return (ident, version) if _VERSION.fullmatch(version) else None
    return None
