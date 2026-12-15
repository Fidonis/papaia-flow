"""The receiver of add-on events at the address the platform core renders
(ADR 0185, core 1.13.0, contract generation 23).

The core writes the receiver's address of ``events.receive`` as it writes
one of the catalog: ``http://flow-link-in:8446`` in ``standard`` and
``https`` under a name of the certificate of ``flow-link-in`` under
``kritis`` only, then the path with the entry slug and the event. The relay
``flow-link-in`` forwards bytes; flow-ingress serves the listener, with that
certificate under ``kritis``."""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml
from starlette.routing import Route

from papaia_flow_services import event_secrets, ingress_service, link_receiver, platform_catalog

ROOT = Path(__file__).resolve().parents[3]
MANIFEST = yaml.safe_load((ROOT / "deploy" / "papaia-addon" / "papaia-app.yaml").read_text())
PAIR = {"FLOW_LINK_CERT": "/tls/tls.crt", "FLOW_LINK_KEY": "/tls/tls.key"}


@pytest.mark.parametrize("profile", ["", "standard"])
def test_standard_serves_plain_http_even_with_the_suite_pki(profile: str) -> None:
    # The core names the receiver with http in standard, also when it hands
    # the suite PKI over.
    assert ingress_service.link_tls({"FLOW_SECURITY_PROFILE": profile, **PAIR}) == (None, None)
    assert ingress_service.link_tls({"FLOW_SECURITY_PROFILE": profile}) == (None, None)


def test_kritis_serves_the_certificate_of_the_relay() -> None:
    env = {"FLOW_SECURITY_PROFILE": "kritis", **PAIR}
    assert ingress_service.link_tls(env) == ("/tls/tls.crt", "/tls/tls.key")


@pytest.mark.parametrize(
    "env",
    [
        {"FLOW_SECURITY_PROFILE": "kritis", "FLOW_LINK_CERT": "/tls/tls.crt"},
        {"FLOW_SECURITY_PROFILE": "standard", "FLOW_LINK_KEY": "/tls/tls.key"},
        {"FLOW_SECURITY_PROFILE": "strict", **PAIR},
    ],
)
def test_a_wrong_listener_setting_stops_the_start(env: dict[str, str]) -> None:
    with pytest.raises(ValueError, match=r"FLOW_LINK_CERT|FLOW_SECURITY_PROFILE"):
        ingress_service.link_tls(env)


def test_kritis_refuses_a_listener_without_its_certificate_files(tmp_path: Path) -> None:
    env = {
        "FLOW_SECURITY_PROFILE": "kritis",
        "FLOW_LINK_CERT": str(tmp_path / "tls.crt"),
        "FLOW_LINK_KEY": str(tmp_path / "tls.key"),
        "FLOW_LINK_TLS_DIR": str(tmp_path),
    }
    with pytest.raises(SystemExit, match="tls.crt"):
        ingress_service.require_link_tls(env)
    (tmp_path / "tls.crt").write_text("cert")
    (tmp_path / "tls.key").write_text("key")
    ingress_service.require_link_tls(env)
    # Nothing to check in standard: the listener serves plain HTTP there.
    ingress_service.require_link_tls({**env, "FLOW_SECURITY_PROFILE": "standard"})


@pytest.mark.parametrize(
    ("entry", "event"),
    [
        ("paperless.documents", "document.added"),
        ("espocrm.crm", "account.created"),
        ("espocrm.crm", "opportunity.won"),
        ("espocrm.crm", "case.created"),
    ],
)
def test_the_path_of_the_core_reaches_the_link_of_the_entry(entry: str, event: str) -> None:
    receive = MANIFEST["events"]["receive"]
    # As the core fills the path (tools/lib/events.py); the sender appends /<event>.
    slug = entry.replace(".", "-")
    path = receive["path"].format(provider="any", entry=entry, entry_slug=slug) + f"/{event}"
    matched = Route(link_receiver.ROUTE, lambda _r: None, methods=["POST"]).path_regex.fullmatch(
        path
    )
    assert matched is not None, path
    # The link the receiver looks up is the one Flow derives from the catalog
    # entry (ADR 0136), and the key of its secret in FLOW_EVENT_SECRETS.
    assert matched["addon"] == platform_catalog.link_name(entry) == slug
    assert matched["event"] == event
    found, problems = event_secrets.parse(f"{slug}:{'A' * 43}=")
    assert problems == []
    assert set(found) == {matched["addon"]}
