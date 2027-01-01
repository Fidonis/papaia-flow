"""``flow``: command line of Flow for M1 (FA-12, FA-14, FA-17, FA-21; ADR 0039).

Offline commands work on files: ``workflow validate|diff|plan|test|migrate``
(capabilities of the shipped providers unless ``--remote`` asks the API).
Every other command calls the REST API at ``--api`` / ``FLOW_API_URL`` with
the bearer token in ``FLOW_TOKEN`` or, if that is unset, the token stored by
``flow login`` (:mod:`papaia_flow_services.login`). Writing commands send an
``Idempotency-Key``: ``workflow apply`` derives it from the file and the
state, so repeating the same apply has no second effect; the other commands
take ``--idempotency-key`` or create one and print it on stderr.

Exit codes: 0 done, 1 findings or a refused request, 2 usage, 3 the API is
not reachable, 4 done with something left to do (``flow person``). Errors show
the code with text, cause and next step from the catalogue (FA-30) in the
language of ``--lang`` / ``LANG``.
"""

from __future__ import annotations

import argparse
import asyncio
import dataclasses
import difflib
import hashlib
import json
import os
import sys
import uuid
from collections.abc import Callable, Sequence
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path
from typing import Any, TextIO

import httpx

from papaia_flow_contract import limits
from papaia_flow_definition import strict_yaml
from papaia_flow_definition.errors import DefinitionError
from papaia_flow_definition.schema import API_VERSION
from papaia_flow_definition.sections import is_service_block
from papaia_flow_engine.run_identity import is_service_account
from papaia_flow_interpreter import regression
from papaia_flow_interpreter.evaluator import Evaluator
from papaia_flow_interpreter.planner import DefinitionNotRunnableError, Interpreter
from papaia_flow_release.environment import Environment
from papaia_flow_services import cli_authoring, cli_words, login, names, workflows
from papaia_flow_services.problems import describe, language

OK, FINDINGS, USAGE, UNREACHABLE = 0, 1, 2, 3


class CliError(Exception):
    def __init__(self, status: int, message: str) -> None:
        super().__init__(message)
        self.status = status


class Client:
    """The API as the CLI sees it; ``http`` may be any httpx client (tests: ASGI)."""

    def __init__(self, http: httpx.Client, lang: str) -> None:
        self.http = http
        self.lang = lang

    def call(
        self,
        method: str,
        path: str,
        body: Any = None,
        *,
        key: str | None = None,
        query: dict[str, Any] | None = None,
    ) -> Any:
        headers = {"Accept-Language": self.lang}
        if key is not None:
            headers["Idempotency-Key"] = key
        params = {k: str(v) for k, v in (query or {}).items() if v is not None}
        try:
            answer = self.http.request(
                method, "/api/v1" + path, json=body, headers=headers, params=params
            )
        except httpx.HTTPError as exc:
            raise CliError(UNREACHABLE, f"API not reachable: {type(exc).__name__}") from exc
        try:
            data = answer.json() if answer.content else {}
        except ValueError as exc:
            raise CliError(
                FINDINGS,
                f"HTTP {answer.status_code} without a JSON body from {answer.request.url}"
                " (is --api the base address without /api/v1?)",
            ) from exc
        if answer.status_code >= 400:  # noqa: PLR2004
            found = data if isinstance(data, dict) else {}
            raise CliError(FINDINGS, render_problem(found, self.lang))
        return data


def render_problem(data: dict[str, Any], lang: str) -> str:
    clean = cli_words.clean  # one line per part, whatever a part holds
    code = clean(data.get("code") or "FLOW-API-INVALID-REQUEST")
    text = describe(code, lang)
    lines = [f"{code}: {text['title']}"]
    if data.get("detail"):
        lines.append(f"  {clean(data['detail'])}")
    lines += [
        f"  {clean(i.get('code'))} {clean(i.get('path'))}: {clean(i.get('message'))}"
        for i in data.get("issues") or []
        if isinstance(i, dict)
    ]
    label = ("Ursache", "Nächster Schritt") if lang == "de" else ("Cause", "Next step")
    lines += [f"  {label[0]}: {text['cause']}", f"  {label[1]}: {text['next']}"]
    return "\n".join(lines)


def _dump(data: Any, out: TextIO) -> None:
    out.write(json.dumps(data, indent=2, sort_keys=True, ensure_ascii=False) + "\n")


def _read(path: str) -> str:
    if path == "-":
        return sys.stdin.read()
    try:
        return Path(path).read_text(encoding="utf-8")
    except OSError as exc:
        raise CliError(USAGE, f"cannot read {path}: {exc.strerror}") from exc


def _key(args: argparse.Namespace, err: TextIO) -> str:
    key = args.idempotency_key or str(uuid.uuid4())
    if not args.idempotency_key and args.output != "text":
        err.write(f"idempotency-key: {key}\n")
    return key


def _json_arg(text: str | None) -> Any:
    if text is None:
        return {}
    try:
        return json.loads(text)
    except json.JSONDecodeError as exc:
        raise CliError(USAGE, f"not JSON: {exc.msg}") from exc


# -- offline workflow commands ------------------------------------------------------------


def _env() -> Environment:
    """``FLOW_ENVIRONMENT`` names a JSON environment file (connections of the
    target environment); without it the offline commands use an empty one."""
    path = os.environ.get("FLOW_ENVIRONMENT")
    if not path:
        return Environment("local")
    try:
        return workflows.environment_from(json.loads(Path(path).read_text("utf-8")))
    except (OSError, ValueError) as exc:
        raise CliError(USAGE, f"environment {path}: {exc}") from exc


def cmd_validate(args: argparse.Namespace, ctx: Context) -> int:
    status = OK
    reports = []
    for path in args.files:
        report = workflows.validate(_read(path), workflows.shipped_registry())
        reports.append({"file": path, **report})
        if not report["ok"]:
            status = FINDINGS
        if not args.json:
            for i in report["issues"]:
                ctx.out.write(f"{path}:{i['line']}:{i['column']}: {i['code']} {i['message']}\n")
    if args.json:
        _dump(reports if len(reports) > 1 else reports[0], ctx.out)
    elif status == OK:
        ctx.out.write("ok\n")
    return status


def cmd_diff(args: argparse.Namespace, ctx: Context) -> int:
    old, new = _read(args.old), _read(args.new)
    if args.remote:
        report = ctx.client().call("POST", "/workflows/diff", {"old": old, "new": new})
    else:
        report = workflows.diff(old, new, workflows.shipped_registry(), _env())
    if args.capabilities:
        report = {
            "capabilities": report["capabilities"],
            "lock": {"capabilities": report["lock"]["capabilities"]},
            "deployment_digest": report["deployment_digest"],
        }
    if args.json or args.capabilities:
        _dump(report, ctx.out)
        return OK
    ctx.out.writelines(
        difflib.unified_diff(
            old.splitlines(keepends=True), new.splitlines(keepends=True), args.old, args.new
        )
    )
    caps = report["capabilities"]
    ctx.out.writelines(f"+ capability {c}\n" for c in caps["added"])
    ctx.out.writelines(f"- capability {c}\n" for c in caps["removed"])
    ctx.out.write("changed: " + (", ".join(report["changed_components"]) or "nothing") + "\n")
    return OK


