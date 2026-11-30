"""SE-10 over API and CLI: every cell of the rights matrix (M2 WP4).

For every action of part 3.3 and every realm role (plus ``flow-deployer`` and
``flow-breakglass``) one positive and one negative case, each over the REST
API and over the command line ``flow``:

* a cell with a rule: positive with the folder role of the rule on ``/demo``
  and a target inside the reach; negative outside the reach (another person's
  run, a run not in service mode, a workflow of someone else) or, for a
  folder reach, without the binding; for an installation reach the same
  request without the role;
* a cell without a rule: the role with ``owner`` on ``/demo`` is refused.

"Allowed" means the request passed the access check: the answer is neither
403 nor 404 (a state conflict after the check, 409, counts as allowed and is
reported with its code). "Refused" is 403 or 404 (an object out of sight is
not found, SE-16). A cell whose operation does not exist yet is reported as
open with the work package that brings it.

``make test-matrix`` writes the report to ``docs/m2/raw/matrix-report.md``
(``FLOW_MATRIX_REPORT``). Needs ``FLOW_TEST_DSN``.
"""

from __future__ import annotations

import asyncio
import contextlib
import io
import json
import os
import re
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx
from api_support import HELLO, ApiRig, api_rig, auth
from contract_support import manifest
from engine_support import dsn, run  # noqa: F401 - fixture

from papaia_flow_access.matrix import BREAKGLASS_RULES, DEPLOYER_RULES, MATRIX, Action, Reach, Rule
from papaia_flow_access.model import FolderRole, RealmRole, SubjectKind
from papaia_flow_definition.validator import validate_text
from papaia_flow_engine.interface import RunStart
from papaia_flow_engine.run_identity import for_run
from papaia_flow_services import cli
from papaia_flow_services.api import PREFIX
from papaia_flow_services.api_store import Deployments
from papaia_flow_services.connections import ConnectionSpec, ConnectionStore, UseRights
from papaia_flow_services.service_accounts import ServiceAccountError, ServiceAccountRights

ROLES = (
    RealmRole.USER,
    RealmRole.AUTHOR,
    RealmRole.REVIEWER,
    RealmRole.OPERATOR,
    RealmRole.AUDITOR,
    RealmRole.ADMIN,
)
REFUSED = (403, 404)

# Cells whose operation comes with a later work package.
OPEN: dict[Action, str] = {
    Action.CONFIRM_CONNECTION_USE: (
        "approval of a release beyond the author ceiling (reviewer slot, ADR 0048, ADR 0052)"
    ),
}
# Positive cases that need a fact a later work package brings.
OPEN_POSITIVE: dict[tuple[Action, RealmRole], str] = {}


@dataclass
class Who:
    """A test principal: one realm role, its own person and group."""

    role: str
    name: str
    service: bool = False

    @property
    def person(self) -> str:
        return "" if self.service else f"P-{self.name}"

    @property
    def group(self) -> str:
        return f"/matrix/{self.name}"

    def headers(self, key: bool = False) -> dict[str, str]:
        roles = (self.role,) if self.role else ("flow-user",)
        return auth(
            *roles,
            sub=self.name,
            person=self.person,
            groups=() if self.service else (self.group,),
            key=str(uuid.uuid4()) if key else None,
        )


@dataclass
class Result:
    status: int
    payload_view: str | None = None

    @property
    def allowed(self) -> bool:
        return self.status not in REFUSED


@dataclass
class Line:
    action: str
    role: str
    rule: str
    path: str
    positive: str
    negative: str
    ok: bool


