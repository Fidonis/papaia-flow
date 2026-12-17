"""The functional checkpoints of the smoke as three check persons (FLO-20-A1, A3).

The helper runs in flow-api and acts through the console sessions of check
persons A, B and C. Here its logic runs against stand-ins of the sessions:
the order of the calls, who makes which, what each checkpoint demands, what
depends on what, and that no detail carries more than codes and counts. The
calls themselves against PostgreSQL are the services tests of
``test_smoke_calls.py``, with the same workflows.
"""

from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

REPO = Path(__file__).resolve().parents[2]
HELPER = REPO / "deploy" / "flow-smoke" / "smoke_flow.py"
DEFINITIONS = REPO / "deploy" / "flow-smoke" / "smoke"
SERVICES = REPO / "packages" / "flow-services" / "tests" / "fixtures" / "smoke"


def _helper() -> ModuleType:
    sys.path.insert(0, str(HELPER.parent))
    try:
        spec = importlib.util.spec_from_file_location("smoke_flow", HELPER)
        assert spec is not None
        assert spec.loader is not None
        module = importlib.util.module_from_spec(spec)
        sys.modules["smoke_flow"] = module
        spec.loader.exec_module(module)
        return module
    finally:
        sys.path.remove(str(HELPER.parent))


smoke_flow = _helper()


_MISSING = object()


@dataclass
class World:
    """What the installation holds and answers, shared by the stand-ins."""

    counts: dict[str, int] = field(
        default_factory=lambda: {"persons": 4, "workflows": 2, "connections": 1}
    )
    example: str = "none"  # none, submitted, approved, active
    calls: list[tuple[str, str, str]] = field(default_factory=list)
    answers: dict[tuple[str, str, str], tuple[int, Any]] = field(default_factory=dict)
    run_state: str = "succeeded"
    task_after: int = 0
    polls: int = 0
    anonymous_status: int = 401
    after_counts: dict[str, int] | None = None
    delegations: list[str] = field(default_factory=list)
    decisions: list[tuple[str, int]] = field(default_factory=list)
    # The run id as the API answers it: an integer (FLOW-095).
    run_id: Any = 101
    task_run_id: Any = 101
    # The four-eyes setting of the installation (ADR 0186).
    four_eyes: bool = True


@dataclass
class FakePerson:
    user: str
    world: World

    def api(self, method: str, path: str, body: Any = None) -> tuple[int, Any]:  # noqa: PLR0911, PLR0912 - one answer per route of the stand-in
        world = self.world
        world.calls.append((self.user, method, path))
        forced = world.answers.get((self.user, method, path))
        if forced is not None:
            return forced
        if path == "/inventory/counts":
            if world.after_counts is not None and world.example == "active":
                return 200, world.after_counts
            return 200, world.counts
        if path.startswith("/releases?workflow="):
            state = world.example
            listed = (
                [] if state == "none" else [{"id": 7, "workflow": "smoke-example", "state": state}]
            )
            return 200, {"releases": listed}
        if method == "POST" and path == "/releases":
            text = body["definition"]
            if "name: smoke-schedule" in text:
                return 422, {
                    "code": "FLOW-API-DEFINITION-INVALID",
                    "issues": [{"code": "FLOW-SCHEDULE-NO-SA"}],
                }
            if "name: smoke-self-approval" in text:
                return 201, {"id": 9, "slots": ["reviewer", "data_owner"]}
            if world.example == "active":
                return 409, {"code": "FLOW-RELEASE-NOT-NEEDED"}
            world.example = "submitted"
            return 201, {"id": 7, "state": "submitted", "slots": ["reviewer", "data_owner"]}
        if method == "POST" and path.startswith("/releases/9/decision"):
            if self.user == "flow-check-1":
                return 403, {"code": "FLOW-ACCESS-OWN-WORK"}
            return 200, {"state": "rejected"}
        if method == "POST" and path == "/releases/7/decision":
            if body["slot"] == "data_owner" and self.user == "flow-check-3":
                world.example = "approved"
            return 200, {"state": world.example}
        if method == "POST" and path == "/releases/7/activate":
            world.example = "active"
            return 201, {"state": "active"}
        if method == "POST" and path == "/webhooks/smoke-example":
            answer = {} if world.run_id is _MISSING else {"run_id": world.run_id}
            return (
                (201, answer)
                if world.example == "active"
                else (404, {"code": "FLOW-API-NOT-FOUND"})
            )
        if path == "/me/tasks":
            world.polls += 1
            if world.polls <= world.task_after:
                return 200, {"tasks": []}
            return 200, {"tasks": [{"ref": {"run_id": world.task_run_id, "task": 42}}]}
        if path == "/approvals/42":
            return 200, {"parameter_hash": "h-1"}
        if path == "/runs/101":
            return 200, {"state": world.run_state}
        return 404, {"code": "FLOW-API-NOT-FOUND"}

    def delegate(self) -> None:
        self.world.delegations.append(self.user)

    def decide(self, task: int, outcome: str, digest: str) -> tuple[int, Any]:
        self.world.decisions.append((self.user, task))
        if self.user == "flow-check-1":
            if not self.world.four_eyes:
                return 200, {"decided": True, "selbstfreigabe": True}
            return 403, {"code": "FLOW-APPROVAL-SELF"}
        return 200, {"decided": True, "selbstfreigabe": False}


