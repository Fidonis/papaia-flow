"""``flow link ...`` and ``flow catalogue`` (ADR 0115): the links of add-ons
and the catalogue of usable types, over the API like every other command."""

from __future__ import annotations

import argparse
import sys
from typing import Any

from papaia_flow_services import cli, cli_words


def cmd_show(args: argparse.Namespace, ctx: cli.Context) -> int:
    found = ctx.client().call("GET", f"/links/{args.addon}")
    if args.declaration:
        # What the link bridge of the add-on is started with.
        found = {
            "addon": found["addon"],
            "version": found["approved_version"],
            "declaration": found["approved_declaration"],
        }
        cli._dump(found, ctx.out)  # noqa: SLF001 - for the bridge, always JSON
    else:
        cli.answer(found, ctx, cli_words.link)
    return cli.OK


def cmd_secret(args: argparse.Namespace, ctx: cli.Context) -> int:
    """The value never comes from the command line (shell history, process list)."""
    value = cli._read(args.from_file) if args.from_file else sys.stdin.read()  # noqa: SLF001
    body = {"value": value.strip()}
    key = cli._key(args, ctx.err)  # noqa: SLF001
    cli._dump(ctx.client().call("POST", f"/links/{args.addon}/secret", body, key=key), ctx.out)  # noqa: SLF001
    return cli.OK


def cmd_approve(args: argparse.Namespace, ctx: cli.Context) -> int:
    """A decision on a proposal (by a second person while four eyes are on),
    or with ``--at-install`` the approval of the installing administrator
    (ADR 0122): the answer says whether it
    was approved or stays a proposal, and why. ``--function`` releases
    those functions only (ADR 0174); the others stay proposals."""
    if args.function and args.at_install:
        raise cli.CliError(cli.USAGE, "--function releases on a decision, not at install")
    body: dict[str, Any]
    if not args.at_install:
        path, body = f"/links/{args.addon}/decision", {"decision": "approve"}
        if args.function:
            body["functions"] = sorted(set(args.function))
    elif not args.addon_version:
        raise cli.CliError(cli.USAGE, "--at-install needs --addon-version")
    else:
        path, body = f"/links/{args.addon}/install-approval", {"addon_version": args.addon_version}
    body |= {"reason": args.reason, "declaration_digest": args.digest}
    key = cli._key(args, ctx.err)  # noqa: SLF001
    client = ctx.client()
    ctx.tell_person()
    cli.answer(client.call("POST", path, body, key=key), ctx, cli_words.link_decided)
    return cli.OK


def cmd_catalogue(args: argparse.Namespace, ctx: cli.Context) -> int:
    found = ctx.client().call("GET", "/catalogue")
    entries = [
        e
        for e in found["entries"]
        if (not args.origin or e["origin"] == args.origin)
        and (not args.kind or e["kind"] == args.kind)
    ]
    cli._dump({"entries": entries}, ctx.out)  # noqa: SLF001
    return cli.OK


def register(top: Any) -> Any:
    """Add the commands; returns the group ``link`` for further commands."""
    sub, api, writes = cli._sub, cli._api, cli._writes  # noqa: SLF001 - one command table
    lk = top.add_parser("link", help="links of add-ons").add_subparsers(
        dest="action", required=True
    )
    sub(
        lk,
        "list",
        api("GET", lambda a: "/links", words=cli_words.links),
        "list the links of add-ons",
    )
    show = sub(lk, "show", cmd_show, "one link: proposal, what is in force, affected workflows")
    show.add_argument("addon")
    show.add_argument(
        "--declaration", action="store_true", help="only the approved declaration (for the bridge)"
    )
    for verb in ("approve", "reject"):
        decide = sub(
            lk,
            verb,
            api(
                "POST",
                lambda a: f"/links/{a.addon}/decision",
                lambda a: {
                    "decision": a.action,
                    "reason": a.reason,
                    "declaration_digest": a.digest,
                },
                writes=True,
                words=cli_words.link_decided,
            ),
            f"{verb} the declaration of an add-on (a second person while four eyes are on)",
        )
        decide.add_argument("addon")
        decide.add_argument(
            "--digest",
            required=True,
            help="decision_digest of the declaration as `flow link show` printed it",
        )
        decide.add_argument("--reason", required=True)
        writes(decide)
        if verb == "approve":
            decide.set_defaults(func=cmd_approve)
            decide.add_argument(
                "--at-install",
                action="store_true",
                help="as the administrator who installs the add-on, where the policy allows it",
            )
            decide.add_argument(
                "--addon-version", help="with --at-install: the version of the add-on installed"
            )
            decide.add_argument(
                "--function",
                action="append",
                metavar="NAME",
                help="release this function only (repeatable); the others stay proposals",
            )
    stop = sub(
        lk,
        "suspend",
        api(
            "POST",
            lambda a: f"/links/{a.addon}/suspend",
            lambda a: {"reason": a.reason},
            writes=True,
            words=cli_words.link_decided,
        ),
        "suspend an active link at once",
    )
    stop.add_argument("addon")
    stop.add_argument("--reason", required=True)
    writes(stop)
    secret = sub(lk, "secret", cmd_secret, "set the signing secret (base64, from stdin or a file)")
    secret.add_argument("addon")
    secret.add_argument("--from-file", help="read the value from this file instead of stdin")
    writes(secret)
    held = sub(
        lk,
        "quarantine",
        api("GET", lambda a: f"/links/{a.addon}/quarantine"),
        "events of the link that reached no subscription",
    )
    held.add_argument("addon")
    replay = sub(
        lk,
        "replay",
        api(
            "POST",
            lambda a: f"/links/{a.addon}/quarantine/{a.event}/replay",
            lambda a: {},
            writes=True,
        ),
        "hand a quarantined event to the receiver again",
    )
    replay.add_argument("addon")
    replay.add_argument("event", type=int)
    writes(replay)
    cat = sub(top, "catalogue", cmd_catalogue, "every usable trigger and step type")
    cat.add_argument("--origin", choices=("builtin", "provider", "link"))
    cat.add_argument("--kind", choices=("trigger", "action"))
    return lk
