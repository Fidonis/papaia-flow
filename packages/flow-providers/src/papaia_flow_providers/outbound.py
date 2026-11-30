"""Outbound HTTP of the shipped providers ``http`` and ``soap`` (SE-33, T-06).

Two layers protect against requests to places a workflow must not reach:

* ``flow-egress`` is the only way out of the provider's network. It lets
  through only the hosts of approved connections, resolves them itself,
  checks every address and pins the connection to the checked one.
* This module is the layer in the application. The target host comes only
  from the connection, never from the step input or an imported document.
  Only ``https`` is allowed, without user info in the URL. Literal addresses
  in loopback, private, link-local (``169.254.169.254`` included), unique
  local and IPv4-mapped ranges are refused, as are names of internal
  services (no dot, or ending in ``.internal``, ``.local``, ``.localhost``).
  Redirects are never followed. Answers are read up to a size limit.

The proxy comes from the environment (``HTTPS_PROXY``), as set for the
provider container in the compose file.
"""

from __future__ import annotations

import ipaddress
from typing import Any
from urllib.parse import SplitResult, urlsplit

import httpx

from papaia_flow_sdk import ActionFailure

ANSWER_MAX_BYTES = 1024 * 1024
INTERNAL_SUFFIXES = (".internal", ".local", ".localhost", ".localdomain", ".home.arpa")
# Headers a step may not set: identity, routing and framing belong to the
# provider and the connection.
FORBIDDEN_HEADERS = frozenset(
    {
        "authorization",
        "cookie",
        "host",
        "content-length",
        "transfer-encoding",
        "connection",
        "proxy-authorization",
        "proxy-connection",
        "forwarded",
        "x-forwarded-for",
        "x-forwarded-host",
    }
)


def _blocked_address(host: str) -> bool:
    try:
        address = ipaddress.ip_address(host.strip("[]"))
    except ValueError:
        return False
    if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped is not None:
        return True
    return not address.is_global or address.is_multicast


def check_base_url(base_url: Any) -> SplitResult:
    """The base URL of a connection, or :class:`ActionFailure` ``forbidden``."""
    if not isinstance(base_url, str) or not base_url:
        raise ActionFailure("invalid_input", "the connection names no base_url")
    parts = urlsplit(base_url)
    if parts.scheme != "https":
        raise ActionFailure("forbidden", "only https targets are allowed")
    if parts.username or parts.password or "@" in parts.netloc:
        raise ActionFailure("forbidden", "user info in the URL is not allowed")
    host = (parts.hostname or "").lower().rstrip(".")
    if not host:
        raise ActionFailure("forbidden", "no host")
    if _blocked_address(host):
        raise ActionFailure("forbidden", "address in a blocked range")
    if not _is_ip(host) and ("." not in host or host.endswith(INTERNAL_SUFFIXES)):
        raise ActionFailure("forbidden", "internal host names are not allowed")
    if parts.query or parts.fragment:
        raise ActionFailure("invalid_input", "base_url carries no query or fragment")
    return parts


def _is_ip(host: str) -> bool:
    try:
        ipaddress.ip_address(host.strip("[]"))
    except ValueError:
        return False
    return True


def join_path(base: SplitResult, path: Any) -> str:
    """``path`` below the base URL; never another host or scheme."""
    if path is None:
        path = ""
    if not isinstance(path, str) or "\x00" in path or "\\" in path:
        raise ActionFailure("invalid_input", "path must be text")
    if "://" in path or path.startswith("//") or "?" in path or "#" in path:
        raise ActionFailure("invalid_input", "path is relative to the connection, without query")
    segments = [s for s in path.split("/") if s]
    if any(s in (".", "..") for s in segments):
        raise ActionFailure("invalid_input", "path leaves the base URL")
    prefix = base.path.rstrip("/")
    tail = "/".join(segments)
    joined = f"{prefix}/{tail}" if tail else (prefix or "/")
    if path.endswith("/") and tail:
        joined += "/"
    return f"{base.scheme}://{base.netloc}{joined}"


def step_headers(headers: Any) -> dict[str, str]:
    if headers is None:
        return {}
    if not isinstance(headers, dict):
        raise ActionFailure("invalid_input", "headers must be an object")
    out: dict[str, str] = {}
    for name, value in headers.items():
        if not isinstance(name, str) or not isinstance(value, str):
            raise ActionFailure("invalid_input", "header names and values are text")
        low = name.lower()
        if low in FORBIDDEN_HEADERS or low.startswith("proxy-") or "\n" in value or "\r" in value:
            raise ActionFailure("invalid_input", f"header {name!r} may not be set by a step")
        out[name] = value
    return out


def credentials(connection: dict[str, Any]) -> tuple[dict[str, str], httpx.Auth | None]:
    """Headers and auth from the connection's secrets (ADR 0053).

    ``auth`` in the connection's config: ``none`` (default), ``bearer``
    (secret ``token``), ``basic`` (secrets ``username``, ``password``) or
    ``header`` (secret ``api_key`` in the header ``header_name``)."""
    config = connection.get("config") or {}
    secrets = connection.get("secrets") or {}
    kind = config.get("auth", "none")
    if kind == "none":
        return {}, None
    try:
        if kind == "bearer":
            return {"Authorization": "Bearer " + str(secrets["token"])}, None
        if kind == "basic":
            return {}, httpx.BasicAuth(str(secrets["username"]), str(secrets["password"]))
        if kind == "header":
            name = str(config["header_name"])
            if name.lower() in FORBIDDEN_HEADERS:
                raise ActionFailure("invalid_input", "header_name is reserved")
            return {name: str(secrets["api_key"])}, None
    except KeyError as exc:
        raise ActionFailure("auth", "the connection carries no secret for its auth") from exc
    raise ActionFailure("invalid_input", f"unknown auth {kind!r}")


def status_class(status: int) -> str | None:
    """Error class of AR-57 for an HTTP status, ``None`` for success."""
    if status < 400:  # noqa: PLR2004
        return None
    table = {
        400: "invalid_input",
        401: "auth",
        403: "forbidden",
        404: "not_found",
        409: "conflict",
        410: "not_found",
        412: "conflict",
        422: "invalid_input",
        429: "rate_limited",
    }
    if status in table:
        return table[status]
    if status >= 500:  # noqa: PLR2004
        return "retryable"
    return "permanent"


async def read_limited(response: httpx.Response, limit: int = ANSWER_MAX_BYTES) -> bytes:
    """The body up to ``limit`` bytes; a longer body is ``permanent``."""
    chunks: list[bytes] = []
    size = 0
    async for chunk in response.aiter_bytes():
        size += len(chunk)
        if size > limit:
            raise ActionFailure("permanent", f"answer larger than {limit} bytes")
        chunks.append(chunk)
    return b"".join(chunks)


def client(timeout_s: float = 30.0, transport: httpx.AsyncBaseTransport | None = None) -> Any:
    """HTTP client of a provider: proxy from the environment, no redirects."""
    return httpx.AsyncClient(
        follow_redirects=False,
        timeout=timeout_s,
        transport=transport,
        trust_env=transport is None,
    )
