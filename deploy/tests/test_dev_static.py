"""Static checks of the development environment (no containers needed)."""

from __future__ import annotations

import json
from pathlib import Path

import yaml

DEV = Path(__file__).resolve().parents[1] / "compose" / "dev"
REALM = json.loads((DEV / "keycloak" / "flow-dev-realm.template.json").read_text())
COMPOSE = yaml.safe_load((DEV / "docker-compose.yml").read_text())

ROLES = {
    "flow-user",
    "flow-author",
    "flow-reviewer",
    "flow-operator",
    "flow-auditor",
    "flow-admin",
    "flow-breakglass",
    "flow-deployer",
    "flow-service-identity",
}


def test_realm_has_all_flow_roles() -> None:
    names = {r["name"] for r in REALM["roles"]["realm"]}
    assert names >= ROLES


def test_every_role_except_marker_has_a_synthetic_holder() -> None:
    held = {role for u in REALM["users"] for role in u.get("realmRoles", [])}
    assert ROLES - {"flow-service-identity"} <= held


def test_users_are_synthetic() -> None:
    for user in REALM["users"]:
        email = user.get("email")
        assert email is None or email.endswith("@example.org"), email
        for cred in user.get("credentials", []):
            assert cred["value"].startswith("${"), "passwords come from .env"


def test_deployer_never_combined_with_reviewer_or_admin() -> None:
    # OP-111 / B-26: flow-deployer only on CI service accounts, never with review rights.
    for user in REALM["users"]:
        roles = set(user.get("realmRoles", []))
        if "flow-deployer" in roles:
            assert not roles & {"flow-reviewer", "flow-admin"}
            assert user["username"].startswith("service-account-")


def test_person_id_is_the_fixed_user_id() -> None:
    """ADR 0069: person_id is the Keycloak user id; the compose file names one."""
    ids = {u["username"]: u["id"] for u in REALM["users"] if "id" in u}
    assert len(set(ids.values())) == len(ids)
    env = COMPOSE["services"]["flow-api"]["environment"]
    assert env["FLOW_BOOTSTRAP_ADMIN"] == ids["adam.admin"]
    mappers = [
        m for c in REALM["clients"] for m in c.get("protocolMappers", [])
        if m["config"].get("claim.name") == "person_id"
    ]  # fmt: skip
    assert mappers
    assert all(
        m["protocolMapper"] == "oidc-usermodel-property-mapper"
        and m["config"]["user.attribute"] == "id"
        for m in mappers
    )


def test_images_match_core_pins() -> None:
    images = {name: svc["image"] for name, svc in COMPOSE["services"].items()}
    assert images["keycloak"] == "quay.io/keycloak/keycloak:26.7.0"
    assert images["flow-db"] == "postgres:18.7"


def test_ports_bind_to_loopback_only() -> None:
    for svc in COMPOSE["services"].values():
        for port in svc.get("ports", []):
            assert port.startswith("127.0.0.1:"), port


def test_secrets_are_not_inline() -> None:
    text = (DEV / "docker-compose.yml").read_text()
    for key in ("POSTGRES_PASSWORD", "KC_BOOTSTRAP_ADMIN_PASSWORD", "KC_DB_PASSWORD"):
        for line in text.splitlines():
            if key in line:
                assert "${" in line, line


# --- profile "flow" (WP8, ADR 0036) ----------------------------------------------------

FLOW = {n: s for n, s in COMPOSE["services"].items() if "flow" in s.get("profiles", [])}
NETWORKS = COMPOSE["networks"]


def _nets(svc: dict[str, object]) -> set[str]:
    nets = svc.get("networks", [])
    return set(nets) if isinstance(nets, (list, dict)) else set()


def test_flow_profile_has_every_service() -> None:
    assert set(FLOW) == {
        "flow-pki-init",
        "flow-control",
        "flow-api",
        "flow-ingress",
        "flow-worker",
        "flow-poller",
        "provider-files",
        "provider-schedule",
        "provider-sql",
        "flow-egress",
        "flow-prometheus",
    }
    assert "profiles" not in COMPOSE["services"]["flow-db"]  # the base stack stays as it was


