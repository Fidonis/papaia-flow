"""Use of a stored connection (FL-34, FL-17; FLO-33, PLT-53; ADR 0158).

Connections are used, never shown, and their credentials have one source:
the connection registry of the core for a linked connection, Flow's own
store for everything else. Wherever credentials of a connection are handed
out (the claim of a step, the delivery of a notification, the redemption of
a reference or a lease of a trigger), flow-control asks first whether the
connection is still shared with the identity that uses it:

* an account of the registry only for the person the link names (the
  registry is where the person shares it; a right of use in Flow cannot hand
  it to someone else, PLT-53-A4), and only while the registry lists it among
  the accounts the person lets Flow use (FLO-33-A4). The list carries no
  value, so asking opens nothing and counts as no use;
* a secret of Flow's own store only while a right of use names the person,
  one of their groups, or the service identity (FLO-33-A2);
* a connection without credentials needs no sharing: targets of the catalog
  work with the exchanged token of the step.

The answer is ``connection_withdrawn`` (a run waits before the step; with
``final`` set, sharing again cannot help and the step fails), or
``upstream_unavailable`` (the registry did not answer; nothing falls back to
Flow's own store, PLT-53-A3), or ``connection`` (the registry refused for
another reason), or empty.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any, Protocol

from papaia_flow_services.secret_store import (
    ConnectionWithdrawnError,
    RegistryLink,
    SecretError,
    SecretUnavailableError,
)

WITHDRAWN = "connection_withdrawn"
UNAVAILABLE = "upstream_unavailable"
# The class of a step whose connection the registry refused for a reason that
# is neither of the two (SE-16 rule 7, ``FLOW-STEP-CONNECTION``).
REFUSED = "connection"
WITHDRAWN_CODE = "FLOW-CONNECTION-WITHDRAWN"
UNAVAILABLE_CODE = "FLOW-UPSTREAM-UNAVAILABLE"
# Catalogue code per class of a step refused at the claim.
CODES = {WITHDRAWN: WITHDRAWN_CODE, UNAVAILABLE: UNAVAILABLE_CODE}


class NamedSecrets(Protocol):
    async def names(self, connection: str) -> list[dict[str, Any]]: ...


@dataclass(frozen=True)
class Verdict:
    """``reason`` empty when the credentials may be used; ``secrets`` whether
    the connection holds credentials (a reference is issued for them), None
    when that was not asked; ``final`` when sharing again cannot change the
    answer (a registry account named for another identity)."""

    reason: str
    secrets: bool | None
    final: bool = False


class ConnectionUseRule(Protocol):
    async def verdict(self, connection: str, kind: str | None, subject: str | None) -> Verdict: ...


@dataclass
class ConnectionUse:
    secrets: NamedSecrets
    links: Callable[[str], Awaitable[RegistryLink | None]]
    # Whether a right of use of the connection names (kind, subject) in the
    # environment of this flow-control (UseRights.shared).
    shared: Callable[[str, str, str], Awaitable[bool]]

    async def verdict(self, connection: str, kind: str | None, subject: str | None) -> Verdict:
        try:
            link = await self.links(connection)
        except SecretError:
            return Verdict(WITHDRAWN, secrets=True)
        if link is not None:
            if kind != "person" or subject != link.person:
                return Verdict(WITHDRAWN, secrets=True, final=True)
            return Verdict(await self._registry(connection), secrets=True)
        try:
            held = bool(await self.secrets.names(connection))
        except SecretError:
            # Values that do not hold: the redemption refuses them with its
            # reason, as before (ADR 0108); the sharing is still checked.
            held = True
        if not held:
            return Verdict("", secrets=False)
        if not (kind and subject and await self.shared(connection, kind, subject)):
            return Verdict(WITHDRAWN, secrets=True)
        return Verdict("", secrets=True)

    async def _registry(self, connection: str) -> str:
        """Whether the registry lets Flow use the account now, asked without a
        hand-over: one hand-over per use, at the redemption (PLT-53-A2)."""
        usable = getattr(self.secrets, "usable", None)
        if usable is None:
            # No registry configured: no stored credentials for a linked
            # connection, and no fallback (PLT-53-A3).
            return UNAVAILABLE
        try:
            await usable(connection)
        except ConnectionWithdrawnError:
            return WITHDRAWN
        except SecretUnavailableError:
            return UNAVAILABLE
        except SecretError:
            return REFUSED
        return ""
