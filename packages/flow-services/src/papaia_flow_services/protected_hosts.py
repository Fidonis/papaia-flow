"""Protected hosts: source systems Flow never reaches directly (FLO-56-A2, OPS-23-A4; ADR 0131).

The platform keeps one list of protected source systems, for example the
database of the ERP. It wins over every list of Flow: a connection that names
such a host is refused when it is saved, its targets are not published for
flow-egress, and flow-egress refuses the host before every connection, by
name and by the addresses the name resolves to. Flow only reads the file
(``FLOW_PROTECTED_HOSTS``, mounted read-only); the operator maintains it.

The file is a YAML list::

    - name: erp
      hosts: [erp-sql.example.local, 10.20.0.15/32]
      ports: [1433]
      catalog_entry: mssql.erp

``hosts`` are names, addresses or address ranges; a host is protected on
every port (``ports`` describes routes around the exit and is only checked
for its form). Unknown fields, wildcards and malformed entries refuse the
whole list. A configured list that cannot be read or is malformed protects
everything (fail closed) until it is repaired. The file is looked at again
after at most five seconds. Without a configured file nothing is listed (an
installation outside the platform).
"""

from __future__ import annotations

import ipaddress
import os
import re
import time
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

Network = ipaddress.IPv4Network | ipaddress.IPv6Network
Address = ipaddress.IPv4Address | ipaddress.IPv6Address

ENV = "FLOW_PROTECTED_HOSTS"
ERROR_CLASS = "protected_host"
EVENT = "protected_host_denied"
# Entry name reported while the configured list cannot be used.
UNREADABLE = "unreadable-list"
CHECK_S = 5.0
FILE_MAX_BYTES = 256 * 1024
ENTRIES_MAX = 1000
HOSTS_MAX = 200
_FIELDS = frozenset({"name", "hosts", "ports", "catalog_entry"})
_NAME = re.compile(r"^[a-z0-9][a-z0-9._-]{0,62}$")
_HOST = re.compile(r"^[a-z0-9]([a-z0-9.-]{0,251}[a-z0-9])?$")
_CATALOG_ENTRY = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
_PORT_MAX = 65535
_NAT64 = ipaddress.ip_network("64:ff9b::/96")
_TRANSLATED = ipaddress.ip_network("::ffff:0:0:0/96")


class ProtectedHostsError(ValueError):
    """The list is malformed; nothing of it is used."""


def host_name(host: str) -> str:
    """A host name as it is compared: lower case, without the root dot."""
    return host.strip().lower().rstrip(".")


def _address(text: str) -> Address | None:
    try:
        return ipaddress.ip_address(text.strip("[]"))
    except ValueError:
        return None


def _faces(address: Address) -> list[Address]:
    """The address and the IPv4 address it carries, if any (IPv4-mapped,
    IPv4-translated, NAT64, 6to4): each is judged like the address itself."""
    out: list[Address] = [address]
    if isinstance(address, ipaddress.IPv6Address):
        if address.ipv4_mapped is not None:
            out.append(address.ipv4_mapped)
        if address.sixtofour is not None:
            out.append(address.sixtofour)
        if address in _NAT64 or address in _TRANSLATED:
            out.append(ipaddress.IPv4Address(int(address) & 0xFFFFFFFF))
    return out


@dataclass(frozen=True)
class Entry:
    name: str
    names: frozenset[str]
    networks: tuple[Network, ...]
    catalog_entry: str = ""


@dataclass(frozen=True)
class ProtectedHosts:
    entries: tuple[Entry, ...] = ()
    # The configured list cannot be used: every host counts as protected.
    closed: bool = False

    def _of_address(self, address: Address) -> str | None:
        for face in _faces(address):
            for entry in self.entries:
                if any(face.version == net.version and face in net for net in entry.networks):
                    return entry.name
        return None

    def match(self, host: str, addresses: Iterable[str] = ()) -> str | None:
        """Name of the entry that protects ``host`` (a name or an address) or
        one of the ``addresses`` it resolves to; ``None`` when it is free."""
        if self.closed:
            return UNREADABLE
        literal = _address(host)
        if literal is None:
            name = host_name(host)
            for entry in self.entries:
                if name in entry.names:
                    return entry.name
        candidates = ([literal] if literal is not None else []) + [
            a for a in map(_address, addresses) if a is not None
        ]
        for address in candidates:
            found = self._of_address(address)
            if found is not None:
                return found
        return None