@dataclass
class Matrix:
    rig: ApiRig
    tmp: Path
    loop: asyncio.AbstractEventLoop
    digest: str = ""
    sub_id: str = "s1"
    lines: list[Line] = field(default_factory=list)
    n: int = 0

    # -- setup ------------------------------------------------------------------------

    def who(self, role: str, service: bool = False) -> Who:
        self.n += 1
        return Who(role, f"m{self.n}", service)

    async def bind(self, who: Who, role: FolderRole) -> None:
        kind = SubjectKind.SERVICE if who.service else SubjectKind.GROUP
        subject = who.name if who.service else who.group
        await self.rig.api.access.bind(kind, subject, "/demo", role, "dev", "rig")
        # The folder role is what a cell checks; the account of HELLO stays
        # choosable for whoever is bound (ADR 0152).
        with contextlib.suppress(ServiceAccountError):
            await ServiceAccountRights(self.rig.env.pool).grant(
                "svc-flow-demo", "use", kind.value, subject, "dev", actor="rig"
            )

    async def activate(self, who: Who) -> None:
        """Break-glass for ``who`` with the confirmation of a second person."""
        made = await self.rig.http.post(
            PREFIX + "/breakglass",
            json={"reason": "matrix", "minutes": 30},
            headers=who.headers(key=True),
        )
        assert made.status_code == 201, made.text  # noqa: S101, PLR2004
        confirmed = await self.rig.http.post(
            PREFIX + f"/breakglass/{made.json()['id']}/confirm",
            json={"reason": "matrix"},
            headers=auth("flow-admin", sub="adm", key=str(uuid.uuid4())),
        )
        assert confirmed.status_code == 200, confirmed.text  # noqa: S101, PLR2004

    async def run_of(self, person: str, mode: str = "service", finished: bool = False) -> int:
        start = RunStart(
            workflow="hello",
            folder="demo",
            deployment_digest=self.digest,
            input={"id": str(uuid.uuid4()), "data": {"secret": "x" * 40}},
            started_by=person,
            run_mode=mode,
            identity=for_run(
                "manual", mode, service_account="svc-flow-demo", person=person, initiator_sub=person
            ),
        )
        run_id = await self.rig.env.layer.start(start)
        if finished:
            await self.rig.env.layer.cancel(run_id, actor="rig", reason="matrix")
        return run_id

    # -- paths ------------------------------------------------------------------------

    async def api(
        self, who: Who, method: str, path: str, body: Any = None, writes: bool = False
    ) -> Result:
        resp = await self.rig.http.request(
            method, PREFIX + path, json=body, headers=who.headers(key=writes)
        )
        view = None
        if resp.status_code == 200 and method == "GET" and path.startswith("/runs/"):  # noqa: PLR2004
            view = resp.json().get("payload_view")
        return Result(resp.status_code, view)

    async def cli(self, who: Who, *argv: str) -> Result:
        loop = self.loop
        rig = self.rig

        class Bridge(httpx.BaseTransport):
            def handle_request(self, request: httpx.Request) -> httpx.Response:
                async def send() -> httpx.Response:
                    answer = await rig.http.request(
                        request.method,
                        str(request.url),
                        content=request.read(),
                        headers=dict(request.headers),
                    )
                    return httpx.Response(
                        answer.status_code, headers=answer.headers, content=answer.content
                    )

                return asyncio.run_coroutine_threadsafe(send(), loop).result(timeout=30)

        def make(_args: Any) -> httpx.Client:
            return httpx.Client(transport=Bridge(), base_url="http://flow", headers=who.headers())

        def call() -> tuple[int, str, str]:
            out, err = io.StringIO(), io.StringIO()
            status = cli.main(["--lang", "en", *argv], out=out, err=err, http=make)
            return status, out.getvalue(), err.getvalue()

        status, out, err = await asyncio.to_thread(call)
        if status == 0:
            parsed = json.loads(out) if out.strip() else {}
            view = parsed.get("payload_view") if isinstance(parsed, dict) else None
            return Result(200, view)
        # The command line prints the code; map it back to the HTTP class.
        found = re.search(r"\bFLOW-[A-Z-]+[A-Z]\b", err)
        code = found.group(0) if found else ""
        if code == "FLOW-API-NOT-FOUND":
            return Result(404)
        if code.startswith(("FLOW-ACCESS-", "FLOW-API-FORBIDDEN")):
            return Result(403)
        return Result(409 if code in {"FLOW-API-CONFLICT", "FLOW-API-NOT-ACTIVE"} else 400)

    def file(self, name: str, text: str) -> str:
        path = self.tmp / name
        path.write_text(text, encoding="utf-8")
        return str(path)


