"""Certificates of the suite PKI for internal TLS (contract ``papaia.platform-pki/1``, ADR 0128).

The core (or the operator's own tooling, or an enterprise CA) writes one
directory per service: ``<PAPAIA_PKI_DIR>/papaia-flow/<service>/`` with
``ca.crt``, ``tls.crt``/``tls.key`` (server), ``client.crt``/``client.key``
(client) and ``generation``, raised on every change and written last. Flow
issues none of these and holds no CA key for them; its own CA (ADR 0034)
keeps the identities of providers and workers.

A Flow process sees only its own directory, mounted read-only, and learns its
path from ``FLOW_SUITE_TLS_DIR``; the Compose file sets it only while
``PAPAIA_PKI_DIR`` is set, so without the suite PKI nothing changes. Which
files a service needs it names itself (:meth:`ServiceTls.require`); a missing
or unreadable file stops the start (fail closed).

Rotation: the process watches ``generation`` and, when it changes, drains and
stops; the restart policy starts it again with the new files
(:func:`watch_generation`).
"""

from __future__ import annotations

import asyncio
import logging
import os
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path

log = logging.getLogger("papaia.flow.pki")

ENV = "FLOW_SUITE_TLS_DIR"
FILES = ("ca.crt", "tls.crt", "tls.key", "client.crt", "client.key", "generation")
WATCH_S = 30.0


class SuitePkiError(SystemExit):
    """A file of the suite PKI is missing or unreadable; the start is refused."""


@dataclass(frozen=True)
class ServiceTls:
    directory: Path

    @property
    def ca(self) -> Path:
        return self.directory / "ca.crt"

    @property
    def cert(self) -> Path:
        return self.directory / "tls.crt"

    @property
    def key(self) -> Path:
        return self.directory / "tls.key"

    @property
    def client_cert(self) -> Path:
        return self.directory / "client.crt"

    @property
    def client_key(self) -> Path:
        return self.directory / "client.key"

    def require(self, *names: str) -> ServiceTls:
        """Refuse the start unless every named file is readable."""
        unknown = sorted(set(names) - set(FILES))
        if unknown:
            raise ValueError(f"unknown files of the suite PKI: {unknown}")
        missing = [n for n in names if not os.access(self.directory / n, os.R_OK)]
        if missing:
            raise SuitePkiError(
                f"suite PKI: {', '.join(missing)} missing or unreadable in {self.directory}"
            )
        return self

    def generation(self) -> str | None:
        try:
            return (self.directory / "generation").read_text("ascii").strip()
        except (OSError, UnicodeDecodeError):
            return None


def from_env(env: Mapping[str, str]) -> ServiceTls | None:
    """The service's directory of the suite PKI, or None without it."""
    value = env.get(ENV, "").strip()
    return ServiceTls(Path(value)) if value else None


async def watch_generation(
    tls: ServiceTls, on_change: Callable[[], None], interval_s: float = WATCH_S
) -> None:
    """Call ``on_change`` once when ``generation`` differs from the value at
    start (a new certificate, key or CA was written), then return."""
    first = tls.generation()
    while True:
        await asyncio.sleep(interval_s)
        now = tls.generation()
        if now is not None and now != first:
            log.info("suite PKI generation %s -> %s; restarting for the new files", first, now)
            on_change()
            return


def start_watch(
    env: Mapping[str, str], on_change: Callable[[], None]
) -> asyncio.Task[None] | None:  # pragma: no cover - process wiring
    """The watch of a process, or None without the suite PKI."""
    tls = from_env(env)
    if tls is None:
        return None
    return asyncio.create_task(watch_generation(tls, on_change))
