"""Every model request names the data class of its run, and refusals of the
gateway's class guard are mapped by their code (FLO-45-A8, PLT-06-A3,
ISB-T61; ADR 0155).

The platform's model gateway judges the class a request names in the header
``x-papaia-data-class`` against the class of its route. Flow sends the class
of the run, taken from the deployed workflow (``spec.data_class``, checked
at submit), never from step input; a request without a valid class is not
sent. The gateway's answers are recorded in ``golden/gateway``; the routes
come from the core's golden catalog (``golden/catalog``). No database, no
container.
"""

from __future__ import annotations

import asyncio
import json
import os
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any, cast

import httpx
import pytest

from papaia_flow_definition.schema import DATA_CLASSES
from papaia_flow_engine.retry import Action, Outcome, decide
from papaia_flow_release.environment import Environment
from papaia_flow_release.routes import UNKNOWN, RoutePolicy, policy_from
from papaia_flow_services import connected_services
from papaia_flow_services.language_model import (
    CLASS_HEADER,
    CLASS_INVALID,
    ROUTE_CLASS_UNKNOWN,
    Answer,
    Gateway,
    run_cases,
)
from papaia_flow_services.llm_control import LlmControl, cases_of
from papaia_flow_services.problems import catalogue
from papaia_flow_services.worker import ControlClient, ProviderCaller, RemoteWorker, llm_executor

GOLDEN = Path(__file__).resolve().parent / "golden"
CATALOG = GOLDEN / "catalog" / "core-gateway.services.json"
CHAT = "papaia-chat"
DIGEST = "sha256:" + "0" * 64
CONFIG = {"model": CHAT, "system": "Classify.", "input": {"text": "Offer, please"}}
RANK = {c: i for i, c in enumerate(DATA_CLASSES)}


def sync[T](awaitable: Awaitable[T]) -> T:
    async def go() -> T:
        return await awaitable

    return asyncio.run(go())


def recorded(name: str) -> httpx.Response:
    doc = json.loads((GOLDEN / "gateway" / f"{name}.json").read_text("utf-8"))
    return httpx.Response(doc["status"], json=doc["body"], headers=doc["headers"])


def golden(chat_class: str | None = "internal") -> dict[str, Any]:
    """The core's catalog; ``papaia-chat`` on ``internal``, the class a route
    has without a decision of the operator."""
    data: dict[str, Any] = json.loads(CATALOG.read_text("utf-8"))
    if chat_class is not None:
        for model in data["models"]:
            if model["alias"] == CHAT:
                model["max_class"] = chat_class
    return data


def publish(path: Path, content: dict[str, Any] | str) -> None:
    text = content if isinstance(content, str) else json.dumps(content, indent=2)
    fresh = path.with_name(path.name + ".new")
    fresh.write_text(text, encoding="utf-8")
    os.replace(fresh, path)


@pytest.fixture
def catalog(tmp_path: Path) -> Path:
    path = tmp_path / "platform" / "services.json"
    path.parent.mkdir()
    publish(path, golden())
    return path


def stack(path: Path) -> Environment:
    return connected_services.environment_for(
        Environment("dev", model_routes=policy_from({"preset": "midsize"})),
        {"FLOW_PLATFORM_CATALOG": str(path)},
        stack=True,
    )


def control_for(routes: RoutePolicy) -> LlmControl:
    control = LlmControl(cast(Any, None), routes)
    control._budgets[DIGEST] = {}  # no budget: the claim reads no database
    return control


def admit(control: LlmControl, data_class: str) -> tuple[str, int | None]:
    return asyncio.run(
        control.admit(
            run_id=1,
            workflow="w",
            environment="dev",
            deployment_digest=DIGEST,
            model=CHAT,
            data_class=data_class,
            max_tokens=64,
        )
    )


