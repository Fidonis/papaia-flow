"""The bundle smoke answers the installer's questions from the manifest (FLO-44, FLO-48).

The smoke test seeds ``.env.example`` as ``papaia-ctl addon install`` does:
``GENERATE_*`` values become throw-away secrets, every ``CHANGE_ME`` is answered
from the questions of the manifest (``env_prompts``): the smoke's own answer,
else the value of the core (``default_from_core``), else the default of the
question, else a throw-away secret for a secret question. A question that none
of these answers fails the smoke with its name, before any container starts.
"""

from __future__ import annotations

import re
import shutil
from pathlib import Path
from typing import Any

import pytest
import smoke_answers
import yaml

ROOT = Path(__file__).resolve().parents[2]
SHIPPED = ROOT / "deploy" / "papaia-addon"
SMOKE_ANSWERS = SHIPPED / "tests" / "smoke-answers.txt"
CORE_ENV = {
    "PAPAIA_CONFIG_DIR": "/srv/smoke/cfg",
    "OIDC_ISSUER": "https://keycloak:8443/realms/papaia",
    "UID": "1000",
}


def _token() -> str:
    _token.count += 1  # type: ignore[attr-defined]
    return f"generated{_token.count:02d}"  # type: ignore[attr-defined]


@pytest.fixture(autouse=True)
def _reset_token() -> None:
    _token.count = 0  # type: ignore[attr-defined]


def _manifest(bundle: Path = SHIPPED) -> dict[str, Any]:
    data = yaml.safe_load((bundle / "papaia-app.yaml").read_text(encoding="utf-8"))
    assert isinstance(data, dict)
    return data


def _values(lines: list[str]) -> dict[str, str]:
    pairs = (line.split("=", 1) for line in lines if line and not line.startswith("#"))
    return {key: value for key, value in pairs}


def _seed(
    answers: dict[str, str] | None = None,
    core: dict[str, str] | None = None,
    example: str | None = None,
    manifest: dict[str, Any] | None = None,
) -> list[str]:
    return smoke_answers.seed(
        example if example is not None else (SHIPPED / ".env.example").read_text(encoding="utf-8"),
        manifest if manifest is not None else _manifest(),
        smoke_answers.read_answers(SMOKE_ANSWERS.read_text(encoding="utf-8"))
        if answers is None
        else answers,
        CORE_ENV if core is None else core,
        token=_token,
    )


def test_the_shipped_bundle_is_answered_completely() -> None:
    """The smoke on the release head gets past its questions (FLOW-R6)."""
    values = _values(_seed())
    left = [
        key
        for key, value in values.items()
        if value == "CHANGE_ME" or value.startswith("GENERATE_")
    ]
    assert left == []
    # From the core, as `addon install` takes them.
    assert values["PAPAIA_CONFIG_DIR"] == CORE_ENV["PAPAIA_CONFIG_DIR"]
    # The bundle mounts nothing of the backup target; the journal service runs
    # as the account of the core's configuration (ADR 0182).
    assert "PAPAIA_BACKUP_DIR" not in values
    assert values["PAPAIA_FLOW_JOURNAL_UID"] == CORE_ENV["UID"]
    # The smoke's own answers.
    assert values["PAPAIA_FLOW_INSTALLATION_ID"] == "smoke"
    assert values["PAPAIA_FLOW_CONNECT_CLIENT_SECRET"] == ""
    # Generated per run, never a fixed value in the repository.
    for key in (
        "PAPAIA_FLOW_DB_PASSWORD",
        "PAPAIA_FLOW_API_DB_PASSWORD",
        "PAPAIA_FLOW_INGRESS_DB_PASSWORD",
    ):
        assert values[key].startswith("generated"), key
    assert len({values[k] for k in values if values[k].startswith("generated")}) == _token.count  # type: ignore[attr-defined]


def test_comments_and_order_of_the_example_stay() -> None:
    example = (SHIPPED / ".env.example").read_text(encoding="utf-8").splitlines()
    seeded = _seed()
    # The keys of the core follow the lines of the example (CORE_KEYS).
    core_lines = [line for line in seeded[len(example) :] if not line.startswith("#")]
    assert [line.split("=", 1)[0] for line in core_lines] == ["PAPAIA_CONFIG_DIR"]
    seeded = seeded[: len(example)]
    assert len(seeded) == len(example)
    for before, after in zip(example, seeded, strict=True):
        if not before or before.startswith("#"):
            assert after == before
        else:
            assert after.split("=", 1)[0] == before.split("=", 1)[0]


