"""Endpoints of the issuer from its discovery document (OpenID Connect
Discovery 1.0; ADR 0109).

An explicit setting always wins: ``FLOW_IDP_TOKEN_URL`` and
``FLOW_OIDC_JWKS_URL``. Only a setting that is missing is read from
``<issuer>/.well-known/openid-configuration`` (or ``FLOW_OIDC_DISCOVERY_URL``
when the issuer is reached under another address inside the installation).
The add-on and the dev stack set both, so they never discover.

The document must name exactly the configured issuer (section 4.3 of the
specification), and an ``https`` issuer must not point to ``http``
endpoints. A document that does not fit refuses the start (fail closed);
nothing falls back to a path of one IdP product.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit

import httpx

WELL_KNOWN = "/.well-known/openid-configuration"
TIMEOUT_S = 10.0
# Settings this module can fill, and the field of the document for each.
FIELDS = {"FLOW_IDP_TOKEN_URL": "token_endpoint", "FLOW_OIDC_JWKS_URL": "jwks_uri"}
# Settings only the console's sign-in asks for (FL-12, ADR 0147); never resolved
# unless named. A document without ``end_session_endpoint`` leaves the logout
# setting empty: signing out then ends the console session only.
CONSOLE_FIELDS = {
    "FLOW_CONSOLE_AUTHORIZE_URL": "authorization_endpoint",
    "FLOW_CONSOLE_LOGOUT_URL": "end_session_endpoint",
}
CONSOLE_NAMES = (*FIELDS, *CONSOLE_FIELDS)
_OPTIONAL = frozenset({"end_session_endpoint"})


class DiscoveryError(Exception):
    """The discovery document is missing, unreachable or does not fit."""


@dataclass(frozen=True)
class IssuerMetadata:
    issuer: str
    token_endpoint: str
    jwks_uri: str
    authorization_endpoint: str = ""
    end_session_endpoint: str = ""
    # For ``flow login`` alone (RFC 8628); not every identity provider has it.
    device_authorization_endpoint: str = ""
    # For ``flow logout`` alone (RFC 7009).
    revocation_endpoint: str = ""


def discovery_url(issuer: str, override: str | None = None) -> str:
    return override or issuer.rstrip("/") + WELL_KNOWN


def _endpoint(doc: Mapping[str, Any], name: str, secure: bool) -> str:
    value = doc.get(name)
    if not isinstance(value, str):
        raise DiscoveryError(f"discovery document without {name}")
    scheme = urlsplit(value).scheme
    if scheme not in {"https", "http"} or not urlsplit(value).netloc:
        raise DiscoveryError(f"{name} is not an http(s) address")
    if secure and scheme != "https":
        raise DiscoveryError(f"{name} leaves https of the issuer")
    return value


def parse_metadata(issuer: str, doc: Any) -> IssuerMetadata:
    if not isinstance(doc, dict):
        raise DiscoveryError("discovery document is not an object")
    if doc.get("issuer") != issuer:
        raise DiscoveryError("discovery document names another issuer")
    secure = urlsplit(issuer).scheme == "https"
    # Read only when present; checked when a setting asks for it (resolve_endpoints).
    optional = (
        *CONSOLE_FIELDS.values(),
        "device_authorization_endpoint",
        "revocation_endpoint",
    )
    extra = {name: _endpoint(doc, name, secure) for name in optional if name in doc}
    return IssuerMetadata(
        issuer,
        _endpoint(doc, "token_endpoint", secure),
        _endpoint(doc, "jwks_uri", secure),
        **extra,
    )


def _answer(issuer: str, answer: httpx.Response) -> IssuerMetadata:
    if answer.status_code != httpx.codes.OK:
        raise DiscoveryError(f"discovery answered {answer.status_code}")
    try:
        doc = answer.json()
    except ValueError as exc:
        raise DiscoveryError("discovery document is not JSON") from exc
    return parse_metadata(issuer, doc)


def discover(http: httpx.Client, issuer: str, url: str | None = None) -> IssuerMetadata:
    try:
        answer = http.get(discovery_url(issuer, url), timeout=TIMEOUT_S)
    except httpx.HTTPError as exc:
        raise DiscoveryError(f"discovery failed: {type(exc).__name__}") from exc
    return _answer(issuer, answer)


async def discover_async(
    http: httpx.AsyncClient, issuer: str, url: str | None = None
) -> IssuerMetadata:
    try:
        answer = await http.get(discovery_url(issuer, url), timeout=TIMEOUT_S)
    except httpx.HTTPError as exc:
        raise DiscoveryError(f"discovery failed: {type(exc).__name__}") from exc
    return _answer(issuer, answer)


async def resolve_endpoints(
    env: Mapping[str, str],
    http: httpx.AsyncClient,
    names: tuple[str, ...] = tuple(FIELDS),
) -> dict[str, str]:
    """A copy of ``env`` with the missing ``names`` filled from discovery;
    unchanged without ``FLOW_OIDC_ISSUER`` or when every name is set."""
    out = dict(env)
    missing = [n for n in names if not out.get(n)]
    if not missing or not out.get("FLOW_OIDC_ISSUER"):
        return out
    meta = await discover_async(http, out["FLOW_OIDC_ISSUER"], out.get("FLOW_OIDC_DISCOVERY_URL"))
    fields = FIELDS | CONSOLE_FIELDS
    for name in missing:
        value = str(getattr(meta, fields[name]))
        if not value and fields[name] not in _OPTIONAL:
            raise DiscoveryError(f"discovery document without {fields[name]}")
        out[name] = value
    return out