def _smoke(world: World, **kw: Any) -> Any:
    people = [FakePerson(f"flow-check-{n}", world) for n in (1, 2, 3)]

    def anonymous(method: str, path: str, body: Any) -> int:
        world.calls.append(("-", method, path))
        return world.anonymous_status

    clock = iter(range(0, 10_000, 10))
    return smoke_flow.Smoke(
        *people,
        anonymous=anonymous,
        definitions={
            n: (DEFINITIONS / f"{n}.yaml").read_text()
            for n in ("example", "schedule", "self-approval")
        },
        sleep=lambda _s: None,
        clock=lambda: float(next(clock)),
        **kw,
    )


def _results(world: World) -> dict[str, tuple[str, str]]:
    results: dict[str, tuple[str, str]] = _smoke(world).run()
    assert list(results) == list(smoke_flow.CHECKPOINTS)
    return results


def test_the_delivery_carries_the_workflows_of_the_services_tests() -> None:
    for name in ("example", "schedule", "self-approval"):
        assert (DEFINITIONS / f"{name}.yaml").read_text() == (SERVICES / f"{name}.yaml").read_text()


def test_every_checkpoint_passes_and_each_person_does_its_part() -> None:
    world = World(task_after=2)
    results = _results(world)
    assert {r for r, _ in results.values()} == {"passed"}, results
    decisions = [(u, p) for u, m, p in world.calls if m == "POST" and p.startswith("/releases/7")]
    # A submits, B reviews, C is the data owner, A activates.
    assert decisions == [
        ("flow-check-2", "/releases/7/decision"),
        ("flow-check-3", "/releases/7/decision"),
        ("flow-check-1", "/releases/7/activate"),
    ]
    assert world.delegations == ["flow-check-1"]
    # A tries the task of A's own run first, then B decides it.
    assert world.decisions == [("flow-check-1", 42), ("flow-check-2", 42)]
    assert ("-", "POST", "/api/v1/webhooks/smoke-example") in world.calls
    assert results["inventory"][1] == "persons 4→4, workflows 2→2, connections 1→1"


def test_the_numeric_run_id_of_the_api_passes_webhook_task_and_completion() -> None:
    """The webhook answers the run id as an integer (FLOW-095): the task of
    that run is found and its state read at the address of the same id."""
    world = World(task_after=1)
    results = _results(world)
    assert results["example"] == ("passed", "run 101"), results
    assert ("flow-check-1", "GET", "/runs/101") in world.calls
    assert ("flow-check-2", "GET", "/me/tasks") in world.calls