class RecordedGateway:
    """The model gateway with its class guard, replaying recorded answers:
    the class a request names is judged against the route of its alias in
    the catalog; every request is recorded."""

    def __init__(self, catalog: Path | None = None) -> None:
        self.catalog = catalog
        self.requests: list[httpx.Request] = []

    def route_class(self, alias: str) -> str | None:
        if self.catalog is None or not self.catalog.exists():
            return None
        for model in json.loads(self.catalog.read_text("utf-8")).get("models") or []:
            if model.get("alias") == alias:
                return cast(str | None, model.get("max_class"))
        return None

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        values = request.headers.get_list(CLASS_HEADER)
        if len(values) != 1 or values[0] not in RANK:
            return recorded("invalid_data_class")
        route = self.route_class(json.loads(request.content)["model"])
        if route not in RANK:
            return recorded("route_class_unknown")
        if RANK[values[0]] > RANK[route]:
            return recorded("class_exceeded")
        return recorded("answered")

    def client(self) -> Gateway:
        http = httpx.AsyncClient(
            transport=httpx.MockTransport(self), base_url="http://litellm:4000/v1/"
        )
        return Gateway(http, "placeholder-module-key")


def replaying(response: Callable[[], httpx.Response]) -> tuple[Gateway, list[httpx.Request]]:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return response()

    http = httpx.AsyncClient(transport=httpx.MockTransport(handler), base_url="http://gw:4000/v1/")
    return Gateway(http, "placeholder-module-key"), seen


def step(data_class: Any = "internal", config: dict[str, Any] | None = None) -> dict[str, Any]:
    """A claimed ``llm@1`` step as flow-control hands it to the worker."""
    call: dict[str, Any] = {"type": "llm@1", "config": dict(config or CONFIG)}
    if data_class is not ...:
        call["data_class"] = data_class
    return {**call, "llm": {"max_tokens": 64, "structured": "none"}}


# -- the class of the run on every request -------------------------------------------------


def test_a_run_of_class_internal_works_on_an_internal_route(catalog: Path) -> None:
    """The acceptance case: route ``internal`` (the default), run ``internal``:
    admitted at the claim, sent with the header, answered by the gateway."""
    environment = stack(catalog)
    assert environment.model_routes.routes[CHAT].max_class == "internal"
    assert admit(control_for(environment.model_routes), "internal") == ("", 64)
    gateway = RecordedGateway(catalog)
    got = sync(llm_executor(gateway.client().complete)(step("internal")))
    assert got.outcome is Outcome.OK
    assert got.output["text"] == "offer"
    (request,) = gateway.requests
    assert request.headers.get_list(CLASS_HEADER) == ["internal"]


def test_without_the_header_the_gateway_would_refuse_every_flow_request(catalog: Path) -> None:
    """Why the header is needed: the gateway judges a request without it by
    the class Flow declares for the alias (``confidential``)."""
    manifest_class = "confidential"
    gateway = RecordedGateway(catalog)
    http = httpx.AsyncClient(transport=httpx.MockTransport(gateway), base_url="http://gw:4000/v1/")
    response = asyncio.run(
        http.post("chat/completions", json={"model": CHAT}, headers={CLASS_HEADER: manifest_class})
    )
    assert response.status_code == 403
    assert response.headers["x-papaia-error-code"] == "class_exceeded"


@pytest.mark.parametrize("data_class", DATA_CLASSES)
def test_every_class_of_the_scale_is_sent_exactly(data_class: str) -> None:
    gateway, seen = replaying(lambda: recorded("answered"))
    got = asyncio.run(gateway.complete(CONFIG, None, data_class))
    assert got.outcome is Outcome.OK
    (request,) = seen
    assert request.headers.get_list(CLASS_HEADER) == [data_class]


def test_the_class_comes_from_the_run_never_from_step_input() -> None:
    """A step configuration that names a class (or the header) changes
    nothing: the class is the run's, handed out with the claim."""
    gateway, seen = replaying(lambda: recorded("answered"))
    config = {
        **CONFIG,
        "data_class": "public",
        CLASS_HEADER: "public",
        "headers": {CLASS_HEADER: "public"},
    }
    got = sync(llm_executor(gateway.complete)(step("confidential", config)))
    assert got.outcome is Outcome.OK
    (request,) = seen
    assert request.headers.get_list(CLASS_HEADER) == ["confidential"]
    body = json.loads(request.content)
    assert "data_class" not in body and CLASS_HEADER not in body and "headers" not in body


