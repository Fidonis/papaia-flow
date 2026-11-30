"""Internal targets of signed events (ADR 0120).

The provider ``http`` refuses every name and address inside the
installation. One exemption exists, and it is narrow: a notification channel
that a second person approved with an internal target. The address is then a
whole one - scheme, host, port and path - in the one spelling
:func:`canonical` gives, and three places must agree on it:

* the approval of the channel in flow-control (the second person names it),
* the call flow-control hands to the worker for a delivery of that channel,
* the settings of the provider process (``FLOW_HTTP_INTERNAL_TARGETS``),
  which the operator of the deployment writes.

Nothing a workflow or a connection carries can name such a target.

Clear text (``http``) is possible under the security profile ``standard``
when the approved address says so; under ``kritis`` only ``https`` checked
against the CA of the platform (``FLOW_HTTP_INTERNAL_CA``).
"""

from __future__ import annotations

import ipaddress
import re
import ssl
from collections.abc import Mapping
from dataclasses import dataclass
from urllib.parse import urlsplit

SCHEMES = {"https": 443, "http": 80}
URL_MAX = 500
TARGETS_ENV = "FLOW_HTTP_INTERNAL_TARGETS"
CA_ENV = "FLOW_HTTP_INTERNAL_CA"
PROFILE_ENV = "FLOW_SECURITY_PROFILE"
KRITIS = "kritis"
_HOST = re.compile(r"[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?(\.[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?)*")
_PATH = re.compile(r"(/[A-Za-z0-9._~-]*)+")
# The process itself and what answers on every host are never a target.
_OWN = ("localhost", "localhost.localdomain")


def _host(host: str) -> str:
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        if not _HOST.fullmatch(host) or len(host) > 253 or host in _OWN:  # noqa: PLR2004
            raise ValueError("host is no name of a service") from None
        return host
    if address.version != 4 or address.is_loopback or address.is_link_local:  # noqa: PLR2004
        raise ValueError("address is none of a service")
    if address.is_unspecified or address.is_multicast or address.is_reserved:
        raise ValueError("address is none of a service")
    return str(address)


def canonical(url: object) -> str:
    """The one spelling of an internal target: ``scheme://host:port/path``
    with the port always written. ``ValueError`` for anything else."""
    if not isinstance(url, str) or not url or len(url) > URL_MAX or url != url.strip():
        raise ValueError("an internal target is one address")
    try:
        parts = urlsplit(url)
        port = parts.port
    except ValueError:
        raise ValueError("an internal target is one address") from None
    if parts.scheme not in SCHEMES:
        raise ValueError("an internal target is https or http")
    if "@" in parts.netloc or parts.query or parts.fragment or "?" in url or "#" in url:
        raise ValueError("an internal target has no user, query or fragment")
    host = _host((parts.hostname or "").lower())
    if port is None:
        port = SCHEMES[parts.scheme]
    if not 0 < port < 65536:  # noqa: PLR2004
        raise ValueError("port out of range")
    path = parts.path or "/"
    if not _PATH.fullmatch(path) or any(s in (".", "..") for s in path.split("/")):
        raise ValueError("path of plain segments only")
    return f"{parts.scheme}://{host}:{port}{path}"


def is_clear_text(url: str) -> bool:
    return url.startswith("http://")


@dataclass(frozen=True)
class InternalTargets:
    """What the provider process may reach inside the installation."""

    targets: frozenset[str]
    # Profile kritis: https only, checked against the CA of the platform.
    strict: bool = False
    ca: str | None = None

    @classmethod
    def from_env(cls, env: Mapping[str, str]) -> InternalTargets | None:
        names = [t.strip() for t in env.get(TARGETS_ENV, "").split(",") if t.strip()]
        if not names:
            return None
        try:
            targets = frozenset(canonical(name) for name in names)
        except ValueError as exc:
            raise ValueError(f"{TARGETS_ENV}: {exc}") from exc
        strict = env.get(PROFILE_ENV, "").strip() == KRITIS
        ca = env.get(CA_ENV, "").strip() or None
        if strict and any(is_clear_text(t) for t in targets):
            raise ValueError(f"{TARGETS_ENV}: the profile kritis refuses http")
        if strict and ca is None:
            raise ValueError(f"the profile kritis needs {CA_ENV} for internal targets")
        return cls(targets, strict=strict, ca=ca)

    def allowed(self, named: object) -> str | None:
        """The address when it is listed, in its one spelling, and admitted
        by the profile; None otherwise."""
        try:
            if canonical(named) != named:
                return None
        except ValueError:
            return None
        target = str(named)
        if target not in self.targets or (self.strict and is_clear_text(target)):
            return None
        return target

    def verify(self) -> ssl.SSLContext | bool:
        """How the certificate of an ``https`` target is checked: against
        the CA of the platform when one is named, else the trust store."""
        if self.ca is None:
            return True
        return ssl.create_default_context(cafile=self.ca)
