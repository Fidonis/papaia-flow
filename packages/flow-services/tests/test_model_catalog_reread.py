"""Model routes are read again from the platform catalog before every
release check and every claim (FLO-45-A8, ISB-T61; ADR 0155).

A class the operator lowers in the catalog applies to the next check and the
next claim without a restart of flow-api or flow-control. A catalog that
cannot be used after a valid read keeps no route of the earlier version:
the check pins no route and the claim refuses ``model_route_unknown`` until
a valid catalog is read again. The catalog is the golden file of the core
(``golden/catalog``). No database, no container.
"""

from __future__ import annotations

import asyncio
import copy
import json
import os
from collections.abc import Callable
from pathlib import Path
from typing import Any, cast

import pytest

from papaia_flow_release import evaluation as ev
from papaia_flow_release.drift import detect
from papaia_flow_release.environment import Environment
from papaia_flow_release.lock import LockFile, build
from papaia_flow_release.routes import CLASS, UNKNOWN, RoutePolicy, policy_from
from papaia_flow_services import connected_services, llm_control, model_catalog
from papaia_flow_services.llm_control import LlmControl
from release_cases import registry

GOLDEN = Path(__file__).resolve().parent / "golden" / "catalog" / "core-gateway.services.json"
CHAT = "papaia-chat"
DIGEST = "sha256:" + "0" * 64

STEP = """\
    - id: classify
      type: llm@1
      model: papaia-chat
      system: "Classify the request."
      input: {text: "${trigger.data.text}"}
      tests:
        min_pass: 0.5
        cases:
          - input: {text: "Offer for 20 chairs, please."}
            expect: {contains: [offer]}
          - input: {text: "When do you open?"}
            expect: {contains: [question]}
"""


def definition(data_class: str = "confidential") -> str:
    return (
        "apiVersion: flow.papaia/v1beta1\n"
        "kind: Workflow\n"
        "metadata: {name: catalog-case, folder: ops, title: Case}\n"
        "spec:\n"
        f"  data_class: {data_class}\n"
        "  run_as: {mode: service, identity: svc-flow-sa}\n"
        "  triggers:\n"
        "    - {id: go, type: api@1}\n"
        "  steps:\n" + STEP
    )


def golden() -> dict[str, Any]:
    data: dict[str, Any] = json.loads(GOLDEN.read_text("utf-8"))
    return data


def chat(data: dict[str, Any]) -> dict[str, Any]:
    (entry,) = [m for m in data["models"] if m["alias"] == CHAT]
    return cast(dict[str, Any], entry)


def publish(path: Path, content: dict[str, Any] | str) -> None:
    """Write the catalog as the core does: a new file renamed over the old."""
    text = content if isinstance(content, str) else json.dumps(content, indent=2)
    fresh = path.with_name(path.name + ".new")
    fresh.write_text(text, encoding="utf-8")
    os.replace(fresh, path)


def stack(path: Path) -> Environment:
    """The environment flow-api and flow-control build in the stack."""
    return connected_services.environment_for(
        Environment("dev", model_routes=policy_from({"preset": "midsize"})),
        {"FLOW_PLATFORM_CATALOG": str(path)},
        stack=True,
    )


@pytest.fixture
def catalog(tmp_path: Path) -> Path:
    path = tmp_path / "platform" / "services.json"
    path.parent.mkdir()
    publish(path, golden())
    return path


def check(environment: Environment, data_class: str = "confidential") -> tuple[list[str], str]:
    """Issue codes of the release check and the gate's refusal of the lock."""
    result = build(definition(data_class), registry(), environment)
    codes = [i.code for i in result.issues]
    if codes:
        return codes, ""
    assert result.lock is not None
    return codes, ev.refusal(result.lock.to_dict(), {"state": "passed"})


def claim(control: LlmControl, data_class: str = "confidential") -> str:
    reason, _ = asyncio.run(
        control.admit(
            run_id=1,
            workflow="catalog-case",
            environment="dev",
            deployment_digest=DIGEST,
            model=CHAT,
            data_class=data_class,
            max_tokens=10,
        )
    )
    return reason


def control_for(environment: Environment) -> LlmControl:
    control = LlmControl(cast(Any, None), environment.model_routes)
    # The deployment has no budget: the claim reads no database.
    control._budgets[DIGEST] = {}
    return control


# -- a lowered class applies without a restart -------------------------------------------


def test_the_golden_catalog_gives_the_routes_of_the_core(catalog: Path) -> None:
    routes = stack(catalog).model_routes
    assert sorted(routes.routes) == [
        "papaia-chat",
        "papaia-embed",
        "papaia-structured",
        "papaia-vision",
    ]
    assert routes.routes[CHAT].max_class == "confidential"


def test_a_lowered_class_applies_to_the_next_check_and_claim(catalog: Path) -> None:
    environment = stack(catalog)
    control = control_for(environment)
    assert check(environment) == ([], "")
    assert claim(control) == ""

    lowered = golden()
    chat(lowered)["max_class"] = "internal"
    publish(catalog, lowered)

    # The same environment and the same control, no restart.
    assert check(environment) == (["FLOW-MODEL-CLASS"], "")
    assert claim(control) == CLASS
    assert check(environment, "internal") == ([], "")
    assert claim(control, "internal") == ""


def test_a_raised_class_applies_as_well(catalog: Path) -> None:
    lowered = golden()
    chat(lowered)["max_class"] = "internal"
    publish(catalog, lowered)
    environment = stack(catalog)
    control = control_for(environment)
    assert claim(control) == CLASS
    publish(catalog, golden())
    assert check(environment) == ([], "")
    assert claim(control) == ""


