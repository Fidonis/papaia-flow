"""A service run calls a REST operation of an entry that offers service
identities only, end to end through the claim of flow-control (ADR 0239):
only a service run of an account the entry admits gets the token of that
account, and every other combination gets neither a token nor a call.

Catalog, registry, claim, link bridge and worker are Flow's own code; the
module behind the bridge and the token source are stand-ins. Needs
``FLOW_TEST_DSN``."""

from __future__ import annotations

import datetime as dt
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import catalog_support as cs
import httpx
import pytest
from api_support import reset_api, reset_secrets
from cryptography.hazmat.primitives.asymmetric import ec
from engine_support import dsn, require_dsn, run  # noqa: F401
from papaia_kit.catalog import parse_services
from services_support import Rig, rig
from test_notifications import Clock, Smtp, _deliver, _in_force, _setup, _tell, person

from papaia_flow_contract import link
from papaia_flow_contract.context import ContextAssertions
from papaia_flow_interpreter.evaluator import Evaluator
from papaia_flow_interpreter.executors import Call
from papaia_flow_providers import link_bridge
from papaia_flow_services import links, platform_catalog
from papaia_flow_services.capability_approval import hashes
from papaia_flow_services.exchange import StepAuth, StepToken
from papaia_flow_services.secret_store import BuiltinSecrets, Keyring

ACCOUNT = "svc-flow-demo"
OTHER = "svc-flow-other"
AUDIENCE = "papaia-mail"
PROVIDER = "mail_api"
DONE = {"succeeded", "failed", "paused"}
KEY = ec.generate_private_key(ec.SECP256R1())
FLOW = """\
apiVersion: flow.papaia/v1beta1
kind: Workflow
metadata: {name: read-tasks, folder: demo}
spec:
  data_class: internal
  run_as: {mode: service, identity: %s}
  triggers:
    - {id: start, type: manual@1}
  steps:
    - id: read
      type: mail_api/list_tasks@1
      input: {}
"""


@dataclass
class Tokens:
    """Stand-in token source: a token names the identity and the audience."""

    calls: list[tuple[str, ...]] = field(default_factory=list)

    async def for_caller(self, subject_token: str, audience: str, *, subject: str) -> StepToken:
        self.calls.append(("caller", subject, audience))
        return StepToken(f"run-token:{subject}:{audience}", subject, 4e9)

    async def for_service(self, identity: str, audience: str) -> StepToken:
        self.calls.append(("service", identity, audience))
        return StepToken(f"run-token:{identity}:{audience}", identity, 4e9)


@dataclass
class Module:
    """The module behind the entry: records what it was called with."""

    requests: list[httpx.Request] = field(default_factory=list)

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        return httpx.Response(200, json={"tasks": []})


@dataclass
class World:
    r: Rig
    tokens: Tokens
    module: Module
    pins: dict[str, str]


@pytest.fixture(scope="module")
def evaluator() -> Iterator[Evaluator]:
    require_dsn()
    ev = Evaluator()
    try:
        yield ev
    finally:
        ev.close()


@asynccontextmanager
async def world(
    dsn: str,  # noqa: F811
    tmp_path: Path,
    evaluator: Evaluator,
    entry: dict[str, Any],
    resources: dict[str, str] | None = None,
) -> AsyncIterator[World]:
    path = cs.write(tmp_path / "platform" / "services.json", entry)
    source = platform_catalog.PlatformCatalog(path)
    targets = platform_catalog.ServiceTargets(source)
    tokens = Tokens()
    auth = StepAuth(
        resources=resources or {},
        exchange=tokens,
        assertions=ContextAssertions(KEY, "c1", "urn:flow", "default"),
        vault=None,
        service_targets=targets,
    )
    module = Module()
    mock = httpx.AsyncClient(transport=httpx.MockTransport(module))
    async with rig(dsn, tmp_path, evaluator, step_auth=auth) as r:
        await reset_api(dsn)
        await reset_secrets(dsn)
        offered = dict(platform_catalog.offered(parse_services(cs.services(entry))))
        version, declared, _, _ = offered["mail-api"]
        assert declared is not None
        bridge = link_bridge.create_app(
            "mail-api", version, declared, mock, servers={}, context_mode="off", platform=mock
        )
        urls = {PROVIDER: await r.provider("mail-api", bridge)}
        secrets = BuiltinSecrets(r.env.pool, Keyring({"k1": b"m" * 32}, "k1"))
        registry = links.Links(r.env.pool, r.registry, secrets, endpoint=urls.get)
        registry.admits = targets.admits
        assert await registry.scan(None, catalog=offered.items()) == {"proposed": 1}
        shown = await links.show(r.env.pool, "mail-api")
        assert shown is not None
        await registry.decide(
            "mail-api",
            approve=True,
            actor="P-rev",
            reason="checked",
            digest=shown["decision_digest"],
        )
        r.protocol.link_refusal = registry.refusal
        r.protocol.link_handover = registry.handover
        r.protocol.link_address = platform_catalog.LinkAddresses(source)
        yield World(r, tokens, module, hashes(link.manifest_of("mail-api", version, declared)))
        await mock.aclose()