@pytest.mark.parametrize(
    "data_class",
    [
        ...,
        None,
        "",
        "bogus",
        "Confidential",
        "INTERNAL",
        " internal",
        "internal\n",
        1,
        ["internal"],
    ],
    ids=repr,
)
def test_no_model_request_without_a_valid_class_of_the_run(data_class: Any) -> None:
    """Fail closed: a step without the class of its run, or with one off the
    scale, is refused before any request; a class in the step input does
    not stand in."""
    gateway, seen = replaying(lambda: recorded("answered"))
    config = {**CONFIG, "data_class": "internal"}
    got = sync(llm_executor(gateway.complete)(step(data_class, config)))
    assert seen == []
    assert got.outcome is Outcome.PERMANENT
    assert got.output == {"class": "invalid_input", "code": CLASS_INVALID, "model": CHAT}
    direct = asyncio.run(gateway.complete(CONFIG, None, data_class))
    assert (direct.outcome, seen) == (Outcome.PERMANENT, [])


def test_flow_control_hands_the_class_of_the_run_to_the_worker() -> None:
    """The class goes out with the claimed call; it is the one of the
    deployed workflow, as the claim checked the route against it."""
    from papaia_flow_services.control_api import WorkerProtocol  # noqa: PLC0415

    class Fake:
        run_id, step_id, type, config = 1, "s", "llm@1", CONFIG
        idempotency_key, attempt, data_class = "1:s:0", 0, "personal"
        run_as, compensation = {"mode": "service"}, None

    assert WorkerProtocol._call_json(cast(Any, Fake()))["data_class"] == "personal"  # noqa: SLF001


# -- test-set runs ----------------------------------------------------------------------


DEFINITION = """\
apiVersion: flow.papaia/v1beta1
kind: Workflow
metadata: {name: header-case, folder: ops, title: Case}
spec:
  data_class: personal
  run_as: {mode: service, identity: svc-flow-sa}
  triggers:
    - {id: go, type: api@1}
  steps:
    - id: classify
      type: llm@1
      model: papaia-structured
      system: "Classify the request."
      input: {text: "${trigger.data.text}"}
      tests:
        min_pass: 0.5
        cases:
          - input: {text: "Offer for 20 chairs, please.", data_class: public}
            expect: {contains: [offer]}
"""


def test_a_test_set_run_sends_the_class_of_the_workflow() -> None:
    lock = {"llm": {"steps": {"/spec/steps/0": {"model": "papaia-structured"}}}}
    cases = cases_of(DEFINITION, lock)
    assert [c["data_class"] for c in cases] == ["personal"]
    assert "data_class" not in cases[0]["request"]
    gateway, seen = replaying(lambda: recorded("answered"))
    results, _ = asyncio.run(run_cases(gateway.complete, cases))
    assert results[0]["failed"] == ""
    (request,) = seen
    assert request.headers.get_list(CLASS_HEADER) == ["personal"]


def test_a_test_set_run_uses_the_company_memory_as_the_run_does() -> None:
    lock = {"llm": {"steps": {"/spec/steps/0": {"model": "papaia-structured"}}}}
    on = DEFINITION.replace("      system:", "      company_memory: true\n      system:")
    for text, sent in ((on, ["company"]), (DEFINITION, [])):
        gateway, seen = replaying(lambda: recorded("answered"))
        asyncio.run(run_cases(gateway.complete, cases_of(text, lock)))
        assert [r.headers.get_list("x-papaia-memory") for r in seen] == [sent]


def test_a_queued_test_set_case_without_a_class_sends_nothing() -> None:
    gateway, seen = replaying(lambda: recorded("answered"))
    cases = [{"step": "/spec/steps/0", "case": 0, "request": CONFIG, "expect": {}}]
    results, _ = asyncio.run(run_cases(gateway.complete, cases))
    assert seen == []
    assert results == [
        {"step": "/spec/steps/0", "case": 0, "failed": "call:invalid_input", "tokens": 0}
    ]