Probe = Callable[[Matrix, Who, str, bool], Awaitable[Result]]
RunProbe = Callable[[Matrix, Who, str, bool, Rule | None], Awaitable[Result]]
OnRun = Callable[[Matrix, Who, int, str], Awaitable[Result]]


async def _view_workflow(m: Matrix, who: Who, path: str, inside: bool) -> Result:
    if path == "api":
        return await m.api(who, "GET", "/workflows/hello")
    return await m.cli(who, "workflow", "get", "hello")


async def _start(m: Matrix, who: Who, path: str, inside: bool) -> Result:
    if path == "api":
        return await m.api(who, "POST", "/runs", {"workflow": "hello"}, writes=True)
    return await m.cli(who, "run", "start", "hello")


async def _draft(m: Matrix, who: Who, path: str, inside: bool) -> Result:
    if path == "api":
        body = {"definition": HELLO, "state": "draft"}
        return await m.api(who, "POST", "/workflows", body, writes=True)
    return await m.cli(who, "workflow", "apply", "--draft", m.file(f"{who.name}.yaml", HELLO))


_N = iter(range(1, 100_000))


def _variant(name: str = "trig") -> str:
    """A definition of its own workflow with a new behaviour digest."""
    return HELLO.replace("name: hello", f"name: {name}").replace(
        "duration: 1h", f"duration: {next(_N)}h"
    )


async def _submitted(m: Matrix) -> int:
    answer = await m.rig.http.post(
        PREFIX + "/releases",
        json={"definition": _variant()},
        headers=auth("flow-admin", sub="adm", key=str(uuid.uuid4())),
    )
    assert answer.status_code == 201, answer.text  # noqa: PLR2004, S101
    release_id: int = answer.json()["id"]
    return release_id


async def _approve(m: Matrix, who: Who, path: str, inside: bool) -> Result:
    release_id = await _submitted(m)
    if path == "api":
        body = {"slot": "reviewer", "decision": "approve"}
        return await m.api(who, "POST", f"/releases/{release_id}/decision", body, True)
    return await m.cli(who, "release", "approve", str(release_id), "--slot", "reviewer")


def _bundle(text: str) -> dict[str, Any]:
    """A bundle of the same workflow from environment ``test`` (AR-37)."""
    return {
        "kind": "FlowBundle",
        "workflow": "hello",
        "environment": "test",
        "definition": text,
        "definition_digest": validate_text(text).definition_digest,
    }


async def _execute_promotion(m: Matrix, who: Who, path: str, inside: bool) -> Result:
    bundle = _bundle(HELLO.replace("duration: 1h", f"duration: {next(_N)}h"))
    if path == "api":
        return await m.api(who, "POST", "/promotions", bundle, True)
    return await m.cli(
        who, "workflow", "promote", m.file(f"{who.name}-bundle.json", json.dumps(bundle))
    )


async def _confirm_promotion(m: Matrix, who: Who, path: str, inside: bool) -> Result:
    # A cosmetic change of the active workflow: no release here, but a
    # promotion still needs the confirmation (slot confirm).
    text = HELLO.replace("  folder: demo\n", f"  folder: demo\n  title: Hello {next(_N)}\n")
    answer = await m.rig.http.post(
        PREFIX + "/promotions",
        json=_bundle(text),
        headers=auth("flow-admin", sub="adm", key=str(uuid.uuid4())),
    )
    assert answer.status_code == 201, answer.text  # noqa: PLR2004, S101
    release_id = answer.json()["id"]
    if path == "api":
        body = {"decision": "approve"}
        return await m.api(who, "POST", f"/releases/{release_id}/confirm", body, True)
    return await m.cli(who, "release", "confirm", str(release_id))


async def _evidence(m: Matrix, who: Who, path: str, inside: bool) -> Result:
    release = await m.rig.approve(_variant())
    assert release is not None  # noqa: S101
    if path == "api":
        return await m.api(who, "GET", f"/releases/{release['id']}/evidence")
    return await m.cli(who, "release", "evidence", str(release["id"]))


