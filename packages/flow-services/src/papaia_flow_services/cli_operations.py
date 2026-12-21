"""``flow notification``, ``flow channel``, ``flow setting``, ``flow quota``,
``flow run bulk``, ``flow workflow dry-run|step-test``, ``flow link
discard`` (ADR 0118) and ``flow dead-letter list`` (ADR 0119): what the API
of notifications, links of add-ons, recovery, settings and limits offers,
over the API like every other command.
"""

from __future__ import annotations

import argparse
import json
from typing import Any

import yaml

from papaia_flow_services import cli

# ``flow run bulk <verb>`` -> action of ``POST /runs/bulk`` (ADR 0116).
BULK_VERBS = {"cancel": "cancel", "retry": "retry", "resume": "retry_from_failed_step"}
BULK_FILTERS = ("state", "workflow", "folder", "error_class", "digest", "since", "until", "key")
QUOTA_LIMITS = ("runs_per_hour", "runs_per_day", "concurrent_per_starter")


def _file(path: str) -> Any:
    """A JSON or YAML file with an object."""
    try:
        found = yaml.safe_load(cli._read(path))  # noqa: SLF001 - the CLI's own reader
    except yaml.YAMLError as exc:
        raise cli.CliError(cli.USAGE, f"{path}: not readable: {exc}") from exc
    if not isinstance(found, dict):
        raise cli.CliError(cli.USAGE, f"{path}: an object is expected")
    return found


def _replay_body(args: argparse.Namespace) -> dict[str, Any]:
    body: dict[str, Any] = {}
    if args.regression:
        body["regression"] = _file(args.regression)
    if args.samples:
        body["samples"] = _file(args.samples)
    if not body:
        raise cli.CliError(cli.USAGE, "dry-run: --regression or --samples is needed")
    return body


def cmd_dry_run(args: argparse.Namespace, ctx: cli.Context) -> int:
    """Replay a regression file or samples; nothing is started or called."""
    if bool(args.name) == bool(args.file):
        raise cli.CliError(cli.USAGE, "dry-run: give NAME or --file, not both")
    body = _replay_body(args)
    if args.file:
        body["definition"] = cli._read(args.file)  # noqa: SLF001
        answer = ctx.client().call("POST", "/workflows/test", body)
    else:
        answer = ctx.client().call("POST", f"/workflows/{args.name}/test", body)
    cli._dump(answer, ctx.out)  # noqa: SLF001
    return cli.OK if answer.get("ok") else cli.FINDINGS


def cmd_step_test(args: argparse.Namespace, ctx: cli.Context) -> int:
    body = {"samples": _file(args.samples)}
    path = f"/workflows/{args.name}/steps/{args.step}/test"
    cli._dump(ctx.client().call("POST", path, body), ctx.out)  # noqa: SLF001
    return cli.OK


def cmd_setting_set(args: argparse.Namespace, ctx: cli.Context) -> int:
    """Values as ``name=value``; a value is JSON where it parses, else text."""
    values: dict[str, Any] = {}
    for item in args.values:
        name, sep, raw = item.partition("=")
        if not sep or not name:
            raise cli.CliError(cli.USAGE, f"setting set: {item!r} is not name=value")
        try:
            values[name] = json.loads(raw)
        except ValueError:
            values[name] = raw
    key = cli._key(args, ctx.err)  # noqa: SLF001
    answer = ctx.client().call(
        "PUT", f"/workflows/{args.name}/settings", {"values": values}, key=key
    )
    cli._dump(answer, ctx.out)  # noqa: SLF001
    return cli.OK


def cmd_quota_set(args: argparse.Namespace, ctx: cli.Context) -> int:
    body: dict[str, Any] = {"scope": args.scope}
    limits = {name: getattr(args, name) for name in QUOTA_LIMITS}
    if args.clear == any(v is not None for v in limits.values()):
        raise cli.CliError(cli.USAGE, "quota set: give limits, or --clear alone")
    body.update({k: v for k, v in limits.items() if v is not None})
    key = cli._key(args, ctx.err)  # noqa: SLF001
    cli._dump(ctx.client().call("POST", "/quotas", body, key=key), ctx.out)  # noqa: SLF001
    return cli.OK