def test_drift_works_on_the_routes_read_again(catalog: Path) -> None:
    environment = stack(catalog)
    built = build(definition(), registry(), environment).lock
    assert built is not None
    lock = LockFile.from_dict(built.to_dict())
    assert detect(lock, registry(), environment).entries == []
    lowered = golden()
    chat(lowered)["max_class"] = "internal"
    publish(catalog, lowered)
    report = detect(lock, registry(), environment)
    assert [(e.component, e.reason) for e in report.entries] == [("llm", "model route changed")]
    publish(catalog, "{not json")
    report = detect(lock, registry(), environment)
    assert [(e.component, e.reason) for e in report.entries] == [
        ("llm", "model route no longer listed")
    ]


# -- fail closed: no stale route --------------------------------------------------------


def _without_models(data: dict[str, Any]) -> None:
    del data["models"]


def _empty_models(data: dict[str, Any]) -> None:
    data["models"] = []


def _without_max_class(data: dict[str, Any]) -> None:
    del chat(data)["max_class"]


def _class(value: str) -> Callable[[dict[str, Any]], None]:
    def change(data: dict[str, Any]) -> None:
        chat(data)["max_class"] = value

    return change


def _without_alias(data: dict[str, Any]) -> None:
    data["models"] = [m for m in data["models"] if m["alias"] != CHAT]


def _against_the_schema(data: dict[str, Any]) -> None:
    del data["identity"]


BROKEN: dict[str, Callable[[dict[str, Any]], None]] = {
    "models-empty": _empty_models,
    "models-missing": _without_models,
    "alias-without-max-class": _without_max_class,
    "class-bogus": _class("bogus"),
    "class-empty": _class(""),
    "class-wrong-case": _class("Confidential"),
    "alias-missing": _without_alias,
    "invalid-against-the-schema": _against_the_schema,
}


def _break(path: Path, case: str) -> None:
    if case == "file-missing":
        path.unlink()
        return
    if case == "not-json":
        publish(path, "{not json")
        return
    data = golden()
    BROKEN[case](data)
    publish(path, data)


CASES = sorted([*BROKEN, "file-missing", "not-json"])


def _refused(environment: Environment, control: LlmControl) -> None:
    assert environment.model_routes.route(CHAT) is None
    # The check pins no route; the gate keeps the release from approval.
    assert check(environment) == ([], ev.ROUTE_UNKNOWN)
    assert claim(control) == UNKNOWN
    assert claim(control, "public") == UNKNOWN


@pytest.mark.parametrize("case", CASES)
def test_a_catalog_that_cannot_be_used_at_the_first_read_gives_no_route(
    catalog: Path, case: str
) -> None:
    _break(catalog, case)
    environment = stack(catalog)
    _refused(environment, control_for(environment))


@pytest.mark.parametrize("case", CASES)
def test_a_catalog_that_breaks_after_a_valid_read_keeps_no_stale_route(
    catalog: Path, case: str
) -> None:
    environment = stack(catalog)
    control = control_for(environment)
    assert claim(control) == ""
    _break(catalog, case)
    _refused(environment, control)
    # Valid again: the route is back without a restart.
    publish(catalog, golden())
    assert check(environment) == ([], "")
    assert claim(control) == ""


def test_an_unchanged_broken_catalog_stays_refused(catalog: Path) -> None:
    environment = stack(catalog)
    control = control_for(environment)
    _break(catalog, "class-bogus")
    for _ in range(3):
        assert claim(control) == UNKNOWN


# -- the policy in force is chained when it changes (SE-70) -------------------------------


def test_a_change_of_the_routes_is_chained_at_the_next_claim(
    catalog: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    chained: list[tuple[str, list[str], str]] = []

    async def record(_pool: object, policy: RoutePolicy, *, actor: str) -> bool:
        chained.append((policy.digest, sorted(policy.routes), actor))
        return True

    monkeypatch.setattr(llm_control, "record_policy", record)
    environment = stack(catalog)
    control = control_for(environment)
    assert asyncio.run(control.chain_policy(actor="flow-control")) is True
    first = environment.model_routes.digest
    assert claim(control) == ""
    assert [c[0] for c in chained] == [first]

    lowered = golden()
    chat(lowered)["max_class"] = "internal"
    publish(catalog, lowered)
    assert claim(control) == CLASS
    assert claim(control, "internal") == ""
    assert len(chained) == 2
    assert chained[1][0] == environment.model_routes.digest != first
    assert chained[1][2] == "flow-control"

    publish(catalog, "{not json")
    assert claim(control) == UNKNOWN
    assert chained[2][1] == []


def test_a_control_that_never_chained_does_not_chain_at_the_claim(
    catalog: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """flow-api's control checks releases only; flow-control chains."""
    calls: list[object] = []

    async def record(_pool: object, policy: RoutePolicy, *, actor: str) -> bool:
        calls.append(policy)
        return True

    monkeypatch.setattr(llm_control, "record_policy", record)
    control = control_for(stack(catalog))
    assert claim(control) == ""
    assert calls == []


# -- reading ------------------------------------------------------------------------------


def test_the_routes_are_one_reading_per_use(catalog: Path) -> None:
    routes = model_catalog.CatalogRoutes(catalog)
    assert dict(routes) == dict(routes.items())
    assert CHAT in routes
    assert len(routes) == len(list(routes)) == len(golden()["models"])
    snapshot = copy.copy(dict(routes))
    lowered = golden()
    chat(lowered)["max_class"] = "internal"
    publish(catalog, lowered)
    assert routes[CHAT].max_class == "internal"
    assert snapshot[CHAT].max_class == "confidential"
    with pytest.raises(KeyError):
        routes["papaia-unknown"]