def cmd_plan(args: argparse.Namespace, ctx: Context) -> int:
    text = _read(args.file)
    if args.remote:
        report = ctx.client().call("POST", "/workflows/plan", {"definition": text})
    else:
        report = workflows.plan(text, workflows.shipped_registry(), _env())
    _dump(report, ctx.out)
    return OK if report["ok"] else FINDINGS


def cmd_test(args: argparse.Namespace, ctx: Context) -> int:
    """Validate, plan and decide the first step for a sample event (dry run).
    With ``--regression`` replay every case of a regression file instead
    (FA-15, ADR 0093)."""
    import datetime as dt  # noqa: PLC0415

    text = _read(args.file)
    if args.regression:
        return _replay(text, args.regression, ctx)
    report = workflows.plan(text, workflows.shipped_registry(), _env())
    if not report["ok"]:
        _dump(report, ctx.out)
        return FINDINGS
    evaluator = Evaluator()
    try:
        interp = Interpreter(evaluator)
        workflow = interp.load(text)
        event = _json_arg(args.event) or {"id": "test", "source": "urn:test", "data": {}}
        decision = interp.decide(workflow, event, dt.datetime.now(dt.UTC), {})
    except DefinitionNotRunnableError as exc:
        ctx.err.write(f"FLOW-API-NOT-RUNNABLE: {exc}\n")
        return FINDINGS
    finally:
        evaluator.close()
    first = getattr(decision, "steps", ())
    _dump(
        {
            "ok": True,
            "capabilities": report["capabilities"],
            "deployment_digest": report["deployment_digest"],
            "first_steps": [s.to_json() for s in first],
            "complete": getattr(decision, "outcome", None),
        },
        ctx.out,
    )
    return OK


def _replay(text: str, path: str, ctx: Context) -> int:
    import yaml  # noqa: PLC0415

    try:
        doc = yaml.safe_load(_read(path))
    except yaml.YAMLError as exc:
        raise CliError(USAGE, f"test: {path} is no YAML: {exc}") from exc
    evaluator = Evaluator()
    try:
        interp = Interpreter(evaluator, env=_env().values)
        results = regression.check(interp, text, doc if isinstance(doc, dict) else {})
    except DefinitionNotRunnableError as exc:
        ctx.err.write(f"FLOW-API-NOT-RUNNABLE: {exc}\n")
        return FINDINGS
    except regression.RegressionFormatError as exc:
        raise CliError(USAGE, f"test: {path}: {exc}") from exc
    finally:
        evaluator.close()
    ok = all(r.ok for r in results)
    _dump(
        {
            "ok": ok,
            "cases": [
                {
                    "name": r.name,
                    "ok": r.ok,
                    "started": r.started,
                    "steps": r.steps,
                    "outcome": r.outcome,
                    "problems": r.problems,
                }
                for r in results
            ],
        },
        ctx.out,
    )
    return OK if ok else FINDINGS


def cmd_migrate(args: argparse.Namespace, ctx: Context) -> int:
    text = _read(args.file)
    try:
        lifted, steps = workflows.migrate(text)
    except workflows.MigrationError as exc:
        raise CliError(FINDINGS, f"migrate: {exc}") from exc
    if args.write:
        Path(args.file).write_text(lifted, encoding="utf-8")
    else:
        ctx.out.write(lifted)
    ctx.err.write(f"{args.file}: {API_VERSION} ({len(steps)} step(s))\n")
    return OK


# -- API commands ---------------------------------------------------------------------------


def identity_arg(value: str) -> str:
    """``--identity``: ``caller`` (the person who starts the run) or a service
    account ``svc-flow-<purpose>`` (FL-14, ADR 0169). flow-api decides
    whether the caller may name the account."""
    if value == "caller" or is_service_account(value):
        return value
    raise argparse.ArgumentTypeError("identity is 'caller' or svc-flow-<purpose>")


def with_identity(text: str, identity: str | None) -> str:
    """``text`` with ``spec.run_as`` set to ``identity``; the file is left as
    it is. The definition is read and written in the YAML 1.2 core schema of
    definitions (strict_yaml), so every other value keeps its meaning; only
    ``mode`` and ``identity`` of ``run_as`` change. ``caller`` keeps the
    account of a following 'service' section (AR-06, ADR 0092) and names
    none without one. Comments and layout of the file are not carried over."""
    if identity is None:
        return text
    try:
        data = strict_yaml.load(text).data
    except DefinitionError as exc:
        raise CliError(USAGE, f"--identity: the definition cannot be read: {exc}") from exc
    spec = data.get("spec")
    if not isinstance(spec, dict):
        raise CliError(USAGE, "--identity: the definition has no spec")
    run_as = dict(spec["run_as"]) if isinstance(spec.get("run_as"), dict) else {}
    if identity == "caller":
        run_as["mode"] = "caller"
        steps = spec.get("steps")
        if not (isinstance(steps, list) and any(is_service_block(step) for step in steps)):
            run_as.pop("identity", None)
    else:
        run_as.update(mode="service", identity=identity)
    spec["run_as"] = run_as
    return strict_yaml.dump(data)


def _identity_note(args: argparse.Namespace, ctx: Context) -> None:
    if args.identity is not None:
        ctx.err.write(
            f"--identity: sent {args.file} with spec.run_as for {args.identity};"
            " the file is unchanged, its comments and layout are not sent\n"
        )


def cmd_apply(args: argparse.Namespace, ctx: Context) -> int:
    text = with_identity(_read(args.file), args.identity)
    _identity_note(args, ctx)
    state = "draft" if args.draft else "active"
    key = args.idempotency_key or "apply-" + hashlib.sha256(f"{state}\0{text}".encode()).hexdigest()
    body = {"definition": text, "state": state}
    # Note and label of the version this activation assigns (ADR 0114).
    body |= {k: v for k, v in (("change_note", args.note), ("label", args.label)) if v}
    _dump(ctx.client().call("POST", "/workflows", body, key=key), ctx.out)
    return OK


def cmd_submit(args: argparse.Namespace, ctx: Context) -> int:
    text = with_identity(_read(args.file), args.identity)
    _identity_note(args, ctx)
    key = args.idempotency_key or "submit-" + hashlib.sha256(text.encode()).hexdigest()
    body = {"definition": text, "express": bool(args.express)}
    if args.note:
        body["change_note"] = args.note
    _dump(ctx.client().call("POST", "/releases", body, key=key), ctx.out)
    return OK


Words = Callable[[Any, str], str]


def speaks(ctx: Context) -> bool:
    """Plain words for a person at a terminal, JSON for a program."""
    wanted = ctx.args.output
    return bool(wanted == "text" or (wanted == "auto" and ctx.out.isatty()))


def answer(data: Any, ctx: Context, words: Words) -> None:
    if speaks(ctx):
        ctx.out.write(words(data, ctx.args.lang))
    else:
        _dump(data, ctx.out)


