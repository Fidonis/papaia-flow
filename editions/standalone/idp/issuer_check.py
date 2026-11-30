"""Checks an external OIDC issuer before the installation changes anything.

``flowctl install --idp=external`` runs this file in one container of the Flow
image, outside the networks of the delivery. It reads the discovery document
of the issuer (OpenID Connect Discovery 1.0) and accepts it only when the
document names exactly this issuer and its token endpoint and keys are served
over https at the address of the issuer: that address is the one target the
installation later opens for the services.

Output, two lines: ``origin=https://host[:port]`` and ``token_exchange=yes``
or ``no`` (the grant of RFC 8693 among ``grant_types_supported``). Exit
status: 0 fits, 2 wrong call, 10 not reachable, 11 no discovery document of
this issuer, 12 endpoints elsewhere or not https. Standard library only;
nothing of an answer is printed.
"""

from __future__ import annotations

import argparse
import json
import ssl
import sys
import urllib.request
from collections.abc import Callable
from typing import Any
from urllib.parse import urlsplit

WELL_KNOWN = "/.well-known/openid-configuration"
TOKEN_EXCHANGE = "urn:ietf:params:oauth:grant-type:token-exchange"  # noqa: S105 - a URN
MAX_ISSUER = 2048
MAX_DOCUMENT = 1 << 20
TIMEOUT_S = 15
USAGE, UNREACHABLE, NOT_THE_ISSUER, ENDPOINTS = 2, 10, 11, 12

Fetch = Callable[[str], bytes]


class IssuerError(Exception):
    """The issuer does not fit; ``code`` is the exit status."""

    def __init__(self, code: int, reason: str) -> None:
        super().__init__(reason)
        self.code = code


def origin_of(url: Any) -> str:
    """``https://host[:port]`` of an https address without user, query or fragment."""
    if not isinstance(url, str) or not url or len(url) > MAX_ISSUER or not url.isascii():
        raise ValueError("not an address")
    parts = urlsplit(url)
    if parts.scheme != "https" or not parts.hostname or parts.query or parts.fragment:
        raise ValueError("not a plain https address")
    if parts.username is not None or parts.password is not None:
        raise ValueError("an address with a user")
    port = parts.port  # raises ValueError when it is no port
    return f"https://{parts.hostname}" + (f":{port}" if port not in (None, 443) else "")


def check(issuer: str, fetch: Fetch) -> tuple[str, bool]:
    """(address of the issuer, token exchange offered) or :class:`IssuerError`."""
    try:
        origin = origin_of(issuer)
    except ValueError as error:
        raise IssuerError(USAGE, f"issuer: {error}") from error
    try:
        raw = fetch(issuer.rstrip("/") + WELL_KNOWN)
    except (OSError, ValueError) as error:
        raise IssuerError(UNREACHABLE, f"discovery failed: {type(error).__name__}") from error
    try:
        document = json.loads(raw)
    except ValueError as error:
        raise IssuerError(NOT_THE_ISSUER, "the answer is no discovery document") from error
    if not isinstance(document, dict) or document.get("issuer") != issuer:
        raise IssuerError(NOT_THE_ISSUER, "the discovery document names another issuer")
    for name in ("token_endpoint", "jwks_uri"):
        try:
            elsewhere = origin_of(document.get(name)) != origin
        except ValueError as error:
            raise IssuerError(ENDPOINTS, f"{name} is no https address") from error
        if elsewhere:
            raise IssuerError(ENDPOINTS, f"{name} is not at the address of the issuer")
    grants = document.get("grant_types_supported", [])
    if not isinstance(grants, list):
        raise IssuerError(NOT_THE_ISSUER, "grant_types_supported is no list")
    return origin, TOKEN_EXCHANGE in grants


def https_fetch(ca_file: str | None) -> Fetch:
    context = ssl.create_default_context(cafile=ca_file)
    # No redirect: the document is served by the issuer itself.
    opener = urllib.request.build_opener(urllib.request.HTTPSHandler(context=context), _Stay())

    def fetch(url: str) -> bytes:
        with opener.open(url, timeout=TIMEOUT_S) as answer:
            body: bytes = answer.read(MAX_DOCUMENT)
            return body

    return fetch


class _Stay(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args: Any, **kwargs: Any) -> None:
        return None


def main(argv: list[str], fetch: Fetch | None = None) -> int:
    parser = argparse.ArgumentParser(prog="issuer_check", allow_abbrev=False)
    parser.add_argument("--issuer", required=True)
    parser.add_argument("--ca")
    args = parser.parse_args(argv)
    try:
        origin, exchange = check(args.issuer, fetch or https_fetch(args.ca))
    except IssuerError as error:
        print(f"issuer check failed: {error}", file=sys.stderr)
        return error.code
    print(f"origin={origin}")
    print(f"token_exchange={'yes' if exchange else 'no'}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