def test_every_question_without_a_default_needs_an_answer_of_the_smoke() -> None:
    """Each answer of the smoke file belongs to a question or a setting of the run."""
    answers = smoke_answers.read_answers(SMOKE_ANSWERS.read_text(encoding="utf-8"))
    prompts = _manifest()["env_prompts"]
    for key in answers:
        assert key in prompts, f"{key} is no question of the manifest"


def _with_new_prompt(tmp_path: Path, prompt: dict[str, Any]) -> tuple[str, dict[str, Any]]:
    bundle = tmp_path / "papaia-addon"
    shutil.copytree(SHIPPED, bundle)
    manifest = _manifest(bundle)
    manifest["env_prompts"]["PAPAIA_FLOW_NEW_QUESTION"] = prompt
    example = (bundle / ".env.example").read_text(
        encoding="utf-8"
    ) + "PAPAIA_FLOW_NEW_QUESTION=CHANGE_ME\n"
    return example, manifest


def test_a_new_prompt_without_default_fails_with_its_name(tmp_path: Path) -> None:
    example, manifest = _with_new_prompt(tmp_path, {"label": "A new question", "type": "text"})
    with pytest.raises(smoke_answers.AnswerError) as caught:
        _seed(example=example, manifest=manifest)
    assert any("PAPAIA_FLOW_NEW_QUESTION" in problem for problem in caught.value.problems)
    assert "PAPAIA_FLOW_NEW_QUESTION" in str(caught.value)


