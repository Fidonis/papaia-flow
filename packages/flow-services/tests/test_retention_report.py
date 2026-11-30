"""``flow-admin retention report`` matches the configuration (OP-94, B-18)."""

from __future__ import annotations

import json

import pytest

from papaia_flow_services import retention_report
from papaia_flow_services.retention import P19_DAYS, retention_from


def _rows(env: dict[str, str]) -> dict[tuple[str, str], tuple[int, int]]:
    rows = retention_report.report(retention_from(env), retention_report.restore_point_days(env))
    return {(r.data_class, r.kind): (r.retention_days, r.effective_days) for r in rows}


def test_the_report_follows_the_configuration() -> None:
    env = {"FLOW_RUN_PAYLOAD_DAYS": "10", "FLOW_RESTORE_POINT_DAYS": "14"}
    rows = _rows(env)
    # GW-30 configured, capped by P-19 of the class; plus the restore points.
    assert rows[("internal", "run payload, succeeded")] == (10, 24)
    assert rows[("special", "run payload, other ends")] == (30, 44)
    assert rows[("employee", "run payload, other ends")] == (30, 44)
    assert rows[("personal", "event payload")] == (30, 44)  # GW-34
    assert rows[("personal", "event payload, dropped")] == (14, 28)
    assert rows[("personal", "run metadata")] == (90, 104)  # GW-32
    # The report and the purge use the same rule.
    purge = retention_from(env)
    assert all(
        rows[(c, "run payload, succeeded")][0] == purge.days("succeeded", c) for c in P19_DAYS
    )


def test_the_report_refuses_values_outside_their_bounds(capsys: pytest.CaptureFixture[str]) -> None:
    code = retention_report.main(["retention", "report"], {"FLOW_RESTORE_POINT_DAYS": "45"})
    assert code == 2  # noqa: PLR2004
    assert "GW-35" in capsys.readouterr().err


def test_text_and_json_output(capsys: pytest.CaptureFixture[str]) -> None:
    assert retention_report.main(["retention", "report"], {}) == 0
    text = capsys.readouterr().out
    assert "gone after" in text and "professional_secret" in text
    assert retention_report.main(["retention", "report", "--json"], {}) == 0
    body = json.loads(capsys.readouterr().out)
    assert body["restore_point_days"] == 30  # noqa: PLR2004
    assert len(body["rows"]) == 6 * len(P19_DAYS)
