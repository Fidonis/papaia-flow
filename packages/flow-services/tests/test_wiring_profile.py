"""Security profile ``kritis`` for the settings of notifications, bundles,
links of add-ons, recovery and limits (ADR 0118), the export key of
flow-pki and the series of events of add-ons."""

from __future__ import annotations

from pathlib import Path

import pytest
from api_support import reset_api
from engine_support import dsn, run  # noqa: F401
from services_support import rig

from papaia_flow_contract.metrics import Registry
from papaia_flow_interpreter.evaluator import Evaluator
from papaia_flow_services import egress, pki_cli
from papaia_flow_services.ops_metrics import ControlMetrics
from papaia_flow_services.security_profile import ProfileError, enforce, findings

KRITIS = {"FLOW_SECURITY_PROFILE": "kritis"}
CONTROL = {"FLOW_GOVERNANCE_KEY": "/run/flow/governance.pem"}
API = {"FLOW_API_PORT": "8444"}

WEAK: list[tuple[dict[str, str], str]] = [
    ({"FLOW_CONSOLE_URL": "http://flow.example.test"}, "FLOW_CONSOLE_URL"),
    ({"FLOW_PUBLIC_URL": "http://flow.example.test"}, "FLOW_PUBLIC_URL"),
    ({"FLOW_LINK_BRIDGES": "archive=http://provider-link:8443"}, "FLOW_LINK_BRIDGES"),
    (
        {"FLOW_LINK_BRIDGES": "archive=https://a:8443, crm=http://b:8443"},
        "FLOW_LINK_BRIDGES",
    ),
    ({"FLOW_LINK_SERVERS": "tools=http://archive:8000/mcp"}, "FLOW_LINK_SERVERS"),
    ({"FLOW_NOTIFY_MAIL_MAX_CLASS": "personal"}, "FLOW_NOTIFY_MAIL_MAX_CLASS"),
    ({"FLOW_NOTIFY_MAIL_MAX_CLASS": "nonsense"}, "FLOW_NOTIFY_MAIL_MAX_CLASS"),
    ({"FLOW_NOTIFY_WEBHOOK_MAX_CLASS": "confidential"}, "FLOW_NOTIFY_WEBHOOK_MAX_CLASS"),
    (CONTROL, "FLOW_EXPORT_KEY"),
    ({**CONTROL, "FLOW_EXPORT_KEY": "/run/flow/governance.pem"}, "FLOW_EXPORT_KEY"),
    (API, "FLOW_API_RATE_PER_S"),
    ({**API, "FLOW_API_RATE_PER_S": "0"}, "FLOW_API_RATE_PER_S"),
]


@pytest.mark.parametrize(("env", "variable"), WEAK)
def test_kritis_refuses_the_weak_value(env: dict[str, str], variable: str) -> None:
    assert [f.variable for f in findings(env)] == [variable]
    assert enforce(env) == "standard"
    with pytest.raises(ProfileError, match=variable):
        enforce({**KRITIS, **env})


def test_kritis_accepts_the_values_of_the_addon() -> None:
    env = {
        **KRITIS,
        **CONTROL,
        **API,
        "FLOW_CONSOLE_URL": "https://flow.example.test",
        "FLOW_PUBLIC_URL": "https://flow.example.test",
        "FLOW_LINK_BRIDGES": "archive=https://provider-link:8443",
        "FLOW_LINK_SERVERS": "tools=https://archive.example.test/mcp",
        "FLOW_NOTIFY_MAIL_MAX_CLASS": "internal",
        "FLOW_NOTIFY_WEBHOOK_MAX_CLASS": "public",
        "FLOW_EXPORT_KEY": "/run/flow/export.pem",
        "FLOW_API_RATE_PER_S": "20",
    }
    assert findings(env) == []
    # Unset: nothing of it is in use.
    assert findings({}) == []


def test_flow_pki_writes_a_key_for_bundles_apart_from_the_anchor_key(tmp_path: Path) -> None:
    assert "export.pem" in pki_cli.keys(tmp_path)
    export = (tmp_path / "export.pem").read_bytes()
    assert export.startswith(b"-----BEGIN PRIVATE KEY-----")
    assert export != (tmp_path / "governance.pem").read_bytes()
    assert (tmp_path / "export.pem").stat().st_mode & 0o777 == 0o600  # noqa: PLR2004
    assert pki_cli.keys(tmp_path) == []
    assert (tmp_path / "export.pem").read_bytes() == export


def test_flow_egress_takes_the_name_of_a_provider_from_its_environment() -> None:
    config = {
        "provider_subnets": [],
        "providers": {
            "link": {"listen": "10.0.0.1", "connect": [], "name_env": "FLOW_EGRESS_LINK_PROVIDER"},
            "files": {"listen": "10.0.0.2", "connect": []},
        },
    }
    named = egress.named_providers(config, {"FLOW_EGRESS_LINK_PROVIDER": "archive_standin"})
    assert set(named["providers"]) == {"archive_standin", "files"}
    assert named["providers"]["archive_standin"]["listen"] == "10.0.0.1"
    # Not set: no listener for it at all.
    assert set(egress.named_providers(config, {})["providers"]) == {"files"}
    with pytest.raises(ValueError, match="FLOW_EGRESS_LINK_PROVIDER"):
        egress.named_providers(config, {"FLOW_EGRESS_LINK_PROVIDER": "files"})
    with pytest.raises(ValueError, match="FLOW_EGRESS_LINK_PROVIDER"):
        egress.named_providers(config, {"FLOW_EGRESS_LINK_PROVIDER": "No Name"})


def test_events_of_addons_are_counted_by_state_without_their_content(
    dsn: str,  # noqa: F811
    tmp_path: Path,
) -> None:
    evaluator = Evaluator()

    async def body() -> None:
        async with rig(dsn, tmp_path, evaluator) as r:
            await reset_api(r.env.dsn)
            await r.env.pool.execute(
                "INSERT INTO flow_api.link_events (addon, event, state, reason, body)"
                " VALUES ('archive', 'document_added', 'quarantined', 'schema', '{\"p\":1}'),"
                " ('archive', 'document_added', 'quarantined', 'format', 'x'),"
                " ('archive', 'document_added', 'refused', 'signature', NULL)"
            )
            registry = Registry()
            ControlMetrics(r.env.pool, registry)
            exposed = await registry.render()
            assert 'flow_link_events{state="quarantined"} 2' in exposed
            assert 'flow_link_events{state="refused"} 1' in exposed
            assert "document_added" not in exposed

    try:
        run(body())
    finally:
        evaluator.close()
