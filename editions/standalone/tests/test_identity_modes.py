"""Identity of the standalone delivery: bundled provider and external OIDC (FLO-18)."""

from __future__ import annotations

import json
import socket
from pathlib import Path
from typing import Any

import pytest
from harness import ADMIN_PERSON, HEALTHY, Delivery

OK, FAILED, USAGE, REFUSED = 0, 1, 2, 3
ISSUER = "https://id.example.org/realms/works"
PERSON = "7d3f0c1e-1111-4222-8333-444455556666"
EXCHANGE = "FLOW_OIDC_TOKEN_EXCHANGE"  # noqa: S105 - the name of a setting


def _free_port() -> str:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return str(probe.getsockname()[1])


def _settings(delivery: Delivery) -> dict[str, str]:
    text = (delivery.home / "config" / "install.env").read_text()
    lines = [line for line in text.splitlines() if "=" in line and not line.startswith("#")]
    return dict(line.split("=", 1) for line in lines)


def _state(delivery: Delivery) -> set[str]:
    return {p.name for p in delivery.home.iterdir() if p.name in ("config", "secrets", "logs")}


def _external(delivery: Delivery, *more: str) -> Any:
    return delivery.run(
        "install", "--host", "flow.example.com", "--port", _free_port(),
        "--idp=external", "--issuer", ISSUER, "--admin", PERSON, *more,
    )  # fmt: skip


def _protocol(delivery: Delivery) -> list[dict[str, Any]]:
    files = sorted((delivery.home / "logs").glob("smoke-*.jsonl"))
    return [json.loads(line) for line in files[-1].read_text().splitlines()][1:]


# --- way a: the bundled identity provider -------------------------------------


def test_the_bundled_provider_gets_the_administrator_named_at_the_installation(
    delivery: Delivery,
) -> None:
    done = delivery.run(
        "install", "--host", "flow.example.com", "--port", _free_port(), "--admin", "erika.muster"
    )
    assert done.code == OK, done.err
    settings = _settings(delivery)
    assert settings["FLOW_IDP_MODE"] == "bundled"
    assert settings["FLOW_ADMIN_NAME"] == "erika.muster"
    # The id the identity provider gave the person is the first administrator of Flow.
    assert settings["FLOW_BOOTSTRAP_ADMIN"] == ADMIN_PERSON
    assert all(profiles.count("idp-bundled") == 1 for profiles in delivery.flags("--profile"))
    assert delivery.verbs()[:3] == ["up", "run", "up"]


def test_the_first_password_is_a_random_secret_and_never_a_default(delivery: Delivery) -> None:
    done = delivery.run("install", "--host", "flow.example.com", "--port", _free_port())
    assert done.code == OK, done.err
    assert _settings(delivery)["FLOW_ADMIN_NAME"] == "flow-admin"
    text = (delivery.home / "secrets" / "secrets.env").read_text()
    secrets = dict(line.split("=", 1) for line in text.splitlines())
    first = secrets["FLOW_ADMIN_INITIAL_PASSWORD"]
    assert len(first) == 64 and first not in ("admin", "password", "flow-admin")
    logs = "".join(p.read_text() for p in (delivery.home / "logs").iterdir())
    assert first not in done.out + done.err + logs
    assert not any(first in word for call in delivery.calls() for word in call)
    assert "secrets/secrets.env" in done.out


def test_install_again_keeps_the_administrator(delivery: Delivery) -> None:
    port = _free_port()
    assert delivery.run("install", "--host", "flow.example.com", "--port", port).code == OK
    before = (delivery.home / "config" / "install.env").read_bytes()
    delivery.scenario(run_output="realm flow: present\nadmin-person=another-id\n")
    assert delivery.run("install").code == OK
    assert (delivery.home / "config" / "install.env").read_bytes() == before
    other = delivery.run("install", "--admin", "someone.else")
    assert other.code == USAGE


def test_a_setup_that_names_no_administrator_fails(delivery: Delivery) -> None:
    delivery.scenario(run_output="realm flow: created\n")
    done = delivery.run("install", "--host", "flow.example.com", "--port", _free_port())
    assert done.code == FAILED
    assert "state=installing" in (delivery.home / "config" / "installed").read_text()


# --- way b: an identity provider the installer does not manage ----------------