def test_the_command_names_the_unanswered_prompt(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    bundle = tmp_path / "papaia-addon"
    shutil.copytree(SHIPPED, bundle)
    manifest = _manifest(bundle)
    manifest["env_prompts"]["PAPAIA_FLOW_NEW_QUESTION"] = {
        "label": "A new question",
        "type": "text",
    }
    (bundle / "papaia-app.yaml").write_text(yaml.safe_dump(manifest), encoding="utf-8")
    with (bundle / ".env.example").open("a", encoding="utf-8") as handle:
        handle.write("PAPAIA_FLOW_NEW_QUESTION=CHANGE_ME\n")
    core = tmp_path / "core.env"
    core.write_text("".join(f"{k}={v}\n" for k, v in CORE_ENV.items()), encoding="utf-8")
    out = tmp_path / "smoke.env"
    argv = ["--bundle", str(bundle), "--answers", str(SMOKE_ANSWERS), "--core-env", str(core)]
    assert smoke_answers.main([*argv, "--out", str(out)]) == 1
    assert "PAPAIA_FLOW_NEW_QUESTION" in capsys.readouterr().err
    assert not out.exists()


def test_the_command_writes_the_answered_file_for_the_owner_only(tmp_path: Path) -> None:
    core = tmp_path / "core.env"
    core.write_text("".join(f"{k}={v}\n" for k, v in CORE_ENV.items()), encoding="utf-8")
    run = tmp_path / "run.txt"
    run.write_text(
        "PAPAIA_PROJECT=papaia-smoke\nPAPAIA_FLOW_IMAGE=papaia-flow:addon-smoke\n", encoding="utf-8"
    )
    out = tmp_path / "smoke.env"
    argv = ["--bundle", str(SHIPPED), "--answers", str(SMOKE_ANSWERS), "--answers", str(run)]
    assert smoke_answers.main([*argv, "--core-env", str(core), "--out", str(out)]) == 0
    assert out.stat().st_mode & 0o777 == 0o600
    values = _values(out.read_text(encoding="utf-8").splitlines())
    assert values["PAPAIA_PROJECT"] == "papaia-smoke"
    assert values["PAPAIA_FLOW_IMAGE"] == "papaia-flow:addon-smoke"
    assert not re.search(r"=(CHANGE_ME|GENERATE_)", out.read_text(encoding="utf-8"))


def test_a_prompt_with_a_default_takes_it(tmp_path: Path) -> None:
    example, manifest = _with_new_prompt(
        tmp_path, {"label": "Q", "type": "text", "default": "fine"}
    )
    assert _values(_seed(example=example, manifest=manifest))["PAPAIA_FLOW_NEW_QUESTION"] == "fine"


def test_a_secret_prompt_gets_a_throw_away_value(tmp_path: Path) -> None:
    example, manifest = _with_new_prompt(tmp_path, {"label": "Q", "secret": True})
    assert _values(_seed(example=example, manifest=manifest))[
        "PAPAIA_FLOW_NEW_QUESTION"
    ].startswith("generated")


def test_a_value_of_the_core_that_is_missing_fails_with_the_name() -> None:
    core = {k: v for k, v in CORE_ENV.items() if k != "OIDC_ISSUER"}
    with pytest.raises(smoke_answers.AnswerError) as caught:
        _seed(core=core)
    assert caught.value.problems == [
        "OIDC_ISSUER: unanswered prompt 'Keycloak issuer URL' "
        "(no answer of the smoke, the core has no OIDC_ISSUER, no default)"
    ]


def test_a_change_me_without_a_question_fails(tmp_path: Path) -> None:
    example = (SHIPPED / ".env.example").read_text(
        encoding="utf-8"
    ) + "PAPAIA_FLOW_STRAY=CHANGE_ME\n"
    with pytest.raises(smoke_answers.AnswerError) as caught:
        _seed(example=example)
    assert caught.value.problems == [
        "PAPAIA_FLOW_STRAY: CHANGE_ME without a question in env_prompts"
    ]


@pytest.mark.parametrize(
    ("key", "value", "problem"),
    [
        ("PAPAIA_FLOW_TENANT", "Not A Tenant", "PAPAIA_FLOW_TENANT: the answer does not match"),
        (
            "PAPAIA_FLOW_EVIDENCE_PLAIN_YEARS",
            "11",
            "PAPAIA_FLOW_EVIDENCE_PLAIN_YEARS: the answer is above 10",
        ),
        (
            "PAPAIA_FLOW_EVIDENCE_PLAIN_YEARS",
            "two",
            "PAPAIA_FLOW_EVIDENCE_PLAIN_YEARS: the answer is no integer",
        ),
        ("PAPAIA_FLOW_UNKNOWN", "zz9", "PAPAIA_FLOW_UNKNOWN: no line in .env.example"),
        ("PAPAIA_FLOW_DB_PASSWORD", "fixed", "PAPAIA_FLOW_DB_PASSWORD: generated per run"),
    ],
)
def test_an_answer_is_checked_against_its_question(key: str, value: str, problem: str) -> None:
    answers = smoke_answers.read_answers(SMOKE_ANSWERS.read_text(encoding="utf-8"))
    answers[key] = value
    with pytest.raises(smoke_answers.AnswerError) as caught:
        _seed(answers=answers)
    assert any(found.startswith(problem) for found in caught.value.problems), caught.value.problems
    # A rejected answer is named, its value never printed (it may be a secret).
    assert all(
        value not in found.split(":", 1)[1]
        for found in caught.value.problems
        if found.startswith(key)
    )


@pytest.mark.parametrize(
    "text",
    [
        "lower=x\n",
        "PAPAIA_FLOW_TENANT=a\nPAPAIA_FLOW_TENANT=b\n",
        "PAPAIA_FLOW_TENANT\n",
        "PAPAIA_FLOW_TENANT=a\x00b\n",
    ],
)
def test_a_malformed_answer_file_is_refused(text: str) -> None:
    with pytest.raises(smoke_answers.AnswerError):
        smoke_answers.read_answers(text)


def test_comments_and_blank_lines_of_the_answer_file_are_skipped() -> None:
    assert smoke_answers.read_answers("# note\n\nPAPAIA_FLOW_TENANT=smoke\n") == {
        "PAPAIA_FLOW_TENANT": "smoke"
    }


def test_the_keys_of_the_core_come_last_and_never_from_the_example() -> None:
    """The core owns these keys and passes them after the add-on's .env
    (core 1.10.0); the bundle names them commented out only (Flow #14)."""
    shipped = smoke_answers.read_answers(SMOKE_ANSWERS.read_text(encoding="utf-8"))
    lines = _seed(answers={**shipped, "PAPAIA_PROJECT": "papaia-smoke"})
    values = _values(lines)
    assert values["PAPAIA_PROJECT"] == "papaia-smoke"
    assert values["PAPAIA_CONFIG_DIR"] == CORE_ENV["PAPAIA_CONFIG_DIR"]
    config = CORE_ENV["PAPAIA_CONFIG_DIR"]
    assert lines[-2:] == ["PAPAIA_PROJECT=papaia-smoke", f"PAPAIA_CONFIG_DIR={config}"]
    example = (SHIPPED / ".env.example").read_text(encoding="utf-8")
    for key in smoke_answers.CORE_KEYS:
        assert not any(line.startswith(f"{key}=") for line in example.splitlines()), key
    with pytest.raises(smoke_answers.AnswerError) as caught:
        _seed(example=example + "PAPAIA_MODE=standalone\n")
    assert caught.value.problems == ["PAPAIA_MODE: a line of the core in .env.example"]