def test_only_the_api_is_published_and_only_on_loopback() -> None:
    # ADR 0040, 0044: the REST API of flow-api on 127.0.0.1; nothing else.
    for name, svc in FLOW.items():
        if name == "flow-api":
            assert svc["ports"] == ["127.0.0.1:58443:8444"]
            assert svc["environment"]["FLOW_API_PORT"] == "8444"
        else:
            assert "ports" not in svc, name


def test_workers_have_no_database_access() -> None:
    # B-04: neither a DSN nor a network with the database.
    worker = FLOW["flow-worker"]
    assert "FLOW_DSN" not in worker["environment"]
    assert not _nets(worker) & _nets(COMPOSE["services"]["flow-db"])


PROVIDERS = ("files", "schedule", "sql")


def test_provider_network_is_internal_isolated_and_the_provider_has_one_network() -> None:
    for name in PROVIDERS:
        net = NETWORKS[f"flow-p-{name}"]
        assert net["internal"] is True
        assert net["driver_opts"]["com.docker.network.bridge.gateway_mode_ipv4"] == "isolated"
        assert _nets(FLOW[f"provider-{name}"]) == {f"flow-p-{name}"}
    for name in ("flow-data", "flow-workers"):
        assert NETWORKS[name]["internal"] is True
    # Only flow-egress has a leg outside (ADR 0021).
    outside = {n for n, s in FLOW.items() if "flow-outside" in _nets(s)}
    assert outside == {"flow-egress"}


def test_members_of_provider_networks_carry_a_role() -> None:
    members = {n for n, s in FLOW.items() if "flow-p-files" in _nets(s)}
    assert members == {
        "provider-files",
        "flow-egress",
        "flow-worker",
        "flow-ingress",
        "flow-poller",
        "flow-prometheus",
    }
    for name in members - {"provider-files", "flow-egress"}:
        assert FLOW[name]["labels"]["de.fidonis.flow.role"] in {
            "worker",
            "ingress",
            "poller",
            "metrics",  # flow-prometheus scrapes the provider (ADR 0098)
        }
    # The stream bridge reaches only flow-ingress; the sql stand-in only workers.
    on = {p: {n for n, s in FLOW.items() if f"flow-p-{p}" in _nets(s)} for p in PROVIDERS}
    assert on["schedule"] == {"provider-schedule", "flow-ingress", "flow-prometheus"}
    assert on["sql"] == {"provider-sql", "flow-worker"}
    assert FLOW["provider-sql"]["environment"]["FLOW_PROVIDER"] == "sql-standin"


def test_flow_control_is_in_no_provider_network() -> None:
    # It holds the database connection (ADR 0038); pull polling runs in flow-poller.
    # The API left the leader (ADR 0044): no published port, no identity provider.
    # flow-redeem carries only relayed secret redemptions of flow-ingress (ADR 0053).
    # flow-idp reaches only the identity provider: person tokens are verified
    # and exchanged in flow-control (ADR 0055).
    # flow-m-control carries /metrics to flow-prometheus only (ADR 0081).
    # flow-siem-out reaches only the SIEM channel of flow-egress (ADR 0098).
    assert _nets(FLOW["flow-control"]) == {
        "flow-data",
        "flow-workers",
        "flow-commands",
        "flow-redeem",
        "flow-idp",
        "flow-m-control",
        "flow-siem-out",
    }
    assert NETWORKS["flow-idp"].get("internal") is True
    idp_members = {n for n, svc in COMPOSE["services"].items() if "flow-idp" in _nets(svc)}
    assert idp_members == {"flow-control", "keycloak"}
    assert not {n for n in NETWORKS if n.startswith("flow-p-")} & _nets(FLOW["flow-control"])
    poller = FLOW["flow-poller"]
    assert "FLOW_DSN" not in poller["environment"]
    assert not _nets(poller) & _nets(COMPOSE["services"]["flow-db"])


