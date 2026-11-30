"""``flow-doctor --secrets``: stored secrets their contract does not declare (FLOW-112)."""

from __future__ import annotations

import pytest

from papaia_flow_services import doctor, secrets_doctor
from papaia_flow_services.secrets_doctor import Stored

FILES = Stored("sa-stock-files", "token", "files@1", frozenset())
HTTP = Stored("crm", "token", "http@1", frozenset({"token", "username", "password"}))


def test_only_names_the_contract_does_not_declare_are_findings() -> None:
    lost = Stored("gone", "password", "sqlx@1", frozenset(), known=False)
    leased = Stored("hook", "current", "webhook@1", None)
    assert secrets_doctor.findings([HTTP, FILES, lost, leased]) == [FILES, lost]


def test_the_report_names_connection_secret_and_contract_never_a_value() -> None:
    lines, code = secrets_doctor.report([FILES])
    assert code == secrets_doctor.EX_FINDINGS
    assert lines == [
        "ERROR secrets: Geheimnisse wie im Vertrag nicht bestanden:"
        " sa-stock-files: token (Vertrag files@1 sieht es nicht vor);"
        " das Geheimnis löschen oder die Verbindung auf einen Vertrag umstellen, der es vorsieht"
    ]
    unknown = Stored("gone", "password", "sqlx@1", frozenset(), known=False)
    lines, _ = secrets_doctor.report([unknown])
    assert "gone: password (Vertrag sqlx@1 unbekannt)" in lines[0]
    assert secrets_doctor.report([]) == (
        ["OK    secrets: Geheimnisse wie im Vertrag (keine Abweichung)"],
        0,
    )


def test_main_reads_with_the_role_of_flow_control(capsys: pytest.CaptureFixture[str]) -> None:
    seen: list[str] = []

    async def load(dsn: str) -> list[Stored]:
        seen.append(dsn)
        return [HTTP, FILES]

    code = secrets_doctor.main({"FLOW_DSN": "postgresql://flow_control@db/flow"}, load)
    assert code == secrets_doctor.EX_FINDINGS
    assert seen == ["postgresql://flow_control@db/flow"]
    assert "sa-stock-files: token" in capsys.readouterr().out


def test_main_without_settings_or_database_is_not_checked(
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert secrets_doctor.main({}) == secrets_doctor.EX_UNCHECKED
    assert capsys.readouterr().out == "ERROR secrets: not checked (settings)\n"

    async def broken(dsn: str) -> list[Stored]:
        raise OSError("password=hunter2 at db")

    assert secrets_doctor.main({"FLOW_DSN": "postgresql://x@db/flow"}, broken) == 2  # noqa: PLR2004
    out = capsys.readouterr().out
    assert out == "ERROR secrets: not checked (OSError)\n"
    assert "hunter2" not in out


def test_flow_doctor_has_the_mode(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(secrets_doctor, "main", lambda: 7)
    assert doctor.main(["--secrets"]) == 7  # noqa: PLR2004