def cmd_bulk(args: argparse.Namespace, ctx: cli.Context) -> int:
    filters = {name: getattr(args, name) for name in BULK_FILTERS if getattr(args, name)}
    if not filters:
        raise cli.CliError(cli.USAGE, "run bulk: at least one filter is needed")
    body: dict[str, Any] = {
        "action": BULK_VERBS[args.verb],
        "filter": filters,
        "max": args.max,
        "reason": args.reason,
    }
    if args.dry_run:
        body["dry_run"] = True
    key = cli._key(args, ctx.err)  # noqa: SLF001
    cli._dump(ctx.client().call("POST", "/runs/bulk", body, key=key), ctx.out)  # noqa: SLF001
    return cli.OK


def _channel_body(args: argparse.Namespace) -> dict[str, Any]:
    body: dict[str, Any] = {
        "kind": args.kind,
        "connection": args.connection,
        "external": not args.internal,
    }
    if args.max_class:
        body["max_data_class"] = args.max_class
    if args.internal_target:
        # An address inside the installation: never external (ADR 0120).
        body["internal_target"] = args.internal_target
        body["external"] = args.external
    return body


def _decision_body(args: argparse.Namespace) -> dict[str, Any]:
    body: dict[str, Any] = {"decision": args.action, "reason": args.reason}
    if getattr(args, "internal_target", None):
        body["internal_target"] = args.internal_target
    return body


def _notifications(top: Any) -> None:
    sub, api, writes = cli._sub, cli._api, cli._writes  # noqa: SLF001 - one command table
    nt = top.add_parser("notification", help="notifications to persons").add_subparsers(
        dest="action", required=True
    )
    ls = sub(
        nt,
        "list",
        api(
            "GET",
            lambda a: "/notifications",
            query=lambda a: {"state": a.state, "limit": a.limit},
        ),
        "deliveries by state (default failed), without their text",
    )
    ls.add_argument("--state", choices=["pending", "held", "sent", "failed", "suppressed", "read"])
    ls.add_argument("--limit", type=int)
    again = sub(
        nt,
        "redeliver",
        api("POST", lambda a: f"/notifications/{a.delivery}/redeliver", lambda a: {}, writes=True),
        "send a failed or held delivery again",
    )
    again.add_argument("delivery", type=int)
    writes(again)
    mine = sub(
        nt,
        "mine",
        api(
            "GET",
            lambda a: "/me/notifications",
            query=lambda a: {"unread": "true" if a.unread else None, "limit": a.limit},
        ),
        "your own notifications",
    )
    mine.add_argument("--unread", action="store_true")
    mine.add_argument("--limit", type=int)

    ch = top.add_parser("channel", help="channels of notifications").add_subparsers(
        dest="action", required=True
    )
    sub(ch, "list", api("GET", lambda a: "/notification-channels"), "channels and proposals")
    put = sub(
        ch,
        "set",
        api("POST", lambda a: f"/notification-channels/{a.name}", _channel_body, writes=True),
        "set a channel; one that leaves the installation waits for a decision",
    )
    put.add_argument("name")
    put.add_argument("--kind", required=True, choices=["mail", "webhook"])
    put.add_argument("--connection", required=True, help="approved connection of the provider")
    put.add_argument("--max-class", dest="max_class", help="highest data class sent as text")
    where = put.add_mutually_exclusive_group()
    where.add_argument(
        "--external", action="store_true", help="leaves the installation (the default)"
    )
    where.add_argument("--internal", action="store_true", help="stays inside the installation")
    put.add_argument(
        "--internal-target",
        dest="internal_target",
        help="webhook only: the one address inside the installation the events go to"
        " (scheme, host, port, path); always waits for a decision",
    )
    writes(put)
    for verb in ("approve", "reject"):
        decide = sub(
            ch,
            verb,
            api(
                "POST",
                lambda a: f"/notification-channels/{a.name}/decision",
                _decision_body,
                writes=True,
            ),
            f"{verb} a proposed channel (four eyes: a second person)",
        )
        decide.add_argument("name")
        decide.add_argument("--reason", required=True)
        if verb == "approve":
            decide.add_argument(
                "--internal-target",
                dest="internal_target",
                help="the internal target of the proposal, exactly as `flow channel list` shows it",
            )
        writes(decide)
    off = sub(
        ch,
        "disable",
        api(
            "POST",
            lambda a: f"/notification-channels/{a.name}/disable",
            lambda a: {"reason": a.reason},
            writes=True,
        ),
        "turn a channel off at once",
    )
    off.add_argument("name")
    off.add_argument("--reason", required=True)
    writes(off)


