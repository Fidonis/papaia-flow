"""Addresses in texts that leave Flow (PLT-60 (3), OWASP LLM05; ADR 0159).

A text a notification carries can hold the answer of a model, and a model
can be told by foreign content to write a link or an image whose address
carries data of the run to another host. A mail program or a chat window
makes such an address a link or loads it. So every address in such a text
that does not point to a host of the installation is replaced by a plain
note before the text leaves Flow; the host itself is not repeated, so the
text gives the reader nothing to follow.

An address is anything a mail program, chat window or browser follows or
makes a link of: a scheme with ``//`` (any case, slashes or backslashes),
a protocol-relative ``//host`` or ``\\\\host`` (also with an IP literal host
such as ``[2001:db8::1]``), a ``mailto:`` address, a bare ``www.`` host and a
bare host name with a path, or with a query or fragment that holds something
(``evil.example/c?d=``). A bare host without a path and a plain mail address
stay: they carry nothing of the run unless a reader writes to them, and
removing them would strip ordinary text; so does a file name at the end of a
question ("rechnung.pdf?"). A file name followed by a query or fragment with
content ("bericht.docx#3") is removed: a file ending cannot be told from a
top-level domain (ADR 0159).
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from urllib.parse import urlsplit

_TAIL = r"[^\s<>()\[\]{}\"'`]"
# After ``//`` or ``mailto:`` an IP literal host in brackets (``[2001:db8::1]``)
# is part of the address as well.
_AUTHORITY = rf"(?:\[[^\]\s]*\]|{_TAIL})+"
_ADDRESS = re.compile(
    "(?i)"
    + "|".join(
        (
            rf"(?:\b[a-z][a-z0-9+.-]{{0,31}}:)?[\\/]{{2}}{_AUTHORITY}",  # scheme or //host
            rf"\bmailto:{_AUTHORITY}",
            rf"\bwww\.{_TAIL}+",
            # A bare host with a path, or with a query or fragment that holds
            # something: "rechnung.pdf?" at the end of a question stays.
            rf"\b(?:[a-z0-9](?:[a-z0-9-]{{0,61}}[a-z0-9])?\.)+[a-z]{{2,63}}"
            rf"(?:/{_TAIL}*|[?#]{_TAIL}+)",
        )
    )
)
_HOST = re.compile(r"^[a-z0-9](?:[a-z0-9.-]{0,251}[a-z0-9])?$")
REMOVED = {"de": "[Adresse entfernt]", "en": "[address removed]"}


def own_hosts(*urls: str) -> tuple[str, ...]:
    """The host names of the installation's own base addresses."""
    hosts = []
    for url in urls:
        try:
            host = (urlsplit(url).hostname or "").rstrip(".").lower()
        except ValueError:
            continue
        if host and _HOST.match(host):
            hosts.append(host)
    return tuple(dict.fromkeys(hosts))


def _own(address: str, hosts: Iterable[str]) -> bool:
    text = address.replace("\\", "/")
    if text.lower().startswith("mailto:"):
        return False
    text = text if "//" in text else "//" + text
    try:
        parts = urlsplit(text)
        host = (parts.hostname or "").rstrip(".").lower()
    except ValueError:
        return False
    if parts.scheme and parts.scheme.lower() not in ("http", "https"):
        return False
    if parts.username is not None or parts.password is not None:
        return False
    return bool(host) and any(host == h or host.endswith("." + h) for h in hosts)


def neutralise(text: str, hosts: Iterable[str], removed: str) -> str:
    """``text`` with every address outside ``hosts`` replaced by ``removed``."""
    allowed = tuple(h.lower() for h in hosts if h)
    return _ADDRESS.sub(lambda m: m.group(0) if _own(m.group(0), allowed) else removed, text)