def _entry(**extra: Any) -> dict[str, Any]:
    given: dict[str, Any] = {
        "identity": ["service"],
        "audience": AUDIENCE,
        "azp": [ACCOUNT],
        "address": "https://mail-gateway:8443",
    }
    return cs.rest_entry("mail.api", **(given | extra))


async def _run(w: World, account: str = ACCOUNT) -> tuple[str, list[Any]]:
    run_id = await w.r.start(FLOW % account, capabilities=w.pins)
    worker = await w.r.worker()
    state = await w.r.until(worker, run_id, DONE)
    return state, [s.error for s in (await w.r.env.layer.run(run_id)).steps]


def test_a_service_run_of_an_admitted_account_calls_with_its_own_token(
    dsn: str,  # noqa: F811
    tmp_path: Path,
    evaluator: Evaluator,
) -> None:
    async def body() -> None:
        async with world(dsn, tmp_path, evaluator, _entry()) as w:
            state, errors = await _run(w)
            assert state == "succeeded", errors
            assert w.tokens.calls == [("service", ACCOUNT, AUDIENCE)]
            (request,) = w.module.requests
            assert request.url.path == "/api/v1/me/tasks"
            assert request.headers["authorization"] == f"Bearer run-token:{ACCOUNT}:{AUDIENCE}"

    run(body())


def test_an_account_the_entry_does_not_admit_gets_no_token_and_no_call(
    dsn: str,  # noqa: F811
    tmp_path: Path,
    evaluator: Evaluator,
) -> None:
    async def body() -> None:
        async with world(dsn, tmp_path, evaluator, _entry(azp=[OTHER])) as w:
            state, errors = await _run(w)
            assert state == "failed"
            assert errors[0]["detail"]["code"] == "FLOW-LINK-PERSON-ONLY", errors
            assert w.tokens.calls == [] and w.module.requests == []

    run(body())


def test_an_entry_that_also_offers_persons_is_not_called_by_the_account(
    dsn: str,  # noqa: F811
    tmp_path: Path,
    evaluator: Evaluator,
) -> None:
    async def body() -> None:
        entry = _entry(identity=["person", "service"], azp=[ACCOUNT, "flow-engine"])
        async with world(dsn, tmp_path, evaluator, entry) as w:
            state, errors = await _run(w)
            assert state == "failed"
            assert errors[0]["detail"]["code"] == "FLOW-LINK-PERSON-ONLY", errors
            assert w.module.requests == []

    run(body())


def test_the_setting_for_resources_does_not_let_another_account_in(
    dsn: str,  # noqa: F811
    tmp_path: Path,
    evaluator: Evaluator,
) -> None:
    """The provider is listed as an OIDC resource: the old rule would give any
    declared account a token. The gate and the entry's callers still decide."""

    async def body() -> None:
        async with world(dsn, tmp_path, evaluator, _entry(azp=[OTHER]), {PROVIDER: AUDIENCE}) as w:
            state, errors = await _run(w)
            assert state == "failed"
            assert errors[0]["detail"]["code"] == "FLOW-LINK-PERSON-ONLY", errors
            assert w.tokens.calls == [] and w.module.requests == []

    run(body())


def test_a_catalog_that_went_away_withdraws_the_callers(
    dsn: str,  # noqa: F811
    tmp_path: Path,
    evaluator: Evaluator,
) -> None:
    async def body() -> None:
        async with world(dsn, tmp_path, evaluator, _entry()) as w:
            (tmp_path / "platform" / "services.json").write_text("not json")
            state, errors = await _run(w)
            assert state == "failed"
            assert errors[0]["detail"]["code"] == "FLOW-LINK-PERSON-ONLY", errors
            assert w.tokens.calls == [] and w.module.requests == []

    run(body())