def _entry(raw: Any, index: int) -> Entry:
    where = f"entry {index + 1}"
    if not isinstance(raw, dict) or not all(isinstance(k, str) for k in raw):
        raise ProtectedHostsError(f"{where}: a mapping")
    unknown = sorted(set(raw) - _FIELDS)
    if unknown:
        raise ProtectedHostsError(f"{where}: unknown field {unknown[0]!r}")
    name = raw.get("name")
    if not isinstance(name, str) or not _NAME.fullmatch(name):
        raise ProtectedHostsError(f"{where}: name is a short lower-case name")
    hosts = raw.get("hosts")
    if not isinstance(hosts, list) or not hosts or len(hosts) > HOSTS_MAX:
        raise ProtectedHostsError(f"{where}: hosts is a list of 1 to {HOSTS_MAX} hosts")
    names: set[str] = set()
    networks: list[Network] = []
    for host in hosts:
        if not isinstance(host, str):
            raise ProtectedHostsError(f"{where}: a host is text")
        try:
            networks.append(ipaddress.ip_network(host, strict=False))
            continue
        except ValueError:
            pass
        lowered = host_name(host)
        if "/" in host or not _HOST.fullmatch(lowered):
            raise ProtectedHostsError(f"{where}: {host!r} is no name, address or range")
        names.add(lowered)
    ports = raw.get("ports", [])
    if not isinstance(ports, list) or not all(
        isinstance(p, int) and not isinstance(p, bool) and 0 < p <= _PORT_MAX for p in ports
    ):
        raise ProtectedHostsError(f"{where}: ports is a list of port numbers")
    catalog_entry = raw.get("catalog_entry", "")
    if not isinstance(catalog_entry, str) or (
        catalog_entry and not _CATALOG_ENTRY.fullmatch(catalog_entry)
    ):
        raise ProtectedHostsError(f"{where}: catalog_entry is a short name")
    return Entry(name, frozenset(names), tuple(networks), catalog_entry)


def parse(text: str) -> ProtectedHosts:
    """The validated list; :class:`ProtectedHostsError` for anything else."""
    if len(text.encode()) > FILE_MAX_BYTES:
        raise ProtectedHostsError("the list is too large")
    try:
        data = yaml.safe_load(text)
    except yaml.YAMLError as exc:
        raise ProtectedHostsError("no YAML") from exc
    if data is None:
        return ProtectedHosts()
    if not isinstance(data, list) or len(data) > ENTRIES_MAX:
        raise ProtectedHostsError(f"a list of at most {ENTRIES_MAX} entries")
    entries = tuple(_entry(raw, i) for i, raw in enumerate(data))
    if len({e.name for e in entries}) != len(entries):
        raise ProtectedHostsError("a name is used twice")
    return ProtectedHosts(entries)


class ProtectedHostsFile:
    """The list from its file, read again when the file changed."""

    def __init__(self, path: Path | None, check_s: float = CHECK_S) -> None:
        self.path = path
        self.check_s = check_s
        self._hosts = ProtectedHosts(closed=path is not None)
        self._stamp: tuple[int, int] | None = None
        self._checked = -float("inf")

    def current(self, now: float | None = None) -> ProtectedHosts:
        if self.path is None:
            return self._hosts
        now = time.monotonic() if now is None else now
        if now - self._checked >= self.check_s:
            self._checked = now
            self._reload(self.path)
        return self._hosts

    def _reload(self, path: Path) -> None:
        try:
            stat = os.stat(path)
            stamp = (stat.st_mtime_ns, stat.st_size)
            if stamp == self._stamp:
                return
            if stat.st_size > FILE_MAX_BYTES:
                raise ProtectedHostsError("the list is too large")
            hosts = parse(path.read_text("utf-8"))
        except (OSError, UnicodeDecodeError, ProtectedHostsError):
            self._hosts, self._stamp = ProtectedHosts(closed=True), None
            return
        self._hosts, self._stamp = hosts, stamp


def from_env(env: Mapping[str, str]) -> ProtectedHostsFile:
    """The list named by ``FLOW_PROTECTED_HOSTS``; empty: nothing is listed."""
    value = env.get(ENV, "").strip()
    return ProtectedHostsFile(Path(value) if value else None)
