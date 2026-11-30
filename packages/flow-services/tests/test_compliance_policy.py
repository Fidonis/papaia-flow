"""The installation's co-determination policy file (ADR 0073)."""

from __future__ import annotations

from pathlib import Path

import pytest

from papaia_flow_definition.compliance import MANDATORY_FORBIDDEN_PURPOSES, PolicyError
from papaia_flow_services.compliance_policy import ENV, codetermination_from

DEV = Path(__file__).resolve().parents[3] / "deploy/compose/dev/flow/codetermination.toml"


def test_without_a_file_there_is_no_works_council_but_the_floor() -> None:
    policy = codetermination_from({})
    assert not policy.enabled
    assert policy.forbidden == MANDATORY_FORBIDDEN_PURPOSES


def test_dev_file_is_studios_codetermined_preset() -> None:
    policy = codetermination_from({ENV: str(DEV)})
    assert policy.enabled
    assert policy.category_of("absence_statistics_aggregated") == "allowed"
    assert policy.category_of("behaviour_monitoring") == "forbidden"


@pytest.mark.parametrize(
    "content",
    [
        "[codetermination]\nenabled = true\nforbidden = ['employee_ranking']\n",
        "[other]\nenabled = true\n",
        "not toml",
    ],
    ids=["floor", "table", "syntax"],
)
def test_a_bad_file_stops_the_start(tmp_path: Path, content: str) -> None:
    path = tmp_path / "c.toml"
    path.write_text(content)
    with pytest.raises(PolicyError):
        codetermination_from({ENV: str(path)})


def test_a_missing_file_stops_the_start(tmp_path: Path) -> None:
    with pytest.raises(PolicyError):
        codetermination_from({ENV: str(tmp_path / "absent.toml")})
