"""FLO-54-A1, FLO-54-A5: no code step, and none later without sandbox and probes."""

from __future__ import annotations

from pathlib import Path

import pytest

import check_code_step

SANDBOX = """\
[sandbox]
own_process = true
network = "none"
filesystem = "none"
credentials = "none"
time_limit_ms = 1000
memory_limit_bytes = 67108864
"""
PROBES = "version: 1\nprobes:\n" + "".join(
    f"  - {{id: {name}-{n}, class: {name}}}\n"
    for name in check_code_step.PROBE_CLASSES
    for n in range(check_code_step.PROBES_PER_CLASS)
)


def _seed(root: Path, sandbox: str | None = SANDBOX, probes: str | None = PROBES) -> Path:
    security = root / "tests" / "security"
    security.mkdir(parents=True)
    if sandbox is not None:
        (security / "code_step_sandbox.toml").write_text(sandbox)
    if probes is not None:
        (security / "code_step_probes.yaml").write_text(probes)
    return root


def test_this_repository_ships_no_code_step() -> None:
    names = check_code_step.catalogue()
    assert check_code_step.code_kinds(names) == []
    assert check_code_step.check(check_code_step.REPO_ROOT, names) == []


def test_the_catalogue_lists_step_types_triggers_and_provider_blocks() -> None:
    names = check_code_step.catalogue()
    assert {"transform", "llm", "approval", "manual", "form"} <= set(names)
    assert {"sql/query", "sql/execute", "mqtt/publish"} <= set(names)
    assert names == sorted(set(names))


@pytest.mark.parametrize(
    "name",
    ["code", "script", "python/run", "tools/exec", "shell/command", "wasm.call", "run_javascript"],
)
def test_a_block_that_runs_code_is_recognised(name: str) -> None:
    assert check_code_step.code_kinds(["transform", name, "sql/query"]) == [name]


@pytest.mark.parametrize("name", ["barcode/scan", "base64/decode", "files/describe", "postcode"])
def test_ordinary_names_are_not_taken_for_code(name: str) -> None:
    assert check_code_step.code_kinds([name]) == []


def test_a_code_step_without_sandbox_and_probes_fails(tmp_path: Path) -> None:
    problems = check_code_step.check(tmp_path, ["transform", "code"])
    assert len(problems) == 2  # noqa: PLR2004
    assert "code_step_sandbox.toml" in problems[0]
    assert "code_step_probes.yaml" in problems[1]


def test_a_code_step_with_sandbox_and_its_own_probes_passes(tmp_path: Path) -> None:
    assert check_code_step.check(_seed(tmp_path), ["transform", "code"]) == []


@pytest.mark.parametrize(
    ("old", "new", "word"),
    [
        ('network = "none"', 'network = "egress"', "network"),
        ('filesystem = "none"', 'filesystem = "read-only"', "filesystem"),
        ('credentials = "none"', 'credentials = "run-token"', "credentials"),
        ("own_process = true", "own_process = false", "own_process"),
        ("time_limit_ms = 1000", "time_limit_ms = 0", "time_limit_ms"),
        ("memory_limit_bytes = 67108864\n", "", "memory_limit_bytes"),
    ],
)
def test_a_weaker_sandbox_fails(tmp_path: Path, old: str, new: str, word: str) -> None:
    assert old in SANDBOX
    problems = check_code_step.check(
        _seed(tmp_path, sandbox=SANDBOX.replace(old, new)), ["python/run"]
    )
    assert len(problems) == 1
    assert word in problems[0]


def test_the_probes_of_expressions_do_not_count_for_a_code_step(tmp_path: Path) -> None:
    thin = "version: 1\nprobes:\n  - {id: one, class: network}\n"
    problems = check_code_step.check(_seed(tmp_path, probes=thin), ["code"])
    assert len(problems) == 1
    assert "filesystem" in problems[0]


def test_the_command_lists_the_catalogue_and_fails_on_a_finding(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    assert check_code_step.main(["--list"]) == 0
    assert "sql/query" in capsys.readouterr().out.splitlines()
    monkeypatch.setattr(check_code_step, "catalogue", lambda: ["code"])
    assert check_code_step.main(["--root", str(tmp_path)]) == 1
    assert "FLO-54" in capsys.readouterr().err