def test_a_compensation_never_gets_the_token_of_such_an_entry() -> None:
    """A compensation does not pass the link gate of a claim, so it is asked
    for no token of an entry that offers service identities only."""
    import asyncio  # noqa: PLC0415 - one test

    from papaia_flow_services.control_api import WorkerProtocol  # noqa: PLC0415

    class Layer:
        async def run_identity(self, run_id: int) -> tuple[str, str, bool]:
            return "service", ACCOUNT, False

    class Target:
        provider = PROVIDER
        trust = "addon"

        def effect(self, action: str) -> str:
            return "read"

    class Admits:
        def get(self, provider: str) -> tuple[str, frozenset[str]]:
            return AUDIENCE, frozenset({ACCOUNT})

    tokens = Tokens()
    auth = StepAuth(
        resources={},
        exchange=tokens,
        assertions=ContextAssertions(KEY, "c1", "urn:flow", "default"),
        vault=None,
        service_targets=Admits(),  # type: ignore[arg-type]
    )
    protocol = WorkerProtocol.__new__(WorkerProtocol)
    protocol.layer = Layer()  # type: ignore[assignment]
    protocol.auth = auth
    call = Call(
        run_id=7,
        step_id="undo",
        type="mail_api/list_tasks@1",
        config={},
        idempotency_key="7:undo:0",
        attempt=1,
        data_class="internal",
        run_as={"mode": "service", "identity": ACCOUNT},
    )
    view = type("View", (), {"workflow": "w", "deployment_digest": "sha256:abc"})()
    until = dt.datetime.now(dt.UTC) + dt.timedelta(minutes=1)

    async def ask(**kw: Any) -> Any:
        return await protocol._credentials(Target(), 7, until, call, view, **kw)  # type: ignore[arg-type]  # noqa: SLF001

    assert asyncio.run(ask()).token is None
    assert asyncio.run(ask(service_entries=False)).token is None
    assert tokens.calls == []
    assert asyncio.run(ask(service_entries=True)).token == f"run-token:{ACCOUNT}:{AUDIENCE}"


def test_the_delivery_of_a_notification_never_gets_the_token_of_such_an_entry(
    dsn: str,  # noqa: F811
    tmp_path: Path,
    evaluator: Evaluator,
) -> None:
    """A catalog entry whose id is ``mail`` gives the provider name of the
    shipped mail provider; the delivery must not take the token of the entry."""

    class Everyone(frozenset[str]):
        def __contains__(self, item: object) -> bool:
            return True

    class AdmitsAll:
        def get(self, provider: str) -> tuple[str, frozenset[str]]:
            return AUDIENCE, Everyone()

    async def body() -> None:
        tokens = Tokens()
        auth = StepAuth(
            resources={},
            exchange=tokens,
            assertions=ContextAssertions(KEY, "c1", "urn:flow", "default"),
            vault=None,
            service_targets=AdmitsAll(),  # type: ignore[arg-type]
        )
        async with rig(dsn, tmp_path, evaluator, connections=_in_force, step_auth=auth) as r:
            smtp, clock = Smtp(), Clock()
            await _setup(r, smtp, clock)
            await person(r.env.pool, "P-anna", mail_to="anna@example.org")
            run_id = await r.start(_tell())
            worker = await r.worker(notifications=True)
            assert await r.until(worker, run_id, DONE) == "succeeded"
            await _deliver(worker, clock)
            assert smtp.calls == 1
            assert tokens.calls == []

    run(body())


def test_the_compensation_step_asks_for_no_token_of_such_an_entry(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The claim of a compensation does not pass the link gate; it asks for
    its credentials with the entries of service identities left out."""
    import asyncio  # noqa: PLC0415 - one test

    from papaia_flow_services import control_api  # noqa: PLC0415

    asked: list[dict[str, Any]] = []
    call = Call(7, "undo", "mail_api/list_tasks@1", {}, "7:undo:0", 1, "internal", {})

    class Renderer:
        def __init__(self, *_: Any) -> None: ...

        async def next(self, claim: Any, outputs: list[Any]) -> Any:
            return type("Next", (), {"plan": None, "call": call, "ok": True})()

    class Target:
        provider = PROVIDER

    class Credentials:
        refused = None
        token = None
        context = None

    async def target(_: Any) -> Any:
        return Target()

    async def credentials(*_: Any, **kwargs: Any) -> Any:
        asked.append(kwargs)
        return Credentials()

    async def context(*_: Any) -> tuple[None, str]:
        return None, ""

    class Layer:
        async def run(self, run_id: int) -> object:
            return object()

    monkeypatch.setattr(control_api, "CompensationRenderer", Renderer)
    protocol = control_api.WorkerProtocol.__new__(control_api.WorkerProtocol)
    monkeypatch.setattr(protocol, "layer", Layer(), raising=False)
    monkeypatch.setattr(protocol, "interpreter", None, raising=False)
    monkeypatch.setattr(protocol, "_target", target, raising=False)
    monkeypatch.setattr(protocol, "_credentials", credentials, raising=False)
    monkeypatch.setattr(protocol, "_run_context", context, raising=False)
    monkeypatch.setattr(protocol, "_call_json", lambda _c: {}, raising=False)
    monkeypatch.setattr(protocol, "_target_json", lambda _t: None, raising=False)
    claim = type("Claim", (), {"run_id": 7, "path": "p", "attempt": 1, "lease_until": None})()
    asyncio.run(protocol._compensation_step("proof", claim, []))  # noqa: SLF001
    assert len(asked) == 1 and not asked[0].get("service_entries")