async def _bound_on_demo(m: Matrix, who: Who) -> bool:
    subject = who.name if who.service else who.group
    return any(b.subject == subject for b in await m.rig.api.access.bindings("/demo", "dev"))


async def _private_g(m: Matrix, who: Who) -> str:
    """A workflow of level G in a private folder (SE-13): the folder of the
    caller when it holds a binding, else a folder of someone else."""
    folder = f"/g{next(_N)}"
    await m.rig.api.access.create_folder(folder, actor="rig")
    owner = who.person if await _bound_on_demo(m, who) and who.person else "P-somebody-else"
    await m.rig.api.access.bind(SubjectKind.PERSON, owner, folder, FolderRole.OWNER, "dev", "rig")
    return (
        _variant(f"g{next(_N)}")
        .replace("folder: demo", f"folder: {folder[1:]}")
        .replace("{mode: service, identity: svc-flow-demo}", "{mode: caller}")
        # A caller run cannot wait (ADR 0011).
        .replace("type: wait@1\n      duration:", "type: set@1\n      values: {n:")
        .replace("h\n    - id: done", "}\n    - id: done")
    )


async def _set_trigger(m: Matrix, who: Who, path: str, inside: bool, rule: Rule | None) -> Result:
    """Activation: authors only for level G (self approval), operators and
    administrators for an approved release."""
    if rule is not None and rule.reach is Reach.STAGE_G:
        text = await _private_g(m, who)
        if path == "api":
            body = {"definition": text, "state": "active"}
            return await m.api(who, "POST", "/workflows", body, writes=True)
        return await m.cli(who, "workflow", "apply", m.file(f"{who.name}-g.yaml", text))
    release = await m.rig.approve(_variant())
    assert release is not None  # noqa: S101
    if path == "api":
        return await m.api(who, "POST", f"/releases/{release['id']}/activate", None, True)
    return await m.cli(who, "release", "activate", str(release["id"]))


def _run_mode(rule: Rule | None, inside: bool) -> str:
    if rule is not None and rule.reach is Reach.SERVICE_RUN and not inside:
        return "caller"
    return "service"


def _run_person(who: Who, rule: Rule | None, inside: bool) -> str:
    own = rule is not None and rule.reach is Reach.OWN_RUN
    return who.person if (inside or not own) else "P-somebody-else"


def _runs(finished: bool) -> Callable[[OnRun], RunProbe]:
    def wrap(call: OnRun) -> RunProbe:
        async def probe(m: Matrix, who: Who, path: str, inside: bool, rule: Rule | None) -> Result:
            run_id = await m.run_of(
                _run_person(who, rule, inside), _run_mode(rule, inside), finished
            )
            return await call(m, who, run_id, path)

        return probe

    return wrap


@_runs(finished=False)
async def _cancel(m: Matrix, who: Who, run_id: int, path: str) -> Result:
    if path == "api":
        return await m.api(who, "POST", f"/runs/{run_id}/cancel", {"reason": "matrix"}, True)
    return await m.cli(who, "run", "cancel", str(run_id), "--reason", "matrix")


@_runs(finished=True)
async def _retry(m: Matrix, who: Who, run_id: int, path: str) -> Result:
    if path == "api":
        return await m.api(who, "POST", f"/runs/{run_id}/retry", None, True)
    return await m.cli(who, "run", "retry", str(run_id))


@_runs(finished=False)
async def _metadata(m: Matrix, who: Who, run_id: int, path: str) -> Result:
    if path == "api":
        return await m.api(who, "GET", f"/runs/{run_id}")
    return await m.cli(who, "run", "get", str(run_id))


async def _payload(m: Matrix, who: Who, path: str, inside: bool, rule: Rule | None) -> Result:
    result = await _metadata(m, who, path, inside, rule)
    # The run is visible, but the payload is not shown: refused.
    if result.allowed and result.payload_view in (None, "withheld"):
        return Result(403, result.payload_view)
    return result


async def _metadata_of(m: Matrix, who: Who, run_id: int, path: str) -> Result:
    if path == "api":
        return await m.api(who, "GET", f"/runs/{run_id}")
    return await m.cli(who, "run", "get", str(run_id))