@pytest.mark.parametrize("run_id", ["101", True, False, -1, 0, 1.0, None, _MISSING, [101]])
def test_a_run_id_that_is_not_a_positive_integer_fails_with_the_fixed_detail(
    run_id: Any,
) -> None:
    world = World(run_id=run_id)
    results = _results(world)
    assert results["example"] == ("failed", smoke_flow.BAD_RUN_ID), results
    # Nothing is looked up for a run id the API does not give.
    assert not [p for _, _, p in world.calls if p == "/me/tasks" or p.startswith("/runs/")]
    assert results["self-approval"] == ("skipped", "example")


@pytest.mark.parametrize("task_run_id", ["101", True, 1.01e2, 102])
def test_a_task_of_another_or_a_text_run_id_is_not_the_task_of_the_run(task_run_id: Any) -> None:
    world = World(task_run_id=task_run_id)
    results = _results(world)
    assert results["example"][0] == "failed"
    assert "Zeit abgelaufen" in results["example"][1]


@pytest.mark.parametrize("task", ["42", True, -42, 0, None])
def test_a_task_id_that_is_not_a_positive_integer_is_not_taken(task: Any) -> None:
    world = World()
    smoke = _smoke(world)
    listed = (200, {"tasks": [{"ref": {"run_id": 101, "task": task}}]})
    world.answers[("flow-check-2", "GET", "/me/tasks")] = listed
    results = smoke.run()
    assert results["example"][0] == "failed"
    assert "Zeit abgelaufen" in results["example"][1]
    assert not [p for _, _, p in world.calls if p.startswith("/approvals/")]


@pytest.mark.parametrize("release_id", ["7", True, -7, 0, None])
def test_a_release_id_that_is_not_a_positive_integer_fails_with_the_fixed_detail(
    release_id: Any,
) -> None:
    world = World(
        answers={
            ("flow-check-1", "POST", "/releases"): (201, {"id": release_id, "state": "submitted"})
        }
    )
    results = _results(world)
    assert results["example"] == ("failed", smoke_flow.BAD_RELEASE_ID), results
    assert not [p for _, _, p in world.calls if p.startswith("/releases/")]


@pytest.mark.parametrize("status", ["200", True, None])
def test_a_decision_result_without_an_integer_status_fails(status: Any) -> None:
    world = World()
    smoke = _smoke(world)

    def decide(task: int, outcome: str, digest: str) -> tuple[int, Any]:
        world.decisions.append(("flow-check-2", task))
        decided: tuple[int, Any] = smoke_flow.decision_result(
            {"status": status, "body": {"decided": True}}
        )
        return decided

    smoke.b.decide = decide
    results = smoke.run()
    assert results["example"] == ("failed", smoke_flow.BAD_DECISION), results
    assert not [p for _, _, p in world.calls if p.startswith("/runs/")]


def test_a_text_id_of_the_self_approval_release_fails_with_the_fixed_detail() -> None:
    world = World()
    smoke = _smoke(world)
    api: Callable[..., tuple[int, Any]] = smoke.a.api

    def call(method: str, path: str, body: Any = None) -> tuple[int, Any]:
        if method == "POST" and path == "/releases" and "smoke-self-approval" in body["definition"]:
            return 201, {"id": "9", "slots": ["reviewer", "data_owner"]}
        return api(method, path, body)

    smoke.a.api = call
    results = smoke.run()
    assert results["self-approval"] == ("failed", smoke_flow.BAD_RELEASE_ID), results
    assert not [p for _, _, p in world.calls if p.startswith("/releases/9")]


def test_a_repeated_smoke_finds_the_example_active_and_submits_no_version() -> None:
    world = World(example="active")
    results = _results(world)
    assert {r for r, _ in results.values()} == {"passed"}, results
    assert not [p for _, m, p in world.calls if m == "POST" and p.startswith("/releases/7")]