# -- refusals of the gateway by their code ------------------------------------------------


REFUSALS = {
    "class_exceeded": ("class_exceeded", "FLOW-MODEL-CLASS", 403),
    "invalid_data_class": ("invalid_input", CLASS_INVALID, 400),
    "route_class_unknown": ("upstream_unavailable", ROUTE_CLASS_UNKNOWN, 503),
}


@pytest.mark.parametrize("code", sorted(REFUSALS))
def test_each_refusal_of_the_gateway_has_its_named_result(code: str) -> None:
    gateway, seen = replaying(lambda: recorded(code))
    got = asyncio.run(gateway.complete(CONFIG, None, "internal"))
    cls, flow_code, status = REFUSALS[code]
    assert len(seen) == 1
    assert got.outcome is Outcome.PERMANENT
    assert got.retry_after is None
    assert got.output == {
        "class": cls,
        "code": flow_code,
        "gateway_code": code,
        "http": status,
        "model": CHAT,
    }
    # Permanent: the engine does not repeat the step, whatever its settings.
    assert decide(got.outcome, "safe", 1, 5) is Action.FAIL


def _strip(response: httpx.Response, *, header: bool, body: str) -> httpx.Response:
    doc = response.json()
    headers = {k: v for k, v in response.headers.items() if header or k != "x-papaia-error-code"}
    error = doc["error"]
    code = error["provider_specific_fields"]["error"]["code"]
    if body == "none":
        error.pop("provider_specific_fields")
    elif body == "literal":
        # The body the ADR names: the code in ``error.code`` itself.
        error.pop("provider_specific_fields")
        error["code"] = code
    headers.pop("content-length", None)
    return httpx.Response(response.status_code, json=doc, headers=headers)


@pytest.mark.parametrize("code", sorted(REFUSALS))
@pytest.mark.parametrize(
    ("header", "body"), [(True, "none"), (False, "provider"), (False, "literal")]
)
def test_the_code_is_read_from_the_header_or_the_body(code: str, header: bool, body: str) -> None:
    gateway, _ = replaying(lambda: _strip(recorded(code), header=header, body=body))
    got = asyncio.run(gateway.complete(CONFIG, None, "internal"))
    assert (got.outcome, got.output["class"], got.output["gateway_code"]) == (
        Outcome.PERMANENT,
        REFUSALS[code][0],
        code,
    )


def test_a_refusal_without_a_code_stays_gateway_refused() -> None:
    gateway, _ = replaying(lambda: httpx.Response(403, json={"error": {"code": "403"}}))
    got = asyncio.run(gateway.complete(CONFIG, None, "internal"))
    assert got.outcome is Outcome.PERMANENT
    assert got.output == {"class": "gateway_refused", "http": 403, "model": CHAT}
    gateway, _ = replaying(lambda: httpx.Response(403, text="forbidden"))
    assert (
        asyncio.run(gateway.complete(CONFIG, None, "internal")).output["class"] == "gateway_refused"
    )


@pytest.mark.parametrize(
    "code", ["platform_halt_x", "Class_Exceeded", "class_exceeded ", "", "a" * 300]
)
def test_an_unknown_code_keeps_gateway_refused(code: str) -> None:
    def response() -> httpx.Response:
        return httpx.Response(
            403,
            json={"error": {"code": "403", "provider_specific_fields": {"error": {"code": code}}}},
            # httpx strips spaces of a header value: such a code goes in the body only.
            headers={"x-papaia-error-code": code} if code and code == code.strip() else {},
        )

    gateway, _ = replaying(response)
    got = asyncio.run(gateway.complete(CONFIG, None, "internal"))
    assert got.output == {"class": "gateway_refused", "http": 403, "model": CHAT}