async def _service_payload(
    m: Matrix, who: Who, path: str, inside: bool, rule: Rule | None
) -> Result:
    """The service payload right gives the full payload of a run of someone
    else in service mode; a redacted view comes from another right."""
    run_id = await m.run_of("P-somebody-else", _run_mode(rule, inside))
    if inside and rule is not None and rule.folder_role is FolderRole.SUPPORT:
        # SE-55: the support view is opened with a reason first (ADR 0060).
        if path == "api":
            body = {"reason": "matrix"}
            opened = await m.api(who, "POST", f"/runs/{run_id}/support-view", body, True)
        else:
            opened = await m.cli(who, "run", "support-view", str(run_id), "--reason", "matrix")
        if not opened.allowed:
            return opened
    result = await _metadata_of(m, who, run_id, path)
    if result.allowed and result.payload_view != "full":
        return Result(403, result.payload_view)
    return result


@_runs(finished=False)
async def _review(m: Matrix, who: Who, run_id: int, path: str) -> Result:
    body = {"decision": "cancel", "reason": "matrix"}
    if path == "api":
        return await m.api(who, "POST", f"/runs/{run_id}/review", body, True)
    return await m.cli(
        who, "run", "review", str(run_id), "--decision", "cancel", "--reason", "matrix"
    )


async def _register(m: Matrix, who: Who, path: str, inside: bool) -> Result:
    name = f"p{who.name}"
    if path == "api":
        return await m.api(who, "POST", "/providers", {"manifest": manifest(name=name)}, True)
    return await m.cli(
        who, "provider", "register", m.file(f"{name}.json", json.dumps(manifest(name=name)))
    )


async def _approve_provider(m: Matrix, who: Who, path: str, inside: bool) -> Result:
    """A registration proposed by another person; the decision is the probe."""
    name = f"q{who.name}"
    await m.rig.registry.register(manifest(name=name), state="proposed", registered_by="P-adm")
    if path == "api":
        body = {"decision": "approve", "reason": "matrix"}
        return await m.api(who, "POST", f"/providers/{name}/decision", body, True)
    return await m.cli(who, "provider", "approve", name, "--reason", "matrix")


_SPEC = {
    "contract": "sql@1",
    "provider": "sql",
    "effect": "read",
    "hosts": ["db.internal"],
    "data_class": "internal",
}


async def _create_connection(m: Matrix, who: Who, path: str, inside: bool) -> Result:
    body = {**_SPEC, "name": f"c-{who.name}"}
    if path == "api":
        return await m.api(who, "POST", "/connections", body, True)
    return await m.cli(who, "connection", "create", m.file(f"c-{who.name}.json", json.dumps(body)))


async def _use_connection(m: Matrix, who: Who, path: str, inside: bool) -> Result:
    """``crm`` is approved in the setup; inside the reach the person has a
    right of use."""
    if inside and who.person:
        await UseRights(m.rig.env.pool).grant("crm", "person", who.person, "dev", actor="rig")
    if path == "api":
        return await m.api(who, "GET", "/connections/crm/usage")
    return await m.cli(who, "connection", "usage", "crm")


async def _kill(m: Matrix, who: Who, path: str, inside: bool, rule: Rule | None) -> Result:
    if rule is not None and rule.reach is Reach.OWN_WORKFLOW and inside:
        await Deployments(m.rig.env.pool).add(
            workflow="hello",
            folder="demo",
            state="draft",
            definition=HELLO,
            definition_digest=m.digest,
            deployment_digest=None,
            lock=None,
            capabilities=[],
            actor=who.person,
        )
    if path == "api":
        result = await m.api(
            who, "POST", "/switches", {"scope": "workflow:hello", "on": True, "reason": "m"}, True
        )
    else:
        result = await m.cli(who, "switch", "workflow:hello", "on", "--reason", "m")
    await m.rig.env.layer.set_kill_switch("workflow:hello", False)
    return result