def test_an_open_release_of_a_crashed_smoke_is_carried_on() -> None:
    world = World(example="approved")
    results = _results(world)
    assert results["example"][0] == "passed", results
    posts = [p for _, m, p in world.calls if m == "POST" and p.startswith("/releases")]
    assert posts[0] == "/releases/7/activate"


def test_four_eyes_off_lets_a_decide_the_own_run_and_b_is_not_asked() -> None:
    """ADR 0186: while four eyes are off A's vote on A's own run decides it,
    flagged; the checkpoint self-approval names the flag."""
    world = World(four_eyes=False)
    results = _results(world)
    assert {r for r, _ in results.values()} == {"passed"}, results
    assert [d for d in world.decisions if d[1] == 42] == [("flow-check-1", 42)]  # noqa: PLR2004
    assert results["self-approval"][1].endswith(", selbstfreigabe")


def test_a_run_that_does_not_complete_fails_the_example() -> None:
    world = World(run_state="failed")
    results = _results(world)
    assert results["example"] == ("failed", "Lauf / run failed")
    # The task of A's own run was tried: the self-approval is still checked.
    assert results["self-approval"][0] == "passed"


def test_a_task_that_never_comes_fails_the_example_and_skips_the_dependent_part() -> None:
    world = World(task_after=10_000)
    results = _results(world)
    assert results["example"][0] == "failed"
    assert "Zeit abgelaufen" in results["example"][1]
    assert results["self-approval"] == ("skipped", "example")
    assert results["webhook-without-token"][0] == "passed"
    assert results["schedule-without-sa"][0] == "passed"


@pytest.mark.parametrize(
    ("answer", "checkpoint"),
    [
        (
            (("flow-check-1", "POST", "/releases/9/decision"), (200, {"state": "submitted"})),
            "self-approval",
        ),
        (
            (
                ("flow-check-3", "POST", "/releases/7/decision"),
                (403, {"code": "FLOW-RELEASE-NOT-DESIGNATED"}),
            ),
            "example",
        ),
        (
            (("flow-check-1", "POST", "/releases"), (201, {"id": 7, "state": "submitted"})),
            "schedule-without-sa",
        ),
    ],
)
def test_a_refusal_that_does_not_come_fails_its_checkpoint(
    answer: tuple[tuple[str, str, str], tuple[int, Any]], checkpoint: str
) -> None:
    world = World(answers=dict([answer]))
    if checkpoint == "schedule-without-sa":
        # Only the schedule's submission is answered wrongly here.
        smoke = _smoke(world)
        world.answers = {}
        smoke.a.api = _only_schedule(smoke.a.api)
        results = smoke.run()
    else:
        results = _results(world)
    assert results[checkpoint][0] == "failed", results


def _only_schedule(api: Callable[..., tuple[int, Any]]) -> Callable[..., tuple[int, Any]]:
    def call(method: str, path: str, body: Any = None) -> tuple[int, Any]:
        if (
            method == "POST"
            and path == "/releases"
            and "name: smoke-schedule" in body["definition"]
        ):
            return 201, {"id": 11}
        return api(method, path, body)

    return call


def test_a_webhook_without_a_token_that_is_not_401_fails() -> None:
    world = World(anonymous_status=404)
    assert _results(world)["webhook-without-token"] == ("failed", "Status 404")


def test_a_count_difference_fails_the_inventory_and_names_the_counts() -> None:
    world = World(after_counts={"persons": 5, "workflows": 2, "connections": 1})
    results = _results(world)
    assert results["inventory"] == ("failed", "persons 4→5, workflows 2→2, connections 1→1")


def test_unreadable_counts_fail_the_inventory() -> None:
    world = World(
        answers={
            ("flow-check-1", "GET", "/inventory/counts"): (403, {"code": "FLOW-API-FORBIDDEN"})
        }
    )
    assert _results(world)["inventory"] == ("failed", "Zählung / counts 403 FLOW-API-FORBIDDEN")