def _api(  # noqa: PLR0913, PLR0917 - the parts of one request and its answer
    method: str,
    path: Callable[[argparse.Namespace], str],
    body: Callable[[argparse.Namespace], Any] | None = None,
    query: Callable[[argparse.Namespace], dict[str, Any]] | None = None,
    writes: bool = False,
    words: Words | None = None,
) -> Callable[[argparse.Namespace, Context], int]:
    def command(args: argparse.Namespace, ctx: Context) -> int:
        key = _key(args, ctx.err) if writes else None
        client = ctx.client()
        if writes and words is not None:
            ctx.tell_person()
        got = client.call(
            method,
            path(args),
            body(args) if body else None,
            key=key,
            query=query(args) if query else None,
        )
        if words is None:
            _dump(got, ctx.out)
        else:
            answer(got, ctx, words)
        ctx.err.write(cli_words.elsewhere(got, args.lang))
        return OK

    return command


def cmd_register(args: argparse.Namespace, ctx: Context) -> int:
    manifest = _json_arg(_read(args.manifest))
    body = {"manifest": manifest, "trust": args.trust, "signing_keys": args.signing_key or []}
    if args.endpoint:
        body["endpoint"] = args.endpoint
    if args.publisher_image or args.publisher_key:
        body["publisher"] = {
            "image": args.publisher_image or "",
            "keys": [_read(k) for k in args.publisher_key or []],
        }
    if args.image_digest:
        body["image_digest"] = args.image_digest
    client, key = ctx.client(), _key(args, ctx.err)
    ctx.tell_person()
    got = client.call("POST", "/providers", body, key=key)
    if speaks(ctx):
        # What was stored, as the approving person will read it.
        got = client.call("GET", f"/providers/{got['name']}")
    answer(got, ctx, cli_words.provider)
    return OK


def cmd_maintain(args: argparse.Namespace, ctx: Context) -> int:
    """SE-96 a: a new image, with the line of ``cosign download signature``."""
    manifest = _json_arg(_read(args.manifest))
    signed = _json_arg(_read(args.signature))
    if not isinstance(manifest, dict) or not isinstance(signed, dict):
        raise CliError(USAGE, "manifest and signature files must hold JSON objects")
    body = {
        "manifest": manifest,
        "image_digest": args.image_digest,
        "signature": {
            "payload": signed.get("Payload", ""),
            "signature": signed.get("Base64Signature", ""),
        },
    }
    name = (manifest.get("metadata") or {}).get("name", "")
    path = f"/providers/{name}/maintenance"
    _dump(ctx.client().call("POST", path, body, key=_key(args, ctx.err)), ctx.out)
    return OK


def cmd_mcp_manifest(args: argparse.Namespace, ctx: Context) -> int:
    """AR-58: the manifest of an MCP server from its tool list (ADR 0075)."""
    from papaia_flow_providers.mcp_bridge import McpError  # noqa: PLC0415
    from papaia_flow_services import mcp_registration  # noqa: PLC0415

    token = _read(args.token_file).strip()
    try:
        derived = asyncio.run(mcp_registration.derive(args.url, args.server, token))
    except McpError as exc:
        ctx.err.write(f"{exc.error_class}: {exc.message}\n")
        return UNREACHABLE
    for name in derived.skipped:
        ctx.err.write(f"left out (name collides under the name rule): {name}\n")
    ctx.err.write(
        "effect 'write' and repeatability 'at_most_once' per tool (AR-58);"
        " correct them in the file before registering\n"
    )
    _dump(derived.manifest, ctx.out)
    return OK


def cmd_connection_create(args: argparse.Namespace, ctx: Context) -> int:
    body = _json_arg(_read(args.spec))
    _dump(ctx.client().call("POST", "/connections", body, key=_key(args, ctx.err)), ctx.out)
    return OK


def cmd_set_secret(args: argparse.Namespace, ctx: Context) -> int:
    """The value never comes from the command line (shell history, process list)."""
    value = _read(args.from_file) if args.from_file else sys.stdin.read()
    value = value.rstrip("\n")
    body = {"name": args.secret, "value": value}
    path = f"/connections/{args.name}/secrets"
    _dump(ctx.client().call("POST", path, body, key=_key(args, ctx.err)), ctx.out)
    return OK


def cmd_provider_test(args: argparse.Namespace, ctx: Context) -> int:
    from papaia_flow_sdk import conformance  # noqa: PLC0415

    return conformance.main(args.rest)


def cmd_provider_init(args: argparse.Namespace, ctx: Context) -> int:
    """OP-107: a provider repository from the SDK's template."""
    from papaia_flow_sdk import init  # noqa: PLC0415

    target = Path(args.dir) if args.dir else Path(f"{args.name.replace('_', '-')}-provider")
    try:
        files = init.init(
            target,
            args.name,
            vendor=args.vendor,
            title=args.title,
            license_id=args.license,
            source=args.source,
        )
    except init.InitError as exc:
        ctx.err.write(f"{exc}\n")
        return USAGE
    ctx.out.write(f"wrote {len(files)} files to {target}\n")
    return OK


def cmd_doctor(args: argparse.Namespace, ctx: Context) -> int:
    from papaia_flow_services import doctor  # noqa: PLC0415

    return doctor.main(args.rest)


def cmd_login(args: argparse.Namespace, ctx: Context) -> int:
    """With a browser and a code; ``--user`` is the password sign-in of the
    dev stack (ADR 0040)."""
    if args.user is None:
        return _device_login(args, ctx)
    password = os.environ.get("FLOW_PASSWORD")
    if password is None:
        import getpass  # noqa: PLC0415 - interactive only

        password = getpass.getpass(f"password for {args.user}: ")
    try:
        with httpx.Client(timeout=30.0) as idp:
            tokens = login.password_login(
                idp,
                args.user,
                password,
                issuer=args.issuer,
                client_id=args.client or login.DEV_CLIENT,
                token_url=args.token_url or None,
            )
    except login.LoginError as exc:
        raise CliError(FINDINGS, str(exc)) from exc
    except httpx.HTTPError as exc:
        raise CliError(UNREACHABLE, f"identity provider not reachable: {exc}") from exc
    path = _keep(tokens, args, ctx)
    ctx.out.write(f"signed in as {args.user}; token stored in {path}\n")
    return OK


def _device_login(args: argparse.Namespace, ctx: Context) -> int:
    lang = args.lang

    def show(code: login.DeviceCode) -> None:
        ctx.out.write(cli_words.sign_in(code, lang))
        ctx.out.flush()  # shown before the wait, also through a pipe

    try:
        with httpx.Client(timeout=30.0) as idp:
            tokens = login.device_login(
                idp,
                show,
                issuer=args.issuer,
                client_id=args.client or names.CLI,
                token_url=args.token_url or None,
                device_url=args.device_url or None,
            )
    except KeyboardInterrupt:
        raise CliError(FINDINGS, cli_words.say(lang, "login.stopped")) from None
    except (login.DeniedError, login.ExpiredError, login.NoAccessError) as exc:
        raise CliError(FINDINGS, cli_words.say(lang, f"login.{type(exc).__name__}")) from exc
    except login.LoginError as exc:
        raise CliError(FINDINGS, str(exc)) from exc
    except httpx.HTTPError as exc:
        raise CliError(UNREACHABLE, f"identity provider not reachable: {exc}") from exc
    _keep(tokens, args, ctx)
    ctx.out.write(cli_words.signed_in(login.person(tokens), lang))
    return OK