async def _audit(m: Matrix, who: Who, path: str, inside: bool) -> Result:
    if path == "api":
        body = {"subject": {"roles": ["flow-user"]}, "target": {"folder": "/demo"}}
        return await m.api(who, "POST", "/access/simulate", body)
    return await m.cli(who, "access", "simulate", "--role", "flow-user", "--folder", "/demo")


async def _bindings(m: Matrix, who: Who, path: str, inside: bool) -> Result:
    if path == "api":
        return await m.api(who, "GET", "/access/bindings?folder=/demo&environment=dev")
    return await m.cli(who, "access", "bindings", "--folder", "/demo", "--environment", "dev")


def _plain(probe: Probe) -> RunProbe:
    async def call(m: Matrix, who: Who, path: str, inside: bool, rule: Rule | None) -> Result:
        return await probe(m, who, path, inside)

    return call


PROBES: dict[Action, RunProbe] = {
    Action.VIEW_WORKFLOW: _plain(_view_workflow),
    Action.START_WORKFLOW: _plain(_start),
    Action.EDIT_DRAFT: _plain(_draft),
    Action.APPROVE_RELEASE: _plain(_approve),
    Action.CONFIRM_PROMOTION: _plain(_confirm_promotion),
    Action.EXECUTE_PROMOTION: _plain(_execute_promotion),
    Action.VIEW_APPROVAL_EVIDENCE: _plain(_evidence),
    Action.SET_TRIGGER: _set_trigger,
    Action.CANCEL_RUN: _cancel,
    Action.RETRY_RUN: _retry,
    Action.VIEW_RUN_METADATA: _metadata,
    Action.VIEW_RUN_PAYLOAD: _payload,
    Action.VIEW_SERVICE_PAYLOAD: _service_payload,
    Action.REGISTER_PROVIDER: _plain(_register),
    Action.APPROVE_PROVIDER: _plain(_approve_provider),
    Action.CREATE_CONNECTION: _plain(_create_connection),
    Action.USE_CONNECTION: _plain(_use_connection),
    Action.KILL_SWITCH: _kill,
    Action.AUDIT: _plain(_audit),
    Action.MANAGE_BINDINGS: _plain(_bindings),
    Action.RESOLVE_REVIEW: _review,
}


def _describe(rule: Rule | None) -> str:
    if rule is None:
        return "-"
    role = f" {rule.folder_role.value}" if rule.folder_role else ""
    extra = " redacted" if rule.redacted else ""
    return f"{rule.reach.value}{role}{extra}"


def _show(result: Result | None, expect_allowed: bool) -> tuple[str, bool]:
    if result is None:
        return "-", True
    word = "allowed" if result.allowed else "refused"
    view = f", payload {result.payload_view}" if result.payload_view else ""
    return f"{word} ({result.status}{view})", result.allowed == expect_allowed


async def _cell(m: Matrix, action: Action, role: str, rule: Rule | None, service: bool) -> None:
    probe = PROBES.get(action)
    for path in ("api", "cli"):
        if probe is None:
            note = f"open: {OPEN.get(action, 'no operation')}"
            m.lines.append(Line(action.value, role, _describe(rule), path, note, note, True))
            continue
        positive_note = OPEN_POSITIVE.get((action, RealmRole(role)))
        positive: Result | None = None
        if rule is not None and positive_note is None and role != RealmRole.BREAKGLASS:
            who = m.who(role, service)
            if rule.folder_role is not None:
                await m.bind(who, rule.folder_role)
            positive = await probe(m, who, path, True, rule)
        elif rule is not None and role == RealmRole.BREAKGLASS:
            # SE-27: activated in Flow, payloads confirmed by a second person.
            who = m.who(role, service)
            await m.activate(who)
            positive = await probe(m, who, path, True, rule)
        # Negative: outside the reach, without the binding, or without the role.
        if rule is not None and role == RealmRole.BREAKGLASS:
            # The realm role alone grants nothing without an activation (SE-27).
            negative = await probe(m, m.who(role, service), path, True, rule)
        elif rule is None:
            who = m.who(role, service)
            await m.bind(who, FolderRole.OWNER)
            negative = await probe(m, who, path, True, None)
        elif rule.reach is Reach.INSTALLATION:
            who = m.who("", service)
            negative = await probe(m, who, path, True, rule)
        elif rule.reach in (Reach.FOLDER, Reach.STAGE_G, Reach.USE_RIGHT):
            negative = await probe(m, m.who(role, service), path, True, rule)
        else:
            who = m.who(role, service)
            assert rule.folder_role is not None  # noqa: S101
            await m.bind(who, rule.folder_role)
            negative = await probe(m, who, path, False, rule)
        pos_text, pos_ok = _show(positive, True)
        if positive is not None and rule is not None and action is Action.VIEW_RUN_PAYLOAD:
            # SE-17: the acting person sees the payload, authors and reviewers a redacted view.
            pos_ok = pos_ok and positive.payload_view == ("redacted" if rule.redacted else "full")
        if positive is None and rule is not None:
            pos_text = "open: " + (positive_note or "no positive case")
        neg_text, neg_ok = _show(negative, False)
        m.lines.append(
            Line(action.value, role, _describe(rule), path, pos_text, neg_text, pos_ok and neg_ok)
        )