def test_a_detail_names_codes_and_never_a_body() -> None:
    hidden = "a text of the answer that must not show"
    world = World(
        answers={
            ("flow-check-1", "POST", "/releases/7/activate"): (500, {"code": "x", "detail": hidden})
        }
    )
    results = _results(world)
    assert results["example"] == ("failed", "Aktivieren / activate 500 -")
    assert hidden not in json.dumps(results)


def _call(args: list[str], stdin: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(  # noqa: S603 - the helper under test with fixed arguments
        [sys.executable, str(HELPER), *args],
        input=stdin,
        capture_output=True,
        text=True,
        check=False,
        timeout=30,
    )


@pytest.mark.parametrize(
    "stdin",
    [
        "a\npw\nb\npw\n",  # two persons
        "a\npw\nb\npw\na\npw\n",  # the same person twice
        "a b\npw\nb\npw\nc\npw\n",  # a bad user name
        "a\n\nb\npw\nc\npw\n",  # an empty password
        "a\npw\nb\npw\nc\npw\nd\npw\n",  # four
    ],
)
def test_the_persons_on_stdin_are_checked(stdin: str) -> None:
    done = _call(
        ["--console", "https://flow.example.com", "--definitions", str(DEFINITIONS)], stdin
    )
    assert done.returncode == smoke_flow.EX_USAGE
    assert done.stdout == ""
    assert "pw" not in done.stderr


@pytest.mark.parametrize(
    "args",
    [
        [],
        ["--console", "http://flow.example.com"],
        ["--console", "https://flow.example.com", "--via"],
        ["--console", "https://flow.example.com", "--via-issuer", "https://auth.example.com"],
        ["--console", "https://flow.example.com", "--via-issuer", "https://a.example=http://k"],
        ["--console", "https://flow.example.com", "--other", "x"],
        ["--console", "https://flow.example.com", "--definitions", "/nowhere"],
    ],
)
def test_the_arguments_are_checked(args: list[str]) -> None:
    done = _call(args, "a\npw\nb\npw\nc\npw\n")
    assert done.returncode == smoke_flow.EX_USAGE
    assert done.stdout == ""


def test_a_sign_in_that_fails_names_it_and_skips_the_rest(tmp_path: Path) -> None:
    """No console answers: the first sign-in fails, nothing else is tried."""
    done = _call(
        ["--console", "https://127.0.0.1:9", "--definitions", str(DEFINITIONS)],
        "a\npw-1\nb\npw-2\nc\npw-3\n",
    )
    assert done.returncode == smoke_flow.EX_FAILED
    lines = [line.split("\t") for line in done.stdout.splitlines()]
    assert all(len(line) == 3 for line in lines), lines  # noqa: PLR2004
    assert [line[0] for line in lines] == list(smoke_flow.CHECKPOINTS)
    assert lines[0][1] == "failed"
    assert "sign-in" in lines[0][2]
    assert {line[1] for line in lines[1:]} == {"skipped"}
    assert not any(p in done.stdout + done.stderr for p in ("pw-1", "pw-2", "pw-3"))


def test_the_issuer_of_the_platform_is_reached_at_its_inner_address() -> None:
    """The smoke action of the bundle: console and issuer each at an inner address."""
    console, via, trust, directory = smoke_flow._arguments(
        [
            "--console",
            "https://flow.example.com",
            "--via",
            "https://flow-api:8444",
            "--via-issuer",
            "https://auth.example.com=https://keycloak:8443",
            "--trust",
            "/run/flow-smoke/api-ca.pem",
            "--definitions",
            str(DEFINITIONS),
        ]
    )
    assert console == "https://flow.example.com"
    assert via == {
        "https://flow.example.com": "https://flow-api:8444",
        "https://auth.example.com": "https://keycloak:8443",
    }
    assert trust == ["/run/flow-smoke/api-ca.pem"]
    assert directory == DEFINITIONS