def _keep(tokens: login.Tokens, args: argparse.Namespace, ctx: Context) -> Path:
    """Store a new sign-in. One it replaces is revoked, and a person is told
    when it was somebody else's."""
    directory = login.config_dir()
    before = login.load(directory)
    path = login.save(dataclasses.replace(tokens, revoke_url=args.revoke_url), directory)
    same = before is None or login.same_session(before, tokens)
    if before is not None and not same:
        # Unknown (None): revoking could end the new sign-in, so say instead
        # that the old one goes on there.
        gone, was = same is False and _revoke(before), login.person(before)
        if was != login.person(tokens):
            name = cli_words.clean(was or None)
            ctx.err.write(cli_words.say(args.lang, "login.replaced", name=name) + "\n")
        if not gone:
            ctx.err.write(cli_words.say(args.lang, "logout.kept") + "\n")
    return path


def _revoke(tokens: login.Tokens) -> bool:
    with httpx.Client() as idp:
        return login.revoke(idp, tokens)


def cmd_logout(args: argparse.Namespace, ctx: Context) -> int:
    directory = login.config_dir()
    tokens = login.load(directory)
    revoked = True
    try:
        if tokens is not None:
            revoked = _revoke(tokens)
    finally:  # deleted here whatever the identity provider says
        gone = login.forget(directory)
    ctx.out.write(cli_words.say(args.lang, "logout" if gone else "logout.none") + "\n")
    if not revoked:
        ctx.err.write(cli_words.say(args.lang, "logout.kept") + "\n")
    return OK


def cmd_version(args: argparse.Namespace, ctx: Context) -> int:
    try:
        own = version("papaia-flow-services")
    except PackageNotFoundError:  # pragma: no cover - not installed
        own = "unknown"
    _dump({"flow": own, "format": API_VERSION, "contract": limits.CONTRACT_VERSION}, ctx.out)
    return OK


# -- parser -----------------------------------------------------------------------------------


class Context:
    def __init__(
        self,
        args: argparse.Namespace,
        out: TextIO,
        err: TextIO,
        http: Callable[[argparse.Namespace], httpx.Client] | None,
    ) -> None:
        self.args, self.out, self.err, self._http = args, out, err, http
        self._person = ""

    def tell_person(self) -> None:
        """In whose name the command is about to act: a sign-in may be left
        from somebody else who uses the same account on the server."""
        if self._person:
            name = cli_words.clean(self._person)
            self.err.write(cli_words.say(self.args.lang, "acting", name=name) + "\n")

    def client(self) -> Client:
        if self._http is not None:
            return Client(self._http(self.args), self.args.lang)
        if not self.args.api:
            raise CliError(USAGE, "no API address: --api or FLOW_API_URL")
        verify: Any = self.args.ca or True
        token = os.environ.get("FLOW_TOKEN", "")
        if not token:
            try:
                with httpx.Client(timeout=30.0) as idp:
                    token = login.access_token(login.config_dir(), idp)
            except (login.NotSignedInError, login.SessionEndedError) as exc:
                said = cli_words.say(self.args.lang, f"login.{type(exc).__name__}")
                raise CliError(USAGE, said) from exc
            except login.LoginError as exc:
                raise CliError(USAGE, str(exc)) from exc
            except httpx.HTTPError as exc:
                raise CliError(UNREACHABLE, f"identity provider not reachable: {exc}") from exc
        self._person = login.person_of(token)
        http = httpx.Client(
            base_url=self.args.api,
            headers={"Authorization": f"Bearer {token}"},
            verify=verify,
            timeout=30.0,
        )
        return Client(http, self.args.lang)


def _run_path(suffix: str) -> Callable[[argparse.Namespace], str]:
    def path(args: argparse.Namespace) -> str:
        return f"/runs/{args.run_id}{suffix}"

    return path


def _json_file(path: str) -> Any:
    try:
        return json.loads(Path(path).read_text("utf-8"))
    except (OSError, ValueError) as exc:
        raise CliError(USAGE, f"{path}: not a readable JSON file") from exc


def _sub(parent: Any, name: str, func: Callable[..., int], help_: str) -> argparse.ArgumentParser:
    parser: argparse.ArgumentParser = parent.add_parser(name, help=help_)
    parser.set_defaults(func=func)
    return parser


_IDENTITY_HELP = "who the workflow runs as: caller, or a service account svc-flow-<purpose>"