def test_external_oidc_starts_without_the_bundled_provider(delivery: Delivery) -> None:
    done = _external(delivery)
    assert done.code == OK, done.err
    settings = _settings(delivery)
    assert settings["FLOW_IDP_MODE"] == "external"
    assert settings["FLOW_OIDC_ISSUER"] == ISSUER
    assert settings["FLOW_BOOTSTRAP_ADMIN"] == PERSON
    # Endpoints come from the discovery document of the issuer.
    assert settings["FLOW_OIDC_JWKS_URL"] == "" and settings["FLOW_IDP_TOKEN_URL"] == ""
    assert settings["FLOW_DIRECTORY_SOURCE"] == ""
    assert settings[EXCHANGE] == "on"
    # The one way to the issuer: through flow-egress, to its address only.
    assert settings["FLOW_ISSUER_TARGET"] == "https://id.example.org"
    assert settings["FLOW_ISSUER_PROXY"] == "http://10.231.22.10:3128"
    assert settings["FLOW_EDGE_IDP_CONF"] == "./edge/idp-external.conf"
    assert all(profiles == [] for profiles in delivery.flags("--profile"))
    # No identity provider is started or set up; the services start at once.
    assert delivery.verbs() == ["up"]
    assert not any("flow-idp" in word for call in delivery.calls() for word in call)


def test_the_issuer_is_checked_in_one_container_before_any_change(delivery: Delivery) -> None:
    assert _external(delivery).code == OK
    calls = delivery.calls()
    check = next(i for i, call in enumerate(calls) if call[:1] == ["run"])
    first_compose = next(
        i for i, call in enumerate(calls) if call[:1] == ["compose"] and "up" in call
    )
    assert check < first_compose
    words = calls[check]
    assert ISSUER in words and "--read-only" in words and "--cap-drop" in words
    assert "no-new-privileges:true" in words


@pytest.mark.parametrize(
    ("code", "part"),
    [(10, "nicht erreichbar"), (11, "anderen Aussteller"), (12, "Endpunkte")],
)
def test_a_wrong_issuer_stops_the_install_before_the_services_start(
    delivery: Delivery, code: int, part: str
) -> None:
    """FLO-18-A4: plain text, nothing written, nothing started."""
    delivery.scenario(issuer=code, issuer_output="")
    done = _external(delivery)
    assert done.code == REFUSED
    assert part in done.err and ISSUER in done.err
    assert _state(delivery) == set()
    assert delivery.verbs() == []


def test_a_provider_without_token_exchange_is_recorded_and_named(delivery: Delivery) -> None:
    delivery.scenario(issuer_output="origin=https://id.example.org\ntoken_exchange=no\n")
    done = _external(delivery)
    assert done.code == OK, done.err
    assert _settings(delivery)[EXCHANGE] == "off"
    assert "Token-Tausch" in done.out and "Dienstkonto" in done.out


def test_an_answer_of_the_check_that_is_not_understood_is_refused(delivery: Delivery) -> None:
    delivery.scenario(issuer_output="origin=https://id.example.org;id\ntoken_exchange=yes\n")
    done = _external(delivery)
    assert done.code == REFUSED
    assert _state(delivery) == set()


def test_claims_client_and_audience_of_the_external_provider(delivery: Delivery) -> None:
    done = _external(
        delivery, "--audience", "flow-api", "--client-id", "flow-engine-prod",
        "--roles-claim", "roles", "--groups-claim", "groups", "--person-claim", "sub",
    )  # fmt: skip
    assert done.code == OK, done.err
    settings = _settings(delivery)
    assert settings["FLOW_OIDC_AUDIENCE"] == "flow-api"
    assert settings["FLOW_IDP_CLIENT_ID"] == "flow-engine-prod"
    assert (
        settings["FLOW_OIDC_ROLES_CLAIM"],
        settings["FLOW_OIDC_GROUPS_CLAIM"],
        settings["FLOW_OIDC_PERSON_CLAIM"],
    ) == ("roles", "groups", "sub")


def test_an_own_ca_of_the_issuer_is_kept_with_the_settings(delivery: Delivery) -> None:
    ca = delivery.home.parent / "issuer-ca.pem"
    ca.write_text("-----BEGIN CERTIFICATE-----\nMIIB\n-----END CERTIFICATE-----\n")
    done = _external(delivery, "--issuer-ca", str(ca))
    assert done.code == OK, done.err
    assert (delivery.home / "config" / "trust" / "issuer-ca.pem").read_text() == ca.read_text()
    assert _settings(delivery)["FLOW_IDP_TRUST"] == "/etc/flow/trust/issuer-ca.pem"