def test_a_gateway_away_without_a_code_is_still_repeated() -> None:
    gateway, _ = replaying(lambda: httpx.Response(503))
    got = asyncio.run(gateway.complete(CONFIG, None, "internal"))
    assert got.outcome is Outcome.RETRYABLE
    assert got.output["code"] == "FLOW-MODEL-UNREACHABLE"


def test_a_run_above_the_route_is_refused_by_the_gateway_as_class_exceeded(catalog: Path) -> None:
    """PLT-06-A3 at the second line: should the claim have let a run through
    (a route lowered between claim and call), the gateway refuses it and
    the step ends with ``FLOW-MODEL-CLASS``, without repeat."""
    gateway = RecordedGateway(catalog)
    got = sync(llm_executor(gateway.client().complete)(step("confidential")))
    assert len(gateway.requests) == 1
    assert (got.outcome, got.output["class"], got.output["code"]) == (
        Outcome.PERMANENT,
        "class_exceeded",
        "FLOW-MODEL-CLASS",
    )


@pytest.mark.parametrize("code", ["FLOW-MODEL-CLASS", CLASS_INVALID, ROUTE_CLASS_UNKNOWN])
def test_every_code_has_a_clear_message(code: str) -> None:
    for lang in ("de", "en"):
        entry = catalogue(lang)[code]
        assert entry["text"] and entry["cause"] and entry["next"]


# -- fail closed at the claim: refused before any model request ---------------------------


def _chat(data: dict[str, Any]) -> dict[str, Any]:
    (entry,) = [m for m in data["models"] if m["alias"] == CHAT]
    return cast(dict[str, Any], entry)


def _set(value: str) -> Callable[[dict[str, Any]], None]:
    def change(data: dict[str, Any]) -> None:
        _chat(data)["max_class"] = value

    return change


BROKEN: dict[str, Callable[[dict[str, Any]], None]] = {
    "models-empty": lambda d: d.update(models=[]),
    "models-missing": lambda d: d.pop("models"),
    "alias-without-max-class": lambda d: _chat(d).pop("max_class"),
    "class-bogus": _set("bogus"),
    "class-empty": _set(""),
    "class-wrong-case": _set("Confidential"),
    "alias-missing": lambda d: d.update(models=[m for m in d["models"] if m["alias"] != CHAT]),
    "invalid-against-the-schema": lambda d: d.pop("identity"),
}


@pytest.mark.parametrize("case", sorted([*BROKEN, "file-missing", "not-json"]))
def test_an_unusable_catalog_refuses_before_any_model_request(catalog: Path, case: str) -> None:
    if case == "file-missing":
        catalog.unlink()
    elif case == "not-json":
        publish(catalog, "{not json")
    else:
        data = golden()
        BROKEN[case](data)
        publish(catalog, data)
    environment = stack(catalog)
    assert environment.model_routes.route(CHAT) is None
    reason, cap = admit(control_for(environment.model_routes), "public")
    assert (reason, cap) == (UNKNOWN, None)

    gateway = RecordedGateway(catalog)
    http = httpx.AsyncClient()
    control = ControlClient(http)
    worker = RemoteWorker(
        control,
        ProviderCaller(control, http),
        local={"llm": llm_executor(gateway.client().complete)},
    )
    claimed = {
        "call": {"type": "llm@1", "config": CONFIG, "data_class": "public"},
        "refused": reason,
    }
    got = sync(worker._execute(claimed, "proof"))  # noqa: SLF001 - the dispatch itself
    assert gateway.requests == []
    assert (got.outcome, got.output) == (
        Outcome.PERMANENT,
        {"class": UNKNOWN, "code": "FLOW-LLM-ROUTE-REFUSED"},
    )


def test_the_complete_signature_takes_the_class(catalog: Path) -> None:
    """Executors of the worker hand the class on; a stand-in takes it too."""
    classes: list[str] = []

    async def complete(config: Any, cap: int | None, data_class: object) -> Answer:
        classes.append(str(data_class))
        return Answer(Outcome.OK, {"text": "x"})

    sync(llm_executor(complete)(step("employee")))
    assert classes == ["employee"]