def _writes(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--idempotency-key")


def build_parser() -> argparse.ArgumentParser:  # noqa: PLR0915 - one line per command
    from papaia_flow_services import (  # noqa: PLC0415 - they build on this module
        cli_bundles,
        cli_git,
    )

    p = argparse.ArgumentParser(prog="flow", description="papaia Flow command line")
    p.add_argument("--api", default=os.environ.get("FLOW_API_URL"))
    p.add_argument("--ca", default=os.environ.get("FLOW_API_CA"), help="CA file of the API")
    p.add_argument("--lang", default=language(os.environ.get("LANG", "en").replace("_", "-")))
    p.add_argument(
        "--output",
        choices=["auto", "text", "json"],
        default=os.environ.get("FLOW_OUTPUT", "auto"),
        help="providers and links in plain words or as JSON; auto: words on a terminal",
    )
    top = p.add_subparsers(dest="command", required=True)
    _sub(top, "version", cmd_version, "versions of Flow, format and contract")
    li = _sub(top, "login", cmd_login, "sign in with a browser and a code")
    li.add_argument("--user", help="dev stack only: password from FLOW_PASSWORD or prompt")
    li.add_argument("--issuer", default=os.environ.get("FLOW_OIDC_ISSUER", login.DEV_ISSUER))
    li.add_argument("--client", default=os.environ.get("FLOW_OIDC_CLIENT", ""))
    li.add_argument(
        "--token-url",
        default=os.environ.get("FLOW_IDP_TOKEN_URL", ""),
        help="token endpoint; default: from the discovery document of the issuer",
    )
    li.add_argument(
        "--device-url",
        default=os.environ.get("FLOW_IDP_DEVICE_URL", ""),
        help="device authorization endpoint; default: as for --token-url",
    )
    li.add_argument(
        "--revoke-url",
        default=os.environ.get("FLOW_IDP_REVOKE_URL", ""),
        help="where signing out revokes the token; default: as for --token-url",
    )
    _sub(top, "logout", cmd_logout, "revoke and forget the stored token")
    doc = _sub(top, "doctor", cmd_doctor, "check the installation (flow-doctor)")
    doc.add_argument("rest", nargs=argparse.REMAINDER)

    wf = top.add_parser("workflow", help="definitions and deployments").add_subparsers(
        dest="action", required=True
    )
    v = _sub(wf, "validate", cmd_validate, "validate definitions (offline)")
    v.add_argument("files", nargs="+")
    v.add_argument("--json", action="store_true")
    d = _sub(wf, "diff", cmd_diff, "difference of two definitions (FA-17)")
    d.add_argument("old")
    d.add_argument("new")
    d.add_argument("--json", action="store_true")
    d.add_argument("--capabilities", action="store_true", help="capability diff as JSON")
    d.add_argument("--remote", action="store_true", help="use the registry of the API")
    pl = _sub(wf, "plan", cmd_plan, "capabilities, lock file and deployment digest")
    pl.add_argument("file")
    pl.add_argument("--remote", action="store_true", help="plan against the API")
    ap = _sub(wf, "apply", cmd_apply, "apply a definition (active, or --draft)")
    ap.add_argument("file")
    ap.add_argument("--draft", action="store_true")
    ap.add_argument("--note", help="one line about the change, kept with the new version")
    ap.add_argument("--label", help="movable name for the version, e.g. stable")
    ap.add_argument("--identity", type=identity_arg, help=_IDENTITY_HELP)
    _writes(ap)
    t = _sub(wf, "test", cmd_test, "dry run: first steps for a sample event")
    t.add_argument("file")
    t.add_argument("--event", help="trigger event as JSON")
    t.add_argument("--regression", help="replay the cases of a regression file (flow.regression/1)")
    _sub(wf, "list", _api("GET", lambda a: "/workflows"), "newest deployment of each workflow")
    _sub(
        wf,
        "service-accounts",
        _api("GET", lambda a: "/service-accounts"),
        "service accounts you may name as the identity of a workflow",
    )
    wg = _sub(wf, "get", _api("GET", lambda a: f"/workflows/{a.name}"), "deployments of one")
    wg.add_argument("name")
    ex = _sub(
        wf,
        "export",
        _api("GET", lambda a: f"/workflows/{a.name}/export"),
        "bundle of the active deployment for a promotion (AR-37)",
    )
    ex.add_argument("name")
    pr = _sub(
        wf,
        "promote",
        _api("POST", lambda a: "/promotions", lambda a: _json_file(a.bundle), writes=True),
        "submit a bundle of another environment here (AR-37)",
    )
    pr.add_argument("bundle", help="file written by 'flow workflow export'")
    _writes(pr)
    rb = _sub(
        wf,
        "rollback",
        _api(
            "POST",
            lambda a: f"/workflows/{a.name}/rollback",
            cli_bundles.rollback_body,
            writes=True,
        ),
        "activate an earlier deployment, by digest or version, after a policy check (AR-38)",
    )
    rb.add_argument("name")
    rb.add_argument("deployment_digest", help="deployment digest, or a version such as 1.0")
    _writes(rb)
    rt = _sub(
        wf,
        "retire",
        _api(
            "POST",
            lambda a: f"/workflows/{a.name}/retire",
            lambda a: {"reason": a.reason},
            writes=True,
        ),
        "retire a workflow: no active deployment, triggers off; running runs finish",
    )
    rt.add_argument("name")
    rt.add_argument("--reason", required=True)
    _writes(rt)
    cli_bundles.register(top, wf)
    cli_git.register(top)
    m = _sub(wf, "migrate", cmd_migrate, f"lift a definition to {API_VERSION} (FA-21)")
    m.add_argument("file")
    m.add_argument("--write", action="store_true")

    rn = top.add_parser("run", help="runs").add_subparsers(dest="action", required=True)
    s = _sub(
        rn,
        "start",
        _api(
            "POST",
            lambda a: "/runs",
            lambda a: {"workflow": a.workflow, "input": _json_arg(a.input)},
            writes=True,
        ),
        "start a run",
    )
    s.add_argument("workflow")
    s.add_argument("--input", help="input as JSON object")
    _writes(s)
    ls = _sub(
        rn,
        "list",
        _api(
            "GET",
            lambda a: "/runs",
            query=lambda a: {
                "workflow": a.workflow,
                "state": a.state,
                "before": a.before,
                "limit": a.limit,
                "key": a.key,
                "error_class": a.error_class,
                "digest": a.digest,
                "stuck": "true" if a.stuck else None,
            },
        ),
        "list runs",
    )
    ls.add_argument("--workflow")
    ls.add_argument("--state")
    ls.add_argument("--key", help="business key or correlation of the run")
    ls.add_argument("--error-class", dest="error_class")
    ls.add_argument("--digest", help="deployment digest (version)")
    ls.add_argument("--stuck", action="store_true", help="only runs the watchdog flagged")
    ls.add_argument("--before", type=int)
    ls.add_argument("--limit", type=int)
    for name, sub, help_ in (("get", "", "show a run"), ("logs", "/logs", "journal and audit")):
        g = _sub(rn, name, _api("GET", _run_path(sub)), help_)
        g.add_argument("run_id", type=int)
    c = _sub(
        rn,
        "cancel",
        _api(
            "POST",
            lambda a: f"/runs/{a.run_id}/cancel",
            lambda a: {"reason": a.reason},
            writes=True,
        ),
        "cancel a run",
    )
    c.add_argument("run_id", type=int)
    c.add_argument("--reason", required=True)
    _writes(c)
    r = _sub(
        rn,
        "retry",
        _api(
            "POST",
            lambda a: f"/runs/{a.run_id}/retry",
            lambda a: {"from": "failed_step"} if a.from_failed_step else None,
            writes=True,
        ),
        "retry from the start or from the failed step",
    )
    r.add_argument("run_id", type=int)
    r.add_argument("--from-failed-step", action="store_true", help="keep what succeeded (AR-30)")
    _writes(r)
    ra = _sub(
        rn,
        "reauth",
        _api("POST", lambda a: f"/runs/{a.run_id}/reauth", writes=True),
        "continue a 'caller' run in needs_reauth with your current sign-in (SE-08)",
    )
    ra.add_argument("run_id", type=int)
    _writes(ra)
    ho = _sub(
        rn,
        "hand-over",
        _api(
            "POST",
            lambda a: f"/runs/{a.run_id}/hand-over",
            lambda a: {"to": a.to, "reason": a.reason},
            writes=True,
        ),
        "hand a 'caller' run in needs_reauth over to another person (SE-08)",
    )
    ho.add_argument("run_id", type=int)
    ho.add_argument("--to", required=True, help="person id of the receiver")
    ho.add_argument("--reason", required=True)
    _writes(ho)
    sv = _sub(
        rn,
        "support-view",
        _api(
            "POST",
            lambda a: f"/runs/{a.run_id}/support-view",
            lambda a: {"reason": a.reason},
            writes=True,
        ),
        "open the payload of a service run for 60 minutes with a reason (SE-55)",
    )
    sv.add_argument("run_id", type=int)
    sv.add_argument("--reason", required=True)
    _writes(sv)
    rv = _sub(
        rn,
        "review",
        _api(
            "POST",
            lambda a: f"/runs/{a.run_id}/review",
            lambda a: {"decision": a.decision, "reason": a.reason},
            writes=True,
        ),
        "decide a run in needs_review",
    )
    rv.add_argument("run_id", type=int)
    rv.add_argument("--decision", required=True, choices=["occurred", "not_occurred", "cancel"])
    rv.add_argument("--reason", required=True)
    _writes(rv)

    pv = top.add_parser("provider", help="providers").add_subparsers(dest="action", required=True)
    _sub(
        pv, "list", _api("GET", lambda a: "/providers", words=cli_words.providers), "list providers"
    )
    ps = _sub(
        pv,
        "show",
        _api("GET", lambda a: f"/providers/{a.name}", words=cli_words.provider),
        "one provider: its state and what workflows can do with it",
    )
    ps.add_argument("name")
    reg = _sub(pv, "register", cmd_register, "register a provider from its manifest file")
    reg.add_argument("manifest")
    reg.add_argument("--endpoint")
    reg.add_argument("--trust", default="operator")
    reg.add_argument("--signing-key", action="append")
    reg.add_argument("--publisher-image", help="image repository of the publisher (SE-96)")
    reg.add_argument("--publisher-key", action="append", help="PEM file of a publisher key")
    reg.add_argument("--image-digest", help="declared image, sha256:<hex>")
    _writes(reg)
    mt = _sub(pv, "maintain", cmd_maintain, "a new image signed by the publisher (SE-96 a)")
    mt.add_argument("manifest")
    mt.add_argument("--image-digest", required=True)
    mt.add_argument("--signature", required=True, help="JSON line of `cosign download signature`")
    _writes(mt)
    mm = _sub(pv, "mcp-manifest", cmd_mcp_manifest, "derive a manifest from an MCP tool list")
    mm.add_argument("server")
    mm.add_argument("url")
    mm.add_argument("--token-file", required=True)
    for verb in ("approve", "reject"):
        dp = _sub(
            pv,
            verb,
            _api(
                "POST",
                lambda a: f"/providers/{a.name}/decision",
                lambda a: {"decision": a.action, "reason": a.reason},
                writes=True,
                words=cli_words.provider_decided,
            ),
            f"{verb} a proposed provider registration",
        )
        dp.add_argument("name")
        dp.add_argument("--reason", required=True)
        _writes(dp)
    ver = _sub(pv, "verify", _api("GET", lambda a: f"/providers/{a.name}/verification"), "verify")
    ver.add_argument("name")
    pt = _sub(pv, "test", cmd_provider_test, "conformance suite (flow-provider-test)")
    pt.add_argument("rest", nargs=argparse.REMAINDER)
    pi = _sub(pv, "init", cmd_provider_init, "a provider repository from the template (OP-107)")
    pi.add_argument("name", help="provider name: lowercase letters, digits, _")
    pi.add_argument("--dir", help="target directory (default: ./<name>-provider)")
    pi.add_argument("--vendor", required=True)
    pi.add_argument("--title")
    pi.add_argument("--license", default="MIT", help="SPDX expression of the provider")
    pi.add_argument("--source", default="https://example.invalid/provider")

    cn = top.add_parser("connection", help="connections, rights of use, secrets").add_subparsers(
        dest="action", required=True
    )
    _sub(cn, "list", _api("GET", lambda a: "/connections"), "list connections")
    cg = _sub(cn, "get", _api("GET", lambda a: f"/connections/{a.name}"), "versions and rights")
    cg.add_argument("name")
    cc = _sub(cn, "create", cmd_connection_create, "propose a connection or a new version")
    cc.add_argument("spec", help="JSON file: name, contract, provider, effect, hosts, ...")
    _writes(cc)
    for verb in ("approve", "reject"):
        cd = _sub(
            cn,
            verb,
            _api(
                "POST",
                lambda a: f"/connections/{a.name}/versions/{a.version}/decision",
                lambda a: {"slot": a.slot, "decision": a.action, "reason": a.reason},
                writes=True,
            ),
            f"{verb} one slot of a connection version",
        )
        cd.add_argument("name")
        cd.add_argument("version", type=int)
        cd.add_argument("--slot", default="admin", choices=["admin", "data_owner"])
        cd.add_argument("--reason", required=True)
        _writes(cd)
    cu = _sub(cn, "usage", _api("GET", lambda a: f"/connections/{a.name}/usage"), "may I use it")
    cu.add_argument("name")
    cr = _sub(
        cn,
        "grant",
        _api(
            "POST",
            lambda a: f"/connections/{a.name}/use-rights",
            lambda a: {"kind": a.kind, "subject": a.subject},
            writes=True,
        ),
        "grant a right of use",
    )
    cr.add_argument("name")
    cr.add_argument("--kind", required=True, choices=["group", "person", "service"])
    cr.add_argument("--subject", required=True)
    _writes(cr)
    cv = _sub(
        cn,
        "revoke",
        _api("POST", lambda a: f"/use-rights/{a.right_id}/revoke", writes=True),
        "revoke a right of use",
    )
    cv.add_argument("right_id", type=int)
    _writes(cv)
    cl = _sub(cn, "secrets", _api("GET", lambda a: f"/connections/{a.name}/secrets"), "names")
    cl.add_argument("name")
    cs = _sub(cn, "set-secret", cmd_set_secret, "set a secret (value from stdin or a file)")
    cs.add_argument("name")
    cs.add_argument("secret")
    cs.add_argument("--from-file", help="read the value from this file instead of stdin")
    _writes(cs)
    cx = _sub(
        cn,
        "delete-secret",
        _api("POST", lambda a: f"/connections/{a.name}/secrets/{a.secret}/delete", writes=True),
        "delete a secret",
    )
    cx.add_argument("name")
    cx.add_argument("secret")
    _writes(cx)

    sb = top.add_parser("subscription", help="subscriptions").add_subparsers(
        dest="action", required=True
    )
    sl = _sub(
        sb,
        "list",
        _api("GET", lambda a: "/subscriptions", query=lambda a: {"provider": a.provider}),
        "list",
    )
    sl.add_argument("--provider")
    sg = _sub(sb, "get", _api("GET", lambda a: f"/subscriptions/{a.id}"), "show one")
    sg.add_argument("id")
    rp = _sub(
        sb,
        "reset-position",
        _api(
            "POST",
            lambda a: f"/subscriptions/{a.id}/reset-position",
            lambda a: {"position": None if a.clear else a.position},
            writes=True,
        ),
        "set or clear the position marker",
    )
    rp.add_argument("id")
    group = rp.add_mutually_exclusive_group(required=True)
    group.add_argument("--position")
    group.add_argument("--clear", action="store_true")
    _writes(rp)

    ev = top.add_parser("event", help="events").add_subparsers(dest="action", required=True)
    el = _sub(
        ev,
        "list",
        _api(
            "GET",
            lambda a: "/events",
            query=lambda a: {"subscription": a.subscription, "before": a.before, "limit": a.limit},
        ),
        "list events",
    )
    el.add_argument("--subscription")
    el.add_argument("--before", type=int)
    el.add_argument("--limit", type=int)
    eg = _sub(ev, "get", _api("GET", lambda a: f"/events/{a.seq}"), "show one")
    eg.add_argument("seq", type=int)
    er = _sub(
        ev, "replay", _api("POST", lambda a: f"/events/{a.seq}/replay", writes=True), "replay"
    )
    er.add_argument("seq", type=int)
    _writes(er)
    ac = top.add_parser("access", help="folders, bindings, simulation").add_subparsers(
        dest="action", required=True
    )
    ab = _sub(
        ac,
        "bindings",
        _api(
            "GET",
            lambda a: "/access/bindings",
            query=lambda a: {"folder": a.folder, "environment": a.environment},
        ),
        "active bindings of a folder",
    )
    ab.add_argument("--folder", default="/")
    ab.add_argument(
        "--environment", help="prod, dev or test; default: the one the installation runs in"
    )
    bd = _sub(
        ac,
        "bind",
        _api(
            "POST",
            lambda a: "/access/bindings",
            lambda a: {
                "kind": a.kind,
                "subject": a.subject,
                "folder": a.folder,
                "role": a.role,
                # Without the option flow-api takes the one it runs in.
                **({"environment": a.environment} if a.environment is not None else {}),
            },
            writes=True,
            words=cli_words.bound,
        ),
        "bind a group, person or service identity to a folder role",
    )
    bd.add_argument("kind", choices=["group", "person", "service"])
    bd.add_argument("subject")
    bd.add_argument("folder")
    bd.add_argument("role", choices=["viewer", "runner", "editor", "reviewer", "support", "owner"])
    bd.add_argument(
        "--environment", help="prod, dev or test; default: the one the installation runs in"
    )
    _writes(bd)
    rk = _sub(
        ac,
        "revoke",
        _api("POST", lambda a: f"/access/bindings/{a.binding_id}/revoke", writes=True),
        "revoke a binding",
    )
    rk.add_argument("binding_id", type=int)
    _writes(rk)
    fo = _sub(
        ac,
        "folder",
        _api("POST", lambda a: "/access/folders", lambda a: {"path": a.path}, writes=True),
        "create a folder",
    )
    fo.add_argument("path")
    _writes(fo)
    si = _sub(
        ac,
        "simulate",
        _api(
            "POST",
            lambda a: "/access/simulate",
            lambda a: {
                "subject": {
                    "person_id": a.person or "",
                    "roles": a.role or [],
                    "groups": a.group or [],
                },
                "target": {
                    "folder": a.folder,
                    "environment": a.environment,
                    "run_person": a.run_person or "",
                    "run_mode": a.run_mode or "",
                },
            },
        ),
        "what may a subject do on a target (SE-36)",
    )
    si.add_argument("--person")
    si.add_argument("--role", action="append", help="realm role, repeatable")
    si.add_argument("--group", action="append", help="group, repeatable")
    si.add_argument("--folder", default="/")
    si.add_argument(
        "--environment", help="prod, dev or test; default: the one the installation runs in"
    )
    si.add_argument("--run-person")
    si.add_argument("--run-mode")

    dl = _sub(
        ac,
        "designations",
        _api("GET", lambda a: "/access/designations", query=lambda a: {"folder": a.folder}),
        "designations for approval slots",
    )
    dl.add_argument("--folder", default="/")
    dg = _sub(
        ac,
        "designate",
        _api(
            "POST",
            lambda a: "/access/designations",
            lambda a: {"kind": a.kind, "person": a.person, "folder": a.folder},
            writes=True,
        ),
        "designate a data owner of a folder or the data protection officer (folder /)",
    )
    dg.add_argument("kind", choices=["data_owner", "dpo", "works_council"])
    dg.add_argument("person")
    dg.add_argument("folder")
    _writes(dg)
    ud = _sub(
        ac,
        "undesignate",
        _api("POST", lambda a: f"/access/designations/{a.designation_id}/revoke", writes=True),
        "revoke a designation",
    )
    ud.add_argument("designation_id", type=int)
    _writes(ud)
    _sub(
        ac,
        "delegations",
        _api("GET", lambda a: "/access/delegations"),
        "your active delegations, as delegator or deputy (SE-28)",
    )
    de = _sub(
        ac,
        "delegate",
        _api(
            "POST",
            lambda a: "/access/delegations",
            lambda a: {"delegate": a.delegate, "folder": a.folder, "until": a.until,
                       "reason": a.reason}
            | ({"delegator": a.delegator} if a.delegator else {}),
            writes=True,
        ),
        "name your deputy for a folder, at most the deputy period (SE-28)",
    )  # fmt: skip
    de.add_argument("delegate", help="person id of the deputy")
    de.add_argument("folder")
    de.add_argument("--until", required=True, help="end, ISO 8601 with time zone")
    de.add_argument("--reason", required=True)
    de.add_argument("--delegator", help="flow-admin: the designated person without deputy")
    _writes(de)
    ed = _sub(
        ac,
        "end-delegation",
        _api("POST", lambda a: f"/access/delegations/{a.delegation_id}/end", writes=True),
        "end a delegation",
    )
    ed.add_argument("delegation_id", type=int)
    _writes(ed)
    rd = _sub(
        ac,
        "renew-delegation",
        _api(
            "POST",
            lambda a: f"/access/delegations/{a.delegation_id}/renew",
            lambda a: {"until": a.until},
            writes=True,
        ),
        "renew a delegation, at most the deputy period from now (SE-28)",
    )
    rd.add_argument("delegation_id", type=int)
    rd.add_argument("--until", required=True, help="new end, ISO 8601 with time zone")
    _writes(rd)
    _sub(
        ac,
        "tasks",
        _api(
            "GET",
            lambda a: "/access/directory/tasks",
            query=lambda a: {"all": a.all} if a.all else {},
        ),
        "follow-up tasks of locked persons (SE-26)",
    ).add_argument("--all", action="store_const", const="true", help="also done tasks")
    td = _sub(
        ac,
        "task-done",
        _api(
            "POST",
            lambda a: f"/access/directory/tasks/{a.task_id}/done",
            body=lambda a: {"note": a.note},
            writes=True,
        ),
        "mark a follow-up task as done",
    )
    td.add_argument("task_id", type=int)
    td.add_argument("--note", required=True)
    _writes(td)
    _sub(
        ac,
        "host-locks",
        _api("GET", lambda a: "/access/directory/host-locks"),
        "locks set on the host during an IdP outage",
    )
    hl = _sub(
        ac,
        "lift-lock",
        _api(
            "POST",
            lambda a: f"/access/directory/host-locks/{a.action_id}/lift",
            body=lambda a: {"reason": a.reason},
            writes=True,
        ),
        "lift a host lock once the IdP is back",
    )
    hl.add_argument("action_id", type=int)
    hl.add_argument("--reason", required=True)
    _writes(hl)
    recert = ac.add_parser("recert", help="recertification of rights (SE-29)").add_subparsers(
        dest="recert", required=True
    )
    _sub(
        recert,
        "list",
        _api(
            "GET",
            lambda a: "/access/recertification",
            query=lambda a: {"state": a.state} if a.state else {},
        ),
        "rights with due date and state",
    ).add_argument("--state", choices=["ok", "due", "grace", "overdue"])
    _writes(
        _sub(
            recert,
            "start",
            _api(
                "POST",
                lambda a: "/access/recertification/campaigns",
                body=lambda a: {},
                writes=True,
            ),
            "start a campaign over the rights due or overdue",
        )
    )
    rcc: argparse.ArgumentParser = _sub(
        recert,
        "confirm",
        _api(
            "POST",
            lambda a: f"/access/recertification/{a.kind}/{a.ref}/confirm",
            body=lambda a: {"note": a.note or ""},
            writes=True,
        ),
        "confirm one right",
    )
    rcc.add_argument("kind", choices=["binding", "use_right", "delegation"])
    rcc.add_argument("ref", type=int)
    rcc.add_argument("--note", help="for a service identity: its source owner")
    _writes(rcc)
    sr = _sub(
        ac,
        "support-report",
        _api("GET", lambda a: "/support-views", query=lambda a: {"month": a.month}),
        "monthly report of support views (SE-55)",
    )
    sr.add_argument("--month", help="YYYY-MM, default this month")

    bg = top.add_parser("breakglass", help="break-glass in Flow (SE-27)").add_subparsers(
        dest="action", required=True
    )
    _sub(bg, "list", _api("GET", lambda a: "/breakglass"), "activations")
    ba = _sub(
        bg,
        "activate",
        _api(
            "POST",
            lambda a: "/breakglass",
            lambda a: {"reason": a.reason, "minutes": a.minutes},
            writes=True,
        ),
        "activate break-glass with a reason, at most 240 minutes",
    )
    ba.add_argument("--reason", required=True)
    ba.add_argument("--minutes", type=int, default=60)
    _writes(ba)
    bc = _sub(
        bg,
        "confirm",
        _api(
            "POST",
            lambda a: f"/breakglass/{a.activation_id}/confirm",
            lambda a: {"reason": a.reason},
            writes=True,
        ),
        "confirm access to payloads (a second person while four eyes are on)",
    )
    bc.add_argument("activation_id", type=int)
    bc.add_argument("--reason", required=True)
    _writes(bc)
    be = _sub(
        bg,
        "end",
        _api("POST", lambda a: f"/breakglass/{a.activation_id}/end", writes=True),
        "end your activation",
    )
    be.add_argument("activation_id", type=int)
    _writes(be)

    rl = top.add_parser("release", help="releases and approval").add_subparsers(
        dest="action", required=True
    )
    su = _sub(rl, "submit", cmd_submit, "submit a definition for approval")
    su.add_argument("file")
    su.add_argument("--express", action="store_true", help="express path up to level H (SE-56 d)")
    su.add_argument("--note", help="one line about the change, kept with the new version")
    su.add_argument("--identity", type=identity_arg, help=_IDENTITY_HELP)
    _writes(su)
    rli = _sub(
        rl,
        "list",
        _api(
            "GET",
            lambda a: "/releases",
            query=lambda a: {"workflow": a.workflow, **({"overdue": "true"} if a.overdue else {})},
        ),
        "releases, newest first",
    )
    rli.add_argument("--workflow")
    rli.add_argument(
        "--overdue", action="store_true", help="only due items: overdue reviews, escalated slots"
    )
    rg = _sub(rl, "get", _api("GET", lambda a: f"/releases/{a.release_id}"), "one release")
    rg.add_argument("release_id", type=int)
    for verb in ("approve", "reject"):
        rd = _sub(
            rl,
            verb,
            _api(
                "POST",
                lambda a: f"/releases/{a.release_id}/decision",
                lambda a: (
                    {"slot": a.slot, "decision": a.action}
                    | ({"on_behalf_of": a.on_behalf_of} if a.on_behalf_of else {})
                ),
                writes=True,
            ),
            f"{verb} one slot of a release",
        )
        rd.add_argument("release_id", type=int)
        rd.add_argument(
            "--slot",
            default="reviewer",
            choices=["reviewer", "data_owner", "dpo", "works_council", "service_account"],
        )
        rd.add_argument("--on-behalf-of", help="person you stand in for (SE-28)")
        _writes(rd)
    rc = _sub(
        rl,
        "confirm",
        _api(
            "POST",
            lambda a: f"/releases/{a.release_id}/confirm",
            lambda a: {"decision": "reject" if a.reject else "approve"},
            writes=True,
        ),
        "confirm (or --reject) a promotion that needs no release approval here",
    )
    rc.add_argument("release_id", type=int)
    rc.add_argument("--reject", action="store_true")
    _writes(rc)
    ra = _sub(
        rl,
        "activate",
        _api("POST", lambda a: f"/releases/{a.release_id}/activate", writes=True),
        "activate an approved release",
    )
    ra.add_argument("release_id", type=int)
    _writes(ra)
    rv = _sub(
        rl,
        "evaluate",
        _api("POST", lambda a: f"/releases/{a.release_id}/evaluation", lambda a: {}, writes=True),
        "request the test-set run of the language-model steps (ADR 0083)",
    )
    rv.add_argument("release_id", type=int)
    _writes(rv)
    rr = _sub(
        rl,
        "evaluation",
        _api("GET", lambda a: f"/releases/{a.release_id}/evaluation"),
        "latest test-set run of a release",
    )
    rr.add_argument("release_id", type=int)
    re_ = _sub(
        rl,
        "evidence",
        _api("GET", lambda a: f"/releases/{a.release_id}/evidence"),
        "approval evidence of a release",
    )
    re_.add_argument("release_id", type=int)

    sw = _sub(
        top,
        "switch",
        _api(
            "POST",
            lambda a: "/switches",
            lambda a: {"scope": a.scope, "on": a.state == "on", "reason": a.reason},
            writes=True,
        ),
        "kill switch: folder:/path, workflow:name; under break-glass also global,"
        " provider:name, capability:name",
    )
    sw.add_argument("scope")
    sw.add_argument("state", choices=["on", "off"])
    sw.add_argument("--reason", required=True)
    _writes(sw)
    _sub(
        top,
        "stopped",
        _api("GET", lambda a: "/switches"),
        "is Flow stopped by the platform halt or the global kill switch (ADR 0134)",
    )
    cli_authoring.register(top)
    # Links of add-ons and the catalogue of usable types (ADR 0115).
    from papaia_flow_services import cli_links  # noqa: PLC0415 - it builds on this module

    link = cli_links.register(top)
    # Notifications, settings, quotas, bulk runs and dry runs (ADR 0118).
    from papaia_flow_services import cli_operations  # noqa: PLC0415 - it builds on this module

    cli_operations.register(top, wf, rn, link)
    from papaia_flow_services import cli_person  # noqa: PLC0415 - it builds on this module

    cli_person.register(top)
    return p


def main(
    argv: Sequence[str] | None = None,
    *,
    out: TextIO | None = None,
    err: TextIO | None = None,
    http: Callable[[argparse.Namespace], httpx.Client] | None = None,
) -> int:
    out, err = out or sys.stdout, err or sys.stderr
    parser = build_parser()
    try:
        args = parser.parse_args(argv)
    except SystemExit as exc:
        return int(exc.code or 0) and USAGE
    try:
        status: int = args.func(args, Context(args, out, err, http))
    except CliError as exc:
        # Every error ends here: no part of it may steer the terminal.
        err.write("\n".join(cli_words.printable(line) for line in str(exc).split("\n")) + "\n")
        return exc.status
    return status


def run() -> None:  # pragma: no cover - console script
    raise SystemExit(main())


if __name__ == "__main__":  # pragma: no cover
    run()
