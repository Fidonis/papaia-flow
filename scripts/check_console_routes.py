"""The console's browser tests ask for routes the product has.

The browser tests run against stand-ins of flow-api (``apps/console/e2e``),
and the delivery tests (``apps/console/e2e-delivery``) against a real
installation. A path that only a stand-in serves keeps the browser tests
green while the delivery tests fail against every installation. This check
collects every ``/api/v1/...`` and ``/auth/...`` path

* written as a string literal in a spec (``e2e/**/*.spec.ts``,
  ``e2e-delivery/*.spec.ts``), and
* served by the route tables of the stand-ins (``e2e/server.py``,
  ``e2e/design_serve.py``),

and names each one that matches no route of flow-api: its published API
description (``openapi()``, with path parameters), its own description
route, the console's ``/auth/...`` routes and the callback of the grant page.
Routes that exist in the stand-ins on purpose are listed in ``STAND_IN_ONLY``
with their reason.
"""

from __future__ import annotations

import asyncio
import importlib
import re
import sys
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import httpx
from cryptography.hazmat.primitives.asymmetric import ec
from starlette.routing import Route

from papaia_flow_services import api, delegation_page
from papaia_flow_services.console import Console, ConsoleConfig

CONSOLE = Path("apps/console")
SPECS = ("e2e/**/*.spec.ts", "e2e-delivery/*.spec.ts")
# A string literal of a spec, and the path it starts with: after an origin, an
# interpolated origin (`${CONSOLE}`) or a glob, up to a query or a fragment.
_LITERAL = re.compile(r"""(["'`])(?P<body>(?:(?!\1)[^\\\n]|\\.)*)\1""")
_PATH = re.compile(
    r"(?:[a-z][a-z0-9+.-]*://[^/\s]+|\$\{[^}]*\}|\*\*)?"
    r"(?P<path>(?:/api/v1|/auth)(?:/[^\s?#]*)?)(?:[?#]|$)"
)
_INTERPOLATION = re.compile(r"\$\{[^}]*\}")
_PARAMETER = re.compile(r"\{([a-zA-Z_][a-zA-Z0-9_]*)(?::([a-z]+))?\}")
# A segment that stands for any value of a path parameter.
_ANY = "x"
# No request leaves: the route tables are read, never served.
_IDP = "https://idp.invalid"

# Routes only the stand-ins serve, on purpose; each with its reason.
STAND_IN_ONLY: dict[str, str] = {
    "/api/v1/test/archive": "the writes the stand-in target counted, for the run view test",
    "/api/v1/test/paperless": "what the stand-in document service saw, for the test run test",
}


def _pattern(template: str) -> re.Pattern[str]:
    """A route template as a pattern: ``{name}`` is one segment, ``{name:path}`` the rest."""
    out, end = [], 0
    for found in _PARAMETER.finditer(template):
        out.append(re.escape(template[end : found.start()]))
        out.append(".+" if found.group(2) == "path" else "[^/]+")
        end = found.end()
    out.append(re.escape(template[end:]))
    return re.compile("".join(out))


def _console_routes() -> list[str]:
    """The console's own routes under ``/auth/``, without its catch-all."""
    config = ConsoleConfig(
        url="https://flow.invalid",
        issuer=_IDP + "/realms/flow",
        authorize_url=_IDP + "/authorize",
        token_url=_IDP + "/token",
        jwks_url=_IDP + "/jwks",
        key=ec.generate_private_key(ec.SECP256R1()),
        kid="routes",
    )
    with _idle_client() as http:
        console = Console(config, http)
    return [
        path
        for path in _route_paths(console.app.app)
        if path.startswith("/auth/") and not path.endswith(":path}")
    ]


def product_routes() -> list[str]:
    """Every ``/api/v1/...`` and ``/auth/...`` route of flow-api, as templates."""
    described = list(api.openapi()["paths"])
    return sorted(
        {
            *described,
            api.PREFIX + "/openapi.json",
            delegation_page.CALLBACK_PATH,
            *_console_routes(),
        }
    )


def spec_paths(console: Path) -> Iterator[tuple[str, str]]:
    """``(file, path)`` for each path literal in the specs below ``console``."""
    files = sorted({f for glob in SPECS for f in console.glob(glob)})
    for spec in files:
        text = spec.read_text(encoding="utf-8")
        for literal in _LITERAL.finditer(text):
            found = _PATH.match(literal.group("body"))
            if found is not None:
                path = _INTERPOLATION.sub(_ANY, found.group("path"))
                yield str(spec.relative_to(console)), path


@contextmanager
def _idle_client() -> Iterator[httpx.AsyncClient]:
    """A client the route tables are built with; it never sends a request."""
    http = httpx.AsyncClient()
    try:
        yield http
    finally:
        asyncio.run(http.aclose())


@contextmanager
def _e2e_on_path(console: Path) -> Iterator[None]:
    e2e = str((console / "e2e").resolve())
    sys.path.insert(0, e2e)
    try:
        yield
    finally:
        sys.path.remove(e2e)


def _route_paths(app: Any) -> list[str]:
    return [route.path for route in app.routes if isinstance(route, Route)]


def stand_in_paths(console: Path) -> list[tuple[str, str]]:
    """``(file, path)`` for each route the stand-in APIs serve."""
    with _e2e_on_path(console):
        server = importlib.import_module("server")
        design = importlib.import_module("design_serve")
    with _idle_client() as http:
        verifier = server.OidcVerifier(_IDP, "flow", server.Jwks(_IDP + "/jwks", http))
        trials = server.TrialStack(http, _IDP, _IDP)
        # Building the routes starts no evaluator: that happens per test run.
        served = [("e2e/server.py", p) for p in _route_paths(server.stand_in_api(verifier, trials))]
        for data in design.DATA:
            app = design.stand_in_api(verifier, data)
            served += [("e2e/design_serve.py", p) for p in _route_paths(app)]
    return served


def unknown(requested: Iterable[tuple[str, str]], routes: Iterable[str]) -> list[str]:
    """``file: path`` for every requested path that matches no route."""
    patterns = [_pattern(r) for r in routes]
    found: list[str] = []
    for source, path in requested:
        concrete = _PARAMETER.sub(_ANY, path)
        if concrete in STAND_IN_ONLY or any(p.fullmatch(concrete) for p in patterns):
            continue
        line = f"{source}: {path} is no route of flow-api"
        if line not in found:
            found.append(line)
    return found


def check(root: Path) -> list[str]:
    """The findings for the console below ``root``; empty when every path exists."""
    console = root / CONSOLE
    requested = [*spec_paths(console), *stand_in_paths(console)]
    return unknown(requested, product_routes())