def test_ingress_uses_the_restricted_role_not_the_owner() -> None:
    dsn = FLOW["flow-ingress"]["environment"]["FLOW_DSN"]
    assert dsn.startswith("postgresql://flow_ingress:")
    assert "flow_owner" not in dsn
    assert "FLOW_INGRESS_DB_PASSWORD" in FLOW["flow-control"]["environment"]


def test_api_uses_its_own_role_and_reaches_control_only_by_commands() -> None:
    # SE-39 e, ADR 0044: own role, never the owner; commands over mTLS.
    api = FLOW["flow-api"]
    assert api["environment"]["FLOW_DSN"].startswith("postgresql://flow_api:")
    assert "flow_owner" not in api["environment"]["FLOW_DSN"]
    assert "FLOW_API_DB_PASSWORD" in FLOW["flow-control"]["environment"]
    assert api["environment"]["FLOW_CONTROL_URL"] == "https://flow-control:8445"
    assert FLOW["flow-control"]["environment"]["FLOW_COMMAND_PORT"] == "8445"
    assert NETWORKS["flow-commands"]["internal"] is True
    on = {n for n, s in FLOW.items() if "flow-commands" in _nets(s)}
    assert on == {"flow-api", "flow-control"}
    assert not _nets(api) & {"flow-workers", *(n for n in NETWORKS if n.startswith("flow-p-"))}


def test_ingress_relays_redemptions_on_its_own_network() -> None:
    # ADR 0053: flow-ingress reaches flow-control only on flow-redeem, with
    # its service client certificate; flow-control knows the provider CA and
    # publishes the egress targets that flow-egress reads (T-06).
    ingress, control = FLOW["flow-ingress"], FLOW["flow-control"]
    assert NETWORKS["flow-redeem"]["internal"] is True
    assert {n for n, s in FLOW.items() if "flow-redeem" in _nets(s)} == {
        "flow-ingress",
        "flow-control",
    }
    assert ingress["environment"]["FLOW_CONTROL_URL"] == "https://flow-control:8445"
    assert ingress["environment"]["FLOW_CLIENT_CERT"].endswith("client-ingress.pem")
    assert "flow-commands" not in _nets(ingress)
    env = control["environment"]
    assert env["FLOW_PROVIDER_CA"] == "/run/flow/provider-ca.pem"
    targets = env["FLOW_EGRESS_TARGETS"]
    assert targets in FLOW["flow-egress"]["command"]
    egress_vols = [v for v in FLOW["flow-egress"]["volumes"] if isinstance(v, dict)]
    assert any(v.get("source") == "flow-dev-egress" and v["read_only"] for v in egress_vols)


def test_each_service_mounts_only_its_own_pki_directory() -> None:
    for name, svc in FLOW.items():
        for vol in svc.get("volumes", []):
            if isinstance(vol, dict) and vol.get("source") == "flow-dev-pki":
                assert vol["read_only"] is True, name
                assert vol["volume"]["subpath"], name


def test_flow_secrets_are_not_inline() -> None:
    for svc in FLOW.values():
        for key, value in (svc.get("environment") or {}).items():
            if "DSN" in key:
                assert (
                    "${FLOW_DEV_DB_PASSWORD" in value
                    or "${FLOW_DEV_INGRESS_DB_PASSWORD" in value
                    or "${FLOW_DEV_API_DB_PASSWORD" in value
                )


def test_image_is_built_from_the_lock_file() -> None:
    dockerfile = (DEV.parents[1] / "images" / "flow" / "Dockerfile").read_text()
    assert "--frozen" in dockerfile
    assert "USER 10001" in dockerfile
    assert "AS conformance" in dockerfile
    ignore = (DEV.parents[2] / ".dockerignore").read_text().splitlines()
    assert ignore[1] == "**"  # nothing but sources and the lock file, never .env
