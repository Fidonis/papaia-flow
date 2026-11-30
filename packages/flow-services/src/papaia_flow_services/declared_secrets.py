"""The secrets a provider's contract declares for its connection (FLOW-112; ADR 0053).

A manifest names the secrets of its connection in ``spec.connection
.secrets``. Flow keeps, hands over and refers to only those:

* ``POST /connections/<name>/secrets`` and a proposal refuse a secret the
  contract does not declare (``FLOW-CONNECTION-SECRET-NOT-DECLARED``);
* the claim of a step issues a secret reference only for a declared secret
  the connection holds, and a redemption hands out only declared names;
* a secret stored before this rule is reported by the release check,
  ``flow-doctor --secrets`` and the smoke test, never used.

A manifest that declares a connection without ``secrets`` declares none. A
manifest without a ``connection`` takes no connection on its actions; a
trigger of such a provider (``webhook``) gets the secrets of the connection
its subscription names by lease (ADR 0089), so a secret for it is not
checked against a list here. A provider Flow does not know declares none.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any, Protocol

NOT_DECLARED = "FLOW-CONNECTION-SECRET-NOT-DECLARED"


class _Target(Protocol):
    @property
    def approved_manifest(self) -> dict[str, Any] | None: ...

    @property
    def manifest(self) -> dict[str, Any] | None: ...


class _Registry(Protocol):
    async def target(self, provider: str) -> Any: ...


def declared(manifest: Mapping[str, Any] | None) -> frozenset[str] | None:
    """``spec.connection.secrets`` of ``manifest``; empty when it declares a
    connection without secrets (or no manifest is known), None when it
    declares no connection."""
    if not isinstance(manifest, Mapping):
        return frozenset()
    spec = manifest.get("spec")
    connection = spec.get("connection") if isinstance(spec, Mapping) else None
    if connection is None:
        return None
    if not isinstance(connection, Mapping):
        return frozenset()
    names = connection.get("secrets") or ()
    return frozenset(str(n) for n in names if isinstance(n, str))


def of_target(target: _Target) -> frozenset[str] | None:
    """The declaration of the approved registration (a pending one does not
    change what Flow hands out, T-40)."""
    return declared(target.approved_manifest or target.manifest)


async def of_provider(registry: _Registry, provider: str) -> frozenset[str] | None:
    """The declaration of ``provider``; empty for a provider Flow does not know."""
    try:
        target = await registry.target(provider)
    except LookupError:
        return frozenset()
    return of_target(target)


def usable(names: Iterable[str], declaration: frozenset[str] | None, *, step: bool) -> list[str]:
    """The stored ``names`` Flow may refer to or hand out: the declared ones.
    A provider that declares no connection gets none for a step and, for a
    trigger's lease, what its connection holds (ADR 0089)."""
    if declaration is None:
        return [] if step else list(names)
    return [n for n in names if n in declaration]


def undeclared(name: str, declaration: frozenset[str] | None) -> bool:
    """Whether a secret ``name`` is refused for a connection of this contract."""
    return declaration is not None and name not in declaration
