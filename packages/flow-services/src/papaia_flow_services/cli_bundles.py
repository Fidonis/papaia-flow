"""Commands of ``flow`` for versions, bundles and publisher keys (ADR 0114).

``flow workflow history|bundle|import|clone`` and ``flow publisher ...``;
registered by :func:`register` from :mod:`papaia_flow_services.cli`.
"""

from __future__ import annotations

import argparse
import hashlib
import re
from pathlib import Path
from typing import Any

import httpx

from papaia_flow_services import cli

_VERSION = re.compile(r"^[0-9]+\.[0-9]+$")


def rollback_body(args: argparse.Namespace) -> dict[str, str]:
    """A rollback target is a deployment digest or a version ``major.minor``."""
    target = str(args.deployment_digest)
    return {"version": target} if _VERSION.match(target) else {"deployment_digest": target}


def cmd_bundle(args: argparse.Namespace, ctx: cli.Context) -> int:
    """Write the bundle exactly as the API sent it: its bytes are what is signed."""
    client = ctx.client()
    params = {"version": args.version} if args.version else {}
    if args.include_persons:
        params["include_persons"] = "true"
    try:
        answer = client.http.request(
            "GET",
            f"/api/v1/workflows/{args.name}/bundle",
            headers={"Accept-Language": client.lang},
            params=params,
        )
    except httpx.HTTPError as exc:
        raise cli.CliError(cli.UNREACHABLE, f"API not reachable: {type(exc).__name__}") from exc
    if answer.status_code >= 400:  # noqa: PLR2004
        try:
            problem = answer.json()
        except ValueError:
            problem = {}
        raise cli.CliError(cli.FINDINGS, cli.render_problem(problem, client.lang))
    if args.output:
        try:
            Path(args.output).write_bytes(answer.content)
        except OSError as exc:
            raise cli.CliError(cli.USAGE, f"cannot write {args.output}: {exc.strerror}") from exc
        ctx.err.write(f"bundle {answer.headers.get('x-flow-bundle-digest', '')}\n")
    else:
        ctx.out.write(answer.content.decode("utf-8") + "\n")
    return cli.OK


def cmd_import(args: argparse.Namespace, ctx: cli.Context) -> int:
    text = cli._read(args.file)
    # The same file is the same import: a repeated command has no second effect.
    key = args.idempotency_key or "import-" + hashlib.sha256(text.encode()).hexdigest()
    body: dict[str, Any] = {"bundle": text, "accept_untrusted": bool(args.accept_untrusted)}
    cli._dump(ctx.client().call("POST", "/imports", body, key=key), ctx.out)
    return cli.OK


def _clone_body(args: argparse.Namespace) -> dict[str, Any]:
    body = {"new_name": args.new_name, "folder": args.folder, "version": args.version}
    return {k: v for k, v in body.items() if v is not None}


def _decision(decision: str) -> Any:
    return cli._api(
        "POST",
        lambda a: f"/bundle-publishers/{a.key_id}/decision",
        lambda a: {"decision": decision, "reason": a.reason},
        writes=True,
    )


def register(top: Any, wf: Any) -> None:
    """Add the commands to the parser: ``wf`` is the group ``flow workflow``."""
    hi = cli._sub(
        wf,
        "history",
        cli._api("GET", lambda a: f"/workflows/{a.name}/versions"),
        "versions of a workflow with change notes and the generated changelog",
    )
    hi.add_argument("name")
    bu = cli._sub(wf, "bundle", cmd_bundle, "signed bundle of a workflow (format 2) as a file")
    bu.add_argument("name")
    bu.add_argument("--version", help="major.minor; default: the active one")
    bu.add_argument("--output", "-o", help="file to write; default: standard output")
    bu.add_argument(
        "--include-persons",
        action="store_true",
        help="export a definition that names persons itself; marked in the bundle and recorded",
    )
    im = cli._sub(wf, "import", cmd_import, "import a bundle as drafts, with a report")
    im.add_argument("file", help="file written by 'flow workflow bundle'")
    im.add_argument(
        "--accept-untrusted",
        action="store_true",
        help="take a bundle without a trusted signature (administrator who owns the folder)",
    )
    cli._writes(im)
    cl = cli._sub(
        wf,
        "clone",
        cli._api("POST", lambda a: f"/workflows/{a.name}/clone", _clone_body, writes=True),
        "copy a workflow under a new name as a draft",
    )
    cl.add_argument("name")
    cl.add_argument("new_name")
    cl.add_argument("--folder")
    cl.add_argument("--version", help="major.minor; default: the active one")
    cli._writes(cl)

    pb = top.add_parser("publisher", help="keys of bundle publishers").add_subparsers(
        dest="action", required=True
    )
    cli._sub(
        pb,
        "key",
        cli._api("GET", lambda a: "/export-key"),
        "public key this installation signs its bundles with",
    )
    cli._sub(
        pb, "list", cli._api("GET", lambda a: "/bundle-publishers"), "publisher keys and state"
    )
    pr = cli._sub(
        pb,
        "propose",
        cli._api(
            "POST",
            lambda a: "/bundle-publishers",
            lambda a: {"name": a.name, "public_key": a.public_key},
            writes=True,
        ),
        "propose a publisher key; it is trusted once accepted (four eyes: a second person)",
    )
    pr.add_argument("--name", required=True)
    pr.add_argument("--public-key", required=True, help="Ed25519, 32 bytes in base64")
    cli._writes(pr)
    for verb, decision in (("accept", "approve"), ("reject", "reject")):
        de = cli._sub(pb, verb, _decision(decision), f"{verb} a publisher key")
        de.add_argument("key_id")
        de.add_argument("--reason", required=True)
        cli._writes(de)
