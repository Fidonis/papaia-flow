"""``flow git export|import``: signed bundles in a directory under Git (ADR 0190).

Git is a transport. ``export`` writes, for every active workflow the person
may export, the bundle exactly as the API signed it
(``<folder>/<name>.bundle.json``) and its definition beside it for reading
(``<folder>/<name>.yaml``). ``import`` sends every bundle to ``POST
/imports``, which makes drafts only and checks signature and publisher. A
definition edited in the directory without a new bundle is reported as
differing and not imported. The command uses the person's token; Flow keeps
no Git credentials and opens no connection to a Git server.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
from pathlib import Path
from typing import Any

import httpx

from papaia_flow_services import cli

BUNDLE = ".bundle.json"
_NAME = re.compile(r"^[a-z][a-z0-9-]{0,62}$")
_FOLDER = re.compile(r"^/?[a-z0-9][a-z0-9/_-]{0,200}$")


def _place(root: Path, folder: str, name: str) -> Path:
    """Where the files of a workflow go, never outside ``root``."""
    if not _NAME.match(name) or not _FOLDER.match(folder) or ".." in folder.split("/"):
        raise cli.CliError(cli.FINDINGS, f"refusing the place {folder}/{name}")
    target = (root / folder.strip("/") / name).resolve()
    if root.resolve() not in target.parents:
        raise cli.CliError(cli.FINDINGS, f"refusing the place {folder}/{name}")
    return target


def root_definition(bundle_text: str) -> str:
    """The definition of the workflow itself in a bundle."""
    try:
        document = json.loads(bundle_text)
        definitions = document["content"]["definitions"]
        return str(next(d for d in definitions if d["role"] == "root")["definition"])
    except (ValueError, KeyError, TypeError, StopIteration) as exc:
        raise ValueError("not a bundle") from exc


def _write(path: Path, data: bytes) -> bool:
    """Write ``data`` unless the file holds it already; True when written."""
    if path.exists() and path.read_bytes() == data:
        return False
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return True


def _bundle(client: cli.Client, name: str) -> tuple[bytes | None, str]:
    """The bytes of the bundle of the active version, or the refusal."""
    try:
        answer = client.http.request(
            "GET", f"/api/v1/workflows/{name}/bundle", headers={"Accept-Language": client.lang}
        )
    except httpx.HTTPError as exc:
        raise cli.CliError(cli.UNREACHABLE, f"API not reachable: {type(exc).__name__}") from exc
    if answer.status_code == 200:  # noqa: PLR2004
        return answer.content, ""
    try:
        code = str(answer.json().get("code", answer.status_code))
    except ValueError:
        code = str(answer.status_code)
    return None, code


def cmd_export(args: argparse.Namespace, ctx: cli.Context) -> int:
    root = Path(args.directory)
    client = ctx.client()
    listed = client.call("GET", "/workflows").get("workflows", [])
    wanted = set(args.workflow or [])
    status = cli.OK
    for row in sorted(listed, key=lambda r: str(r.get("workflow"))):
        name, folder = str(row.get("workflow", "")), str(row.get("folder", ""))
        if row.get("state") != "active" or (wanted and name not in wanted):
            continue
        place = _place(root, folder, name)
        data, refused = _bundle(client, name)
        if data is None:
            ctx.out.write(f"refused   {name} {refused}\n")
            status = cli.FINDINGS
            continue
        wrote = _write(place.with_name(name + BUNDLE), data)
        definition = root_definition(data.decode("utf-8")).encode("utf-8")
        wrote = _write(place.with_name(name + ".yaml"), definition) or wrote
        ctx.out.write(f"{'written' if wrote else 'unchanged'} {folder.strip('/')}/{name}\n")
    return status


def cmd_import(args: argparse.Namespace, ctx: cli.Context) -> int:
    root = Path(args.directory)
    client = ctx.client()
    status = cli.OK
    for path in sorted(root.rglob("*" + BUNDLE)):
        text = path.read_text(encoding="utf-8")
        shown = path.relative_to(root).as_posix()
        try:
            definition = root_definition(text)
        except ValueError:
            ctx.out.write(f"invalid   {shown}\n")
            status = cli.FINDINGS
            continue
        beside = path.with_name(path.name[: -len(BUNDLE)] + ".yaml")
        if beside.exists() and beside.read_text(encoding="utf-8") != definition:
            # Only the bundle is signed: an edit of the YAML alone is not taken.
            ctx.out.write(f"differs   {shown}\n")
            status = cli.FINDINGS
            continue
        key = "import-" + hashlib.sha256(text.encode()).hexdigest()
        body: dict[str, Any] = {"bundle": text, "accept_untrusted": bool(args.accept_untrusted)}
        try:
            result = client.call("POST", "/imports", body, key=key)
        except cli.CliError as exc:
            ctx.out.write(f"refused   {shown}\n")
            ctx.err.write(str(exc) + "\n")
            status = cli.FINDINGS
            continue
        ready = "ready" if result.get("ready") else "missing something"
        ctx.out.write(f"imported  {shown} {result.get('version', '')} {ready}\n")
    return status


def register(top: Any) -> None:
    gi = top.add_parser("git", help="signed bundles in a directory under Git").add_subparsers(
        dest="action", required=True
    )
    ex = cli._sub(
        gi, "export", cmd_export, "write the bundles and definitions of the active workflows"
    )
    ex.add_argument("directory")
    ex.add_argument("--workflow", action="append", help="only this workflow; repeatable")
    im = cli._sub(gi, "import", cmd_import, "import every bundle of the directory as drafts")
    im.add_argument("directory")
    im.add_argument(
        "--accept-untrusted",
        action="store_true",
        help="take bundles without a trusted signature (administrator who owns the folder)",
    )