def test_inputs_of_the_external_provider_are_checked_at_the_boundary(delivery: Delivery) -> None:
    host = ["install", "--host", "flow.example.com", "--port", "8443"]
    external = [*host, "--idp=external", "--issuer", ISSUER, "--admin", PERSON]
    bad: tuple[list[str], ...] = (
        [*host, "--idp=external", "--admin", PERSON],  # no issuer
        [*host, "--idp=external", "--issuer", ISSUER],  # no administrator
        [*host, "--idp=external", "--issuer", "http://id.example.org/realms/x", "--admin", PERSON],
        [*host, "--idp=external", "--issuer", f"{ISSUER}?x=1", "--admin", PERSON],
        [*host, "--idp=external", "--issuer", "https://user@id.example.org", "--admin", PERSON],
        [*host, "--idp=external", "--issuer", "https://" + "a" * 2050, "--admin", PERSON],
        [*host, "--idp=external", "--issuer", ISSUER, "--admin", "a b"],
        [*host, "--issuer", ISSUER],  # an issuer needs --idp=external
        [*host, "--admin", "Erika Muster"],
        [*external, "--roles-claim", "roles;id"],
        [*external, "--audience", "flow api"],
        [*external, "--client-id", "x" * 200],
        [*external, "--issuer-ca", "/nonexistent/ca.pem"],
        [*external, "--issuer-ca", "/etc/hostname"],  # no certificate
    )
    for args in bad:
        done = delivery.run(*args)
        assert done.code == USAGE, args
        assert _state(delivery) == set(), args
    assert delivery.calls() == []


def test_the_identity_mode_of_an_installation_cannot_be_changed(delivery: Delivery) -> None:
    assert _external(delivery).code == OK
    other = delivery.run("install", "--idp=bundled")
    assert other.code == USAGE
    assert "external" in other.err


# --- smoke test per identity mode ----------------------------------------------


def test_the_smoke_test_of_the_bundled_provider_refuses_default_passwords(
    delivery: Delivery,
) -> None:
    assert delivery.run("install", "--host", "flow.example.com", "--port", _free_port()).code == OK
    done = delivery.run("smoke")
    assert done.code == OK, done.out + done.err
    assert [c["checkpoint"] for c in _protocol(delivery)] == [
        "services",
        "readiness",
        "edge",
        "http-redirect",
        "api-without-token",
        "default-passwords",
        "roles",
        "directory",
        "check-persons",
        "code-sign-in",
        "example",
        "webhook-without-token",
        "schedule-without-sa",
        "self-approval",
        "chain",
        "secrets",
        "inventory",
        "check-persons-removed",
    ]
    # A sign-in that is let in fails the checkpoint.
    delivery.scenario(exec={"flow-api": 1})
    again = delivery.run("smoke")
    assert again.code == FAILED
    failed = [c for c in _protocol(delivery) if c["result"] != "bestanden"]
    assert "default-passwords" in [c["checkpoint"] for c in failed]


def test_the_smoke_test_of_external_oidc_needs_no_bundled_provider(
    delivery: Delivery, tmp_path: Path
) -> None:
    assert _external(delivery).code == OK
    secret = tmp_path / "check.password"
    secret.write_text("password of the check account, made for the test\n")
    secret.chmod(0o600)
    accounts = tmp_path / "accounts"
    accounts.write_text(f"ops-check-1:{secret}\nops-check-2:{secret}\nops-check-3:{secret}\n")
    accounts.chmod(0o600)
    assert delivery.run("check-accounts", "--file", str(accounts)).code == OK
    delivery.scenario(services={k: v for k, v in HEALTHY.items() if k != "flow-idp"})
    done = delivery.run("smoke")
    assert done.code == OK, done.out + done.err
    assert [c["checkpoint"] for c in _protocol(delivery)] == [
        "services",
        "readiness",
        "edge",
        "http-redirect",
        "api-without-token",
        "roles",
        "check-persons",
        "code-sign-in",
        "example",
        "webhook-without-token",
        "schedule-without-sa",
        "self-approval",
        "chain",
        "secrets",
        "inventory",
    ]
    probes = [" ".join(call) for call in delivery.calls() if "exec" in call]
    assert any(f"{ISSUER}/.well-known/openid-configuration" in probe for probe in probes)


def test_an_installation_made_before_the_identity_modes_keeps_running(delivery: Delivery) -> None:
    """Settings without the lines of this version mean the bundled provider, no http port."""
    assert delivery.run("install", "--host", "flow.example.com", "--port", _free_port()).code == OK
    path = delivery.home / "config" / "install.env"
    known = ("FLOW_IDP_MODE=", "FLOW_HTTP_PORT=", "FLOW_ADMIN_NAME=", "FLOW_EDGE_IDP_CONF=")
    path.write_text(
        "".join(
            line
            for line in path.read_text().splitlines(keepends=True)
            if not line.startswith(known)
        )
    )
    before = len(delivery.flags("--profile"))
    assert delivery.run("install").code == OK
    again = delivery.flags("--profile")[before:]
    assert again and all(profiles.count("idp-bundled") == 1 for profiles in again)
    assert delivery.run("smoke").code == OK