async def _setup(m: Matrix) -> None:
    access = m.rig.api.access
    await access.create_folder("/demo", actor="rig")
    for person in ("P-adm", "P-adm2"):
        await access.bind(SubjectKind.PERSON, person, "/demo", FolderRole.OWNER, "dev", "rig")
    store = ConnectionStore(m.rig.env.pool)
    await store.create(ConnectionSpec.parse({**_SPEC, "name": "crm", "folder": "/demo"}), actor="a")
    await store.decide(
        "crm", 1, slot="admin", person="P-b", approve=True, reason="rig", may_decide=True
    )
    m.digest = (await m.rig.apply())["deployment_digest"]
    await m.rig.event(m.digest)


def _report(lines: list[Line]) -> str:
    out = [
        "# Rights matrix over API and CLI (SE-10)",
        "",
        "Written by `make test-matrix` (`packages/flow-services/tests/test_matrix_report.py`).",
        "One line per cell of part 3.3 and path; `allowed`/`refused` with the HTTP status.",
        "Rule: reach and folder role of the cell; `-` is no right.",
        "",
        "| Action | Role | Rule | Path | Positive | Negative | Result |",
        "|---|---|---|---|---|---|---|",
    ]
    out += [
        f"| {ln.action} | {ln.role} | {ln.rule} | {ln.path} | {ln.positive} | {ln.negative}"
        f" | {'pass' if ln.ok else 'FAIL'} |"
        for ln in lines
    ]
    total = len(lines)
    passed = sum(ln.ok for ln in lines)
    opened = sum("open" in ln.positive for ln in lines)
    out += ["", f"Lines: {total}; pass: {passed}; with an open part: {opened}.", ""]
    return "\n".join(out)


def test_every_cell_of_the_matrix_over_api_and_cli(dsn: str, tmp_path: Path) -> None:  # noqa: F811
    async def body() -> list[Line]:
        async with api_rig(dsn) as rig:
            m = Matrix(rig, tmp_path, asyncio.get_running_loop())
            await _setup(m)
            for action in Action:
                rules = MATRIX.get(action, {})
                for role in ROLES:
                    await _cell(m, action, role.value, rules.get(role), False)
                await _cell(m, action, RealmRole.DEPLOYER.value, DEPLOYER_RULES.get(action), True)
                await _cell(
                    m, action, RealmRole.BREAKGLASS.value, BREAKGLASS_RULES.get(action), False
                )
            return m.lines

    lines = run(body())
    target = os.environ.get("FLOW_MATRIX_REPORT")
    if target:
        Path(target).parent.mkdir(parents=True, exist_ok=True)
        Path(target).write_text(_report(lines), encoding="utf-8")
    failed = [ln for ln in lines if not ln.ok]
    assert not failed, "\n".join(
        f"{ln.action} {ln.role} {ln.path}: {ln.positive} / {ln.negative}" for ln in failed
    )
    assert len(lines) == len(Action) * (len(ROLES) + 2) * 2
