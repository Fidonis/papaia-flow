"""Check a built console the way flow-api serves it (FLO-01, ADR 0147, ADR 0148).

Runs with the Python of the Flow image (``test_image_console_live.py`` pipes
it into the container) or of the repository::

    uv run --locked python deploy/tests/console_image_check.py apps/console/dist

Without an argument the directory is ``FLOW_CONSOLE_DIR``. A throw-away
client key is made in a temporary directory; nothing is contacted. The check
passes when flow-api accepts the directory at its start, serves the entry
script of the bundle with the console's content policy, and sends a page
without a session to the sign-in, under the same policy.
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
import tempfile
from pathlib import Path

import httpx

from papaia_flow_services import console, pki_cli

ORIGIN = "https://flow.example.com"
ISSUER = "https://idp.example.com/realms/flow"
HTTP_OK, HTTP_FOUND = 200, 302


class CheckError(Exception):
    """The built console does not serve as flow-api needs it."""


def _entry(directory: Path) -> str:
    manifest = json.loads((directory / ".vite" / "manifest.json").read_text("utf-8"))
    entries = [v["file"] for v in manifest.values() if isinstance(v, dict) and v.get("isEntry")]
    if len(entries) != 1 or not entries[0].startswith("assets/"):
        raise CheckError(f"one entry script under assets/ expected, found {entries}")
    return str(entries[0])


async def _answers(config: console.ConsoleConfig, entry: str) -> tuple[httpx.Response, ...]:
    async with httpx.AsyncClient() as http:
        app = console.Console(config, http).app
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url=ORIGIN) as client:
            return (await client.get("/" + entry), await client.get("/workflows"))


def check(directory: Path) -> str:
    """The entry script of ``directory``; CheckError when it does not serve."""
    with tempfile.TemporaryDirectory() as scratch:
        pki_cli.idp_identity(Path(scratch), "flow-console")
        env = {
            "FLOW_CONSOLE_CLIENT_KEY": str(Path(scratch) / "flow-console.pem"),
            "FLOW_CONSOLE_DIR": str(directory),
            "FLOW_CONSOLE_URL": ORIGIN,
            "FLOW_OIDC_ISSUER": ISSUER,
            "FLOW_CONSOLE_AUTHORIZE_URL": ISSUER + "/protocol/openid-connect/auth",
            "FLOW_IDP_TOKEN_URL": ISSUER + "/protocol/openid-connect/token",
            "FLOW_OIDC_JWKS_URL": ISSUER + "/protocol/openid-connect/certs",
        }
        try:
            config = console.config_from_env(env)
        except console.ConsoleConfigError as exc:
            raise CheckError(f"flow-api refuses the directory: {exc}") from exc
        if config is None:
            raise CheckError("no console with a client key")
        entry = _entry(directory)
        script, page = asyncio.run(_answers(config, entry))
    policy = console.content_policy(config)
    if script.status_code != HTTP_OK or "javascript" not in script.headers["content-type"]:
        raise CheckError(f"{entry}: {script.status_code} {script.headers.get('content-type')}")
    if page.status_code != HTTP_FOUND or not page.headers["location"].startswith("/auth/login"):
        raise CheckError(f"/workflows without a session: {page.status_code}")
    for name, answer in ((entry, script), ("/workflows", page)):
        if answer.headers.get("content-security-policy") != policy:
            raise CheckError(f"{name}: not the console's content policy")
        if answer.headers.get("x-content-type-options") != "nosniff":
            raise CheckError(f"{name}: no nosniff")
    return entry


def main(argv: list[str]) -> int:
    directory = Path(argv[1] if len(argv) > 1 else os.environ.get("FLOW_CONSOLE_DIR", ""))
    if not str(directory) or not directory.is_dir():
        print("console check: no directory (argument or FLOW_CONSOLE_DIR)", file=sys.stderr)
        return 2
    try:
        entry = check(directory)
    except CheckError as exc:
        print(f"console check failed: {exc}", file=sys.stderr)
        return 1
    print(f"console ok: {entry}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