def _settings_and_quotas(top: Any) -> None:
    sub, api, writes = cli._sub, cli._api, cli._writes  # noqa: SLF001 - one command table
    st = top.add_parser("setting", help="settings of a workflow in this installation")
    st = st.add_subparsers(dest="action", required=True)
    get = sub(
        st,
        "get",
        api("GET", lambda a: f"/workflows/{a.name}/settings"),
        "declared settings, the values in force and an open proposal",
    )
    get.add_argument("name")
    put = sub(
        st,
        "set",
        cmd_setting_set,
        "propose values (name=value ...); they take effect once approved",
    )
    put.add_argument("name")
    put.add_argument("values", nargs="+", metavar="name=value")
    writes(put)
    for verb in ("approve", "reject"):
        decide = sub(
            st,
            verb,
            api(
                "POST",
                lambda a: f"/workflows/{a.name}/settings/versions/{a.version}/decision",
                lambda a: {"decision": a.action, "reason": a.reason},
                writes=True,
            ),
            f"{verb} proposed values (never the proposer)",
        )
        decide.add_argument("name")
        decide.add_argument("version", type=int)
        decide.add_argument("--reason", required=True)
        writes(decide)

    qt = top.add_parser("quota", help="quotas of run starts").add_subparsers(
        dest="action", required=True
    )
    sub(qt, "list", api("GET", lambda a: "/quotas"), "quotas per workflow and folder")
    qs = sub(
        qt, "set", cmd_quota_set, "set or clear the quota of workflow:<name> or folder:/<path>"
    )
    qs.add_argument("scope")
    for name in QUOTA_LIMITS:
        qs.add_argument("--" + name.replace("_", "-"), dest=name, type=int)
    qs.add_argument("--clear", action="store_true", help="remove every limit of the scope")
    writes(qs)


def _dead_letters(top: Any) -> None:
    """``flow dead-letter list``: one view of what did not arrive (ADR 0119)."""
    dead = top.add_parser("dead-letter", help="what did not arrive").add_subparsers(
        dest="action", required=True
    )
    ls = cli._sub(  # noqa: SLF001 - one command table
        dead,
        "list",
        cli._api(  # noqa: SLF001
            "GET", lambda a: "/dead-letters", query=lambda a: {"kind": a.kind, "limit": a.limit}
        ),
        "failed deliveries, quarantined and dropped events, runs in review and failed runs",
    )
    ls.add_argument("--kind", choices=["notification", "link_event", "event", "review", "run"])
    ls.add_argument("--limit", type=int)


def register(top: Any, workflow: Any, run: Any, link: Any) -> None:
    """Add the commands; ``workflow``, ``run`` and ``link`` are the command
    groups that exist."""
    sub, api, writes = cli._sub, cli._api, cli._writes  # noqa: SLF001 - one command table
    _notifications(top)
    _settings_and_quotas(top)
    _dead_letters(top)
    dry = sub(workflow, "dry-run", cmd_dry_run, "replay a regression file or samples over the API")
    dry.add_argument("name", nargs="?", help="a stored workflow")
    dry.add_argument("--file", help="a definition file instead of a stored workflow")
    dry.add_argument("--regression", help="regression file (flow.regression/1)")
    dry.add_argument("--samples", help="one case without expect: event, results by step")
    step = sub(workflow, "step-test", cmd_step_test, "evaluate one step of a stored workflow")
    step.add_argument("name")
    step.add_argument("step")
    step.add_argument("--samples", required=True)
    bulk = run.add_parser("bulk", help="cancel, retry or resume the runs a filter finds")
    bulk = bulk.add_subparsers(dest="verb", required=True)
    for verb in BULK_VERBS:
        b = sub(bulk, verb, cmd_bulk, f"{verb} the runs the filter finds, up to --max")
        for name in BULK_FILTERS:
            b.add_argument("--" + name.replace("_", "-"), dest=name)
        b.add_argument("--max", type=int, required=True, help="most runs to touch (at most 500)")
        b.add_argument("--reason", required=True)
        b.add_argument("--dry-run", action="store_true", help="count only")
        writes(b)
    drop = sub(
        link,
        "discard",
        api(
            "POST",
            lambda a: f"/links/{a.addon}/quarantine/{a.event}/discard",
            lambda a: {},
            writes=True,
        ),
        "drop a quarantined event for good",
    )
    drop.add_argument("addon")
    drop.add_argument("event", type=int)
    writes(drop)
