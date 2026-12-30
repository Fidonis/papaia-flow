"""OP-108, SE-96, T-68 (ADR 0101): providers that add-ons bring.

* ``flow-provider-networks`` writes, from the shipped add-on bundle, one
  internal, isolated network per provider with worker, poller, ingress and
  flow-egress attached and nothing else of Flow; the egress listener of the
  provider has no static target;
* names and subnets that collide are refused;
* ``flow-doctor`` checks providers of other compose projects like Flow's
  own, never trusts their role labels and refuses a ``platform`` label;
* such a provider may have one second, labelled network with containers of its
  own compose project only (ADR 0229);
* the end of its certificate is announced (ADR 0231).
"""

from __future__ import annotations

import datetime as dt
import json
import subprocess
from pathlib import Path
from typing import Any

import pytest
import yaml

from papaia_flow_contract import pki
from papaia_flow_services import doctor
from papaia_flow_services import provider_networks as pn

REPO = Path(__file__).resolve().parents[3]
BUNDLE = REPO / "deploy" / "papaia-addon"
COMPOSE = yaml.safe_load((BUNDLE / "docker-compose.yml").read_text("utf-8"))
EGRESS = json.loads((BUNDLE / "integration" / "papaia-flow" / "egress.json").read_text("utf-8"))
SOURCE = "${PAPAIA_CONFIG_DIR:?set in .env}/addons/papaia-flow/egress.json"


def test_override_attaches_only_the_peers_and_egress() -> None:
    meter = pn.AddonProvider.parse("meter=10.231.40.0/24")
    doc = pn.override(COMPOSE, [meter], SOURCE)
    assert set(doc["services"]) == {"flow-worker", "flow-poller", "flow-ingress", "flow-egress"}
    for service in pn.PEERS:
        nets = doc["services"][service]["networks"]
        before = pn._service_networks(COMPOSE, service)
        # Existing networks are kept, the provider network is added.
        assert set(nets) == set(before) | {"flow-p-meter"}
    egress = doc["services"]["flow-egress"]
    assert egress["networks"]["flow-p-meter"] == {"ipv4_address": "10.231.40.10"}
    assert egress["networks"]["flow-outside"] == {}
    assert egress["volumes"] == [
        {"type": "bind", "source": SOURCE, "target": "/etc/flow/egress.json", "read_only": True}
    ]
    net = doc["networks"]["flow-p-meter"]
    assert net["name"] == "${PAPAIA_PROJECT:-papaia}-flow-p-meter"
    assert net["internal"] is True
    assert set(net["driver_opts"].values()) == {"isolated"}
    assert net["ipam"] == {"config": [{"subnet": "10.231.40.0/24"}]}
    # flow-control and flow-api hold the database; they never join (ADR 0038).
    assert "flow-control" not in doc["services"]
    assert "flow-api" not in doc["services"]


def test_egress_listens_for_the_provider_without_targets() -> None:
    meter = pn.AddonProvider.parse("meter=10.231.40.0/24")
    out = pn.egress_config(EGRESS, [meter])
    assert out["providers"]["meter"] == {"listen": "10.231.40.10", "connect": [], "forwards": []}
    assert "10.231.40.0/24" in out["provider_subnets"]
    assert out["providers"]["files"] == EGRESS["providers"]["files"]
    assert "meter" not in EGRESS["providers"]  # the bundle's file is not changed


@pytest.mark.parametrize(
    "texts",
    [
        ["meter"],
        ["Meter=10.231.40.0/24"],
        ["meter=8.8.8.0/24"],
        ["meter=10.231.40.0/30"],
        ["meter=10.231.40.1/24"],
        ["files=10.231.40.0/24"],  # a shipped provider's network
        ["meter=10.231.21.0/25"],  # overlaps flow-p-files
        ["meter=10.231.40.0/24", "gauge=10.231.40.128/25"],
        ["meter=10.231.40.0/24", "meter=10.231.41.0/24"],
    ],
)
def test_colliding_or_unsafe_networks_are_refused(texts: list[str]) -> None:
    with pytest.raises(pn.NetworkError):
        pn.override(COMPOSE, [pn.AddonProvider.parse(t) for t in texts], SOURCE)


def test_command_writes_both_files_and_removes_the_override(tmp_path: Path) -> None:
    out, egress = tmp_path / pn.OVERRIDE_NAME, tmp_path / "egress.json"
    args = [
        "--compose",
        str(BUNDLE / "docker-compose.yml"),
        "--egress",
        str(BUNDLE / "integration" / "papaia-flow" / "egress.json"),
        "--override-out",
        str(out),
        "--egress-out",
        str(egress),
    ]
    assert pn.main([*args, "--provider", "meter=10.231.40.0/24"]) == 0
    assert "flow-p-meter" in yaml.safe_load(out.read_text("utf-8"))["networks"]
    assert json.loads(egress.read_text("utf-8"))["providers"]["meter"]["listen"] == "10.231.40.10"
    assert pn.main([*args, "--provider", "meter=1.2.3.0/24"]) == 2
    assert out.exists()
    assert pn.main(args) == 0
    assert not out.exists()


def _bundle_args(tmp_path: Path, *extra: str) -> list[str]:
    return [
        "--compose",
        str(BUNDLE / "docker-compose.yml"),
        "--egress",
        str(BUNDLE / "integration" / "papaia-flow" / "egress.json"),
        "--override-out",
        str(tmp_path / pn.OVERRIDE_NAME),
        "--egress-out",
        str(tmp_path / "egress.json"),
        *extra,
    ]


@pytest.mark.parametrize(
    ("given", "env"),
    [
        (["--subnet-base", "172.20"], {}),
        ([], {"PAPAIA_FLOW_SUBNET_BASE": "172.20"}),
    ],
)
def test_overlaps_are_judged_in_the_subnet_base_of_the_installation(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    given: list[str],
    env: dict[str, str],
) -> None:
    """OPS-22: Flow's own networks lie where PAPAIA_FLOW_SUBNET_BASE puts them."""
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    # flow-p-files of that installation is 172.20.21.0/24.
    assert pn.main(_bundle_args(tmp_path, *given, "--provider", "meter=172.20.21.0/25")) == 2
    # The default layout is no longer taken there.
    assert pn.main(_bundle_args(tmp_path, *given, "--provider", "meter=10.231.21.0/24")) == 0
    written = json.loads((tmp_path / "egress.json").read_text("utf-8"))
    assert written["providers"]["meter"]["listen"] == "10.231.21.10"
    # The bundle's own entries keep the placeholder flow-egress resolves, and
    # the override keeps the reference compose resolves.
    assert written["providers"]["files"]["listen"] == "{subnet_base}.21.10"
    override = yaml.safe_load((tmp_path / pn.OVERRIDE_NAME).read_text("utf-8"))
    assert override["services"]["flow-egress"]["networks"]["flow-p-files"] == {
        "ipv4_address": "${PAPAIA_FLOW_SUBNET_BASE:-10.231}.21.10"
    }


def test_an_invalid_subnet_base_is_refused(tmp_path: Path) -> None:
    args = _bundle_args(tmp_path, "--subnet-base", "8.8", "--provider", "meter=10.9.40.0/24")
    assert pn.main(args) == 2
    assert not (tmp_path / pn.OVERRIDE_NAME).exists()


# --- flow-doctor with providers of other projects ---------------------------------------


def _container(cid: str, nets: list[str], labels: dict[str, str]) -> dict[str, Any]:
    return {
        "Id": cid,
        "Name": f"/{cid}",
        "Config": {"Labels": labels},
        "State": {"Running": True},
        "NetworkSettings": {"Networks": dict.fromkeys(nets, {})},
    }


def _net(*members: str) -> dict[str, Any]:
    return {
        "Name": "papaia-flow-p-meter",
        "Internal": True,
        "Options": {"com.docker.network.bridge.gateway_mode_ipv4": "isolated"},
        "Containers": {m: {"Name": m} for m in members},
    }


def _fake(own: list[dict[str, Any]], other: list[dict[str, Any]], *nets: dict[str, Any]) -> Any:
    every = {c["Id"]: c for c in [*own, *other]}
    by_name = {n["Name"]: n for n in nets}
    by_project = f"label={doctor.PROJECT_LABEL}="

    def run_docker(*args: str) -> str:
        if args[0] == "ps":
            wanted = args[-1].removeprefix(by_project)
            if wanted == "papaia-flow":
                found = own
            elif wanted != args[-1]:
                found = [
                    c
                    for c in every.values()
                    if c["Config"]["Labels"].get(doctor.PROJECT_LABEL) == wanted
                ]
            else:
                found = [
                    c for c in every.values() if doctor.PROVIDER_LABEL in c["Config"]["Labels"]
                ]
            return "\n".join(c["Id"] for c in found)
        if args[:2] == ("container", "inspect"):
            return json.dumps([every[i] for i in args[2:]])
        if args[:2] == ("network", "inspect"):
            return json.dumps([by_name[n] for n in args[2:]])
        if args[0] == "exec" and args[-1] == "/proc/net/route":
            return "Iface Destination Gateway\n"
        return ""

    return run_docker


EGRESS_C = _container("egress", ["papaia-flow-p-meter"], {doctor.SERVICE_LABEL: "flow-egress"})
WORKER = _container("w1", ["papaia-flow-p-meter"], {doctor.ROLE_LABEL: "worker"})


def _meter(trust: str = "operator") -> dict[str, Any]:
    labels = {doctor.PROVIDER_LABEL: "meter", doctor.TRUST_LABEL: trust}
    return _container("meter", ["papaia-flow-p-meter"], labels)


def test_doctor_checks_a_provider_of_an_addon(capsys: pytest.CaptureFixture[str]) -> None:
    run = _fake([EGRESS_C, WORKER], [_meter()], _net("meter", "egress", "w1"))
    assert doctor.main(["--project", "papaia-flow"], run) == 0
    assert "OK    provider meter (operator)" in capsys.readouterr().out


def test_doctor_does_not_trust_role_labels_of_another_project(
    capsys: pytest.CaptureFixture[str],
) -> None:
    fake_worker = _container("intruder", ["papaia-flow-p-meter"], {doctor.ROLE_LABEL: "worker"})
    run = _fake(
        [EGRESS_C, WORKER], [_meter(), fake_worker], _net("meter", "egress", "w1", "intruder")
    )
    assert doctor.main(["--project", "papaia-flow"], run) == 1
    assert "other members ['intruder']" in capsys.readouterr().out


def test_doctor_refuses_a_platform_label_from_another_project(
    capsys: pytest.CaptureFixture[str],
) -> None:
    run = _fake([EGRESS_C, WORKER], [_meter("platform")], _net("meter", "egress", "w1"))
    assert doctor.main(["--project", "papaia-flow"], run) == 1
    assert "is 'operator'" in capsys.readouterr().out


def test_doctor_warns_when_flow_cannot_reach_the_provider(
    capsys: pytest.CaptureFixture[str],
) -> None:
    run = _fake([EGRESS_C], [_meter()], _net("meter", "egress"))
    assert doctor.main(["--project", "papaia-flow"], run) == 0
    assert "WARN  provider meter (operator): no Flow worker" in capsys.readouterr().out


# -- project prefix as a parameter (ADR 0109) -------------------------------------------------

GOLDEN_COMPOSE = """services:
  flow-worker: {networks: [flow-work]}
  flow-poller: {networks: {flow-work: {}}}
  flow-ingress: {networks: [flow-in]}
  flow-egress: {networks: {flow-outside: {}}}
networks:
  flow-work: {ipam: {config: [{subnet: 10.231.10.0/24}]}}
  flow-in: {}
  flow-outside: {}
"""
# sha256 of the two files written before the prefix became a parameter.
GOLDEN_OVERRIDE = "a3c88f2d75126c109ccb4501d3d57a262792112d5987a52695b7aa35febc20e1"
GOLDEN_EGRESS = "ebfa6ba484f7d413d0072f6768d739e1dafc655031e60ae396e7a718bb8445ec"


def _write_golden(tmp_path: Path, *extra: str) -> tuple[bytes, bytes]:
    (tmp_path / "c.yml").write_text(GOLDEN_COMPOSE)
    (tmp_path / "e.json").write_text(json.dumps({"provider_subnets": [], "providers": {}}))
    args = [
        "--compose",
        str(tmp_path / "c.yml"),
        "--egress",
        str(tmp_path / "e.json"),
        "--override-out",
        str(tmp_path / "o.yml"),
        "--egress-out",
        str(tmp_path / "x.json"),
        "--provider",
        "meter=10.231.40.0/24",
        "--provider",
        "scale=10.231.41.0/28",
        *extra,
    ]
    assert pn.main(args) == 0
    return (tmp_path / "o.yml").read_bytes(), (tmp_path / "x.json").read_bytes()


def test_default_output_is_byte_identical(tmp_path: Path) -> None:
    import hashlib  # noqa: PLC0415

    override, egress = _write_golden(tmp_path)
    assert hashlib.sha256(override).hexdigest() == GOLDEN_OVERRIDE
    assert hashlib.sha256(egress).hexdigest() == GOLDEN_EGRESS


@pytest.mark.parametrize(
    ("prefix", "name"),
    [
        ("flow", "flow-flow-p-meter"),
        ("${FLOW_PROJECT:-flow}", "${FLOW_PROJECT:-flow}-flow-p-meter"),
        (pn.DEFAULT_PREFIX, "${PAPAIA_PROJECT:-papaia}-flow-p-meter"),
    ],
)
def test_project_prefix_is_a_parameter(prefix: str, name: str) -> None:
    meter = pn.AddonProvider.parse("meter=10.231.40.0/24")
    doc = pn.override(COMPOSE, [meter], SOURCE, prefix=prefix)
    assert doc["networks"]["flow-p-meter"]["name"] == name


def test_project_prefix_on_the_command_line(tmp_path: Path) -> None:
    override, _ = _write_golden(tmp_path, "--project-prefix", "ops")
    doc = yaml.safe_load(override.decode().split("\n", 1)[1])
    assert doc["networks"]["flow-p-meter"]["name"] == "ops-flow-p-meter"


@pytest.mark.parametrize("prefix", ["", "Ops", "a b", "${X", "${x:-y}", "-ops", "a;b"])
def test_malformed_project_prefix_is_refused(prefix: str) -> None:
    meter = pn.AddonProvider.parse("meter=10.231.40.0/24")
    with pytest.raises(pn.NetworkError, match="prefix"):
        pn.override(COMPOSE, [meter], SOURCE, prefix=prefix)


# --- the core's TLS bridges on the network of the link bridge (ADR 0198, amendments) ----


def _link() -> dict[str, Any]:
    labels = {doctor.PROVIDER_LABEL: doctor.LINK_PROVIDER, doctor.TRUST_LABEL: "platform"}
    return _container("provider-link", ["papaia-flow-p-meter"], labels)


def _core(
    name: str, service: str | None = "qdrant-mcp-tls", project: str | None = "papaia"
) -> dict[str, Any]:
    labels: dict[str, str] = {}
    if service is not None:
        labels[doctor.SERVICE_LABEL] = service
    if project is not None:
        labels[doctor.PROJECT_LABEL] = project
    return _container(name, ["papaia-flow-p-meter"], labels)


TLS_BRIDGE = _core("papaia-qdrant-mcp-tls-1")
INGEST_BRIDGE = _core("papaia-qdrant-ingest-tls-1", service="qdrant-ingest-tls")


@pytest.mark.parametrize(
    "bridges",
    [[TLS_BRIDGE], [INGEST_BRIDGE], [TLS_BRIDGE, INGEST_BRIDGE]],
    ids=["search", "ingest", "both"],
)
def test_doctor_accepts_the_core_tls_bridges_on_the_link_network(
    bridges: list[dict[str, Any]], capsys: pytest.CaptureFixture[str]
) -> None:
    names = [c["Name"].lstrip("/") for c in bridges]
    run = _fake(
        [EGRESS_C, WORKER, _link()],
        bridges,
        _net("provider-link", "egress", "w1", *names),
    )
    assert doctor.main(["--project", "papaia-flow"], run) == 0
    assert "OK    provider link (platform)" in capsys.readouterr().out


@pytest.mark.parametrize(
    "intruder",
    [
        # Any other container of another project.
        _core("papaia-other-1", service="other"),
        # Only the name of the core service, without its compose label.
        _core("x-qdrant-mcp-tls-1", service=None),
        # The label without a compose project, or with Flow's own project.
        _core("y-qdrant-mcp-tls-1", project=None),
        _core("z-qdrant-mcp-tls-1", project="papaia-flow"),
    ],
)
def test_doctor_still_refuses_every_other_member_of_the_link_network(
    intruder: dict[str, Any], capsys: pytest.CaptureFixture[str]
) -> None:
    name = intruder["Name"].lstrip("/")
    run = _fake(
        [EGRESS_C, WORKER, _link()],
        [TLS_BRIDGE, intruder],
        _net("provider-link", "egress", "w1", "papaia-qdrant-mcp-tls-1", name),
    )
    assert doctor.main(["--project", "papaia-flow"], run) == 1
    assert f"network papaia-flow-p-meter has other members ['{name}']" in capsys.readouterr().out


@pytest.mark.parametrize("bridge", [TLS_BRIDGE, INGEST_BRIDGE], ids=["search", "ingest"])
def test_doctor_refuses_the_core_tls_bridge_on_any_other_provider_network(
    bridge: dict[str, Any], capsys: pytest.CaptureFixture[str]
) -> None:
    name = bridge["Name"].lstrip("/")
    run = _fake(
        [EGRESS_C, WORKER],
        [_meter(), bridge],
        _net("meter", "egress", "w1", name),
    )
    assert doctor.main(["--project", "papaia-flow"], run) == 1
    assert f"other members ['{name}']" in capsys.readouterr().out


def test_doctor_refuses_the_core_tls_bridge_next_to_an_addon_provider_named_link(
    capsys: pytest.CaptureFixture[str],
) -> None:
    labels = {doctor.PROVIDER_LABEL: doctor.LINK_PROVIDER, doctor.TRUST_LABEL: "operator"}
    addon_link = _container("addon-link", ["papaia-flow-p-meter"], labels)
    run = _fake(
        [EGRESS_C, WORKER],
        [addon_link, TLS_BRIDGE],
        _net("addon-link", "egress", "w1", "papaia-qdrant-mcp-tls-1"),
    )
    assert doctor.main(["--project", "papaia-flow"], run) == 1
    assert "other members ['papaia-qdrant-mcp-tls-1']" in capsys.readouterr().out


# --- the second network of an add-on's provider (ADR 0229) ------------------------------

FIRST, SECOND = "papaia-flow-p-meter", "meter-addon_data"
ADDON = "meter-addon"


def _member(
    name: str, project: str | None = ADDON, nets: tuple[str, ...] = (SECOND,), **labels: str
) -> dict[str, Any]:
    """A container of an add-on, by default of the provider's own project."""
    out = {f"de.fidonis.flow.{k}": v for k, v in labels.items()}
    if project is not None:
        out[doctor.PROJECT_LABEL] = project
    return _container(name, list(nets), out)


def _provider(*nets: str, project: str | None = ADDON) -> dict[str, Any]:
    return _member("meter", project, nets or (FIRST, SECOND), provider="meter", trust="operator")


def _second(
    *members: str,
    name: str = SECOND,
    label: str | None = "meter",
    options: dict[str, str] | None = None,
    **changes: Any,
) -> dict[str, Any]:
    net = {**_net(*members), "Name": name, "Driver": "bridge", "EnableIPv6": False}
    net["Options"] = {**net["Options"], **(options or {})}
    net["Labels"] = {doctor.NETWORK_LABEL: label} if label is not None else {}
    return {**net, **changes}


def _addon_report(
    others: list[dict[str, Any]], *nets: dict[str, Any], provider: dict[str, Any] | None = None
) -> doctor.Report:
    first = _net("meter", "egress", "w1")
    run = _fake([EGRESS_C, WORKER], [provider or _provider(), *others], first, *nets)
    return doctor.check("papaia-flow", run)


STORE = _member("store")


def test_doctor_accepts_one_labelled_network_to_the_addon_s_own_services(
    capsys: pytest.CaptureFixture[str],
) -> None:
    run = _fake(
        [EGRESS_C, WORKER],
        [_provider(), STORE],
        _net("meter", "egress", "w1"),
        _second("meter", "store"),
    )
    assert doctor.main(["--project", "papaia-flow"], run) == 0
    out = capsys.readouterr().out
    assert "OK    provider meter (operator)" in out
    # The second network needs no Flow worker, and nothing on it leads outside.
    assert "WARN" not in out


def test_doctor_accepts_the_second_network_while_its_service_is_stopped() -> None:
    assert _addon_report([], _second("meter")).providers["meter"] == []


@pytest.mark.parametrize(
    "intruder",
    [
        _member("intruder", "another-addon"),
        _member("intruder", "papaia"),
        # A container that no compose project owns.
        _member("intruder", None),
        # Another project's provider, also under the same provider name.
        _member("intruder", "another-addon", provider="gauge", trust="operator"),
        _member("intruder", "another-addon", provider="meter", trust="operator"),
        # Providers never reach each other (SE-96), not even within one add-on.
        _member("intruder", provider="gauge", trust="operator"),
        _member("intruder", provider="meter", trust="operator"),
    ],
    ids=["addon", "core", "no-project", "provider", "same-name", "own-provider", "own-replica"],
)
def test_doctor_refuses_a_foreign_container_on_the_second_network(
    intruder: dict[str, Any],
) -> None:
    report = _addon_report([STORE, intruder], _second("meter", "store", "intruder"))
    assert any(
        f"network {SECOND} has other members ['intruder']" in e for e in report.providers["meter"]
    ), report


@pytest.mark.parametrize(
    "labels",
    [
        {doctor.SERVICE_LABEL: "flow-egress"},
        {doctor.ROLE_LABEL: "worker"},
        {doctor.ROLE_LABEL: "ingress"},
        {doctor.ROLE_LABEL: "poller"},
        {doctor.ROLE_LABEL: "metrics"},
        {doctor.ROLE_LABEL: "notice-relay"},
        {doctor.ROLE_LABEL: "hook-edge"},
        {doctor.ROLE_LABEL: "control"},
        {doctor.SERVICE_LABEL: "flow-api"},
        {doctor.SERVICE_LABEL: "flow-db"},
    ],
    ids=lambda labels: next(iter(labels.values())),
)
def test_doctor_refuses_every_container_of_flow_on_the_second_network(
    labels: dict[str, str],
) -> None:
    """The peers of the first network are none on the second one."""
    flow = _container("flow-x", [SECOND], {**labels, doctor.PROJECT_LABEL: "papaia-flow"})
    run = _fake(
        [EGRESS_C, WORKER, flow],
        [_provider(), STORE],
        _net("meter", "egress", "w1"),
        _second("meter", "store", "flow-x"),
    )
    errors = doctor.check("papaia-flow", run).providers["meter"]
    assert f"network {SECOND} has other members ['flow-x']" in " ".join(errors)


def test_doctor_refuses_a_member_it_cannot_attribute() -> None:
    """An endpoint without a running container (another host, a stale entry)."""
    report = _addon_report([STORE], _second("meter", "store", "ep-4711"))
    assert any("other members ['ep-4711']" in e for e in report.providers["meter"]), report


def test_doctor_refuses_the_second_network_without_a_compose_project() -> None:
    """Without a project nothing is "the same project", least of all another
    container without one."""
    report = _addon_report(
        [_member("stray", None)], _second("meter", "stray"), provider=_provider(project=None)
    )
    assert any("other members ['stray']" in e for e in report.providers["meter"]), report


@pytest.mark.parametrize("label", [None, "", "gauge", "notice", "hooks", "Meter", "*"])
def test_doctor_refuses_a_second_network_not_labelled_for_the_provider(label: str | None) -> None:
    report = _addon_report([STORE], _second("meter", "store", label=label))
    assert any("exactly one allowed" in e for e in report.providers["meter"]), report


def test_doctor_refuses_a_third_network_of_an_addon_s_provider() -> None:
    three = _provider(FIRST, SECOND, "third")
    for label in ("meter", None):
        third = _second("meter", name="third", label=label)
        report = _addon_report([STORE], _second("meter", "store"), third, provider=three)
        assert any("attached to 3 networks" in e for e in report.providers["meter"]), report


def test_doctor_refuses_the_labelled_network_in_place_of_the_first_one() -> None:
    """The label opens a second network, it never replaces the one Flow owns."""
    report = _addon_report([STORE], _second("meter", "store"), provider=_provider(SECOND))
    assert any("attached to 1 networks" in e for e in report.providers["meter"]), report


@pytest.mark.parametrize(
    ("changes", "expected"),
    [
        ({"Internal": False}, "is not internal"),
        ({"Options": {}}, "gateway_mode_ipv4=nat"),
        ({"EnableIPv6": True}, "gateway_mode_ipv6=nat"),
        ({"Driver": "macvlan"}, "driver 'macvlan'"),
        ({"options": {"com.docker.network.bridge.name": "br0"}}, "bridge 'br0' of the host"),
    ],
)
def test_doctor_refuses_a_second_network_with_a_way_to_the_host_or_outside(
    changes: dict[str, Any], expected: str
) -> None:
    report = _addon_report([STORE], _second("meter", "store", **changes))
    assert any(SECOND in e and expected in e for e in report.providers["meter"]), report


def test_doctor_accepts_ipv6_with_an_isolated_gateway() -> None:
    options = {"com.docker.network.bridge.gateway_mode_ipv6": "isolated"}
    net = _second("meter", "store", EnableIPv6=True, options=options)
    assert _addon_report([STORE], net).providers["meter"] == []


def test_doctor_still_holds_the_first_network_to_its_rules() -> None:
    """The add-on's own service next to Flow's listeners stays an error."""
    run = _fake(
        [EGRESS_C, WORKER],
        [_provider(), _member("store", nets=(FIRST, SECOND))],
        _net("meter", "egress", "w1", "store"),
        _second("meter", "store"),
    )
    errors = doctor.check("papaia-flow", run).providers["meter"]
    assert errors == [f"network {FIRST} has other members ['store']"]


def _warning(container: str, net: str) -> str:
    return (
        f"provider meter can reach {container} over the networks of its add-on, and"
        f" {container} also stands on network {net}, which leads outside the add-on. If it"
        " forwards requests, the provider can reach targets that flow-egress does not allow."
        f" Check that this service is no proxy, or take it off {net} (ADR 0229)."
    )


def _outside(*members: str, name: str = "meter-addon_open", **changes: Any) -> dict[str, Any]:
    return _second(*members, name=name, label=None, **{"Internal": False, **changes})


def test_doctor_names_a_neighbour_that_also_stands_outside() -> None:
    """Docker routes nothing between the networks of a neighbour, but the
    neighbour itself could pass calls on: the operator is told, nothing fails."""
    app = _member("app", nets=(SECOND, "meter-addon_open"))
    report = _addon_report([STORE, app], _second("meter", "store", "app"), _outside("app"))
    assert report.providers["meter"] == []
    assert report.warnings["meter"] == [_warning("app", "meter-addon_open")]


@pytest.mark.parametrize(
    "changes",
    [
        {"Internal": False},
        {"Options": {}},  # the Docker host has an address there
        {"EnableIPv6": True},
        {"Driver": "macvlan"},
        {"options": {"com.docker.network.bridge.name": "br0"}},
    ],
    ids=["not-internal", "gateway", "ipv6", "driver", "host-bridge"],
)
def test_doctor_holds_the_further_networks_of_a_neighbour_to_the_same_rules(
    changes: dict[str, Any],
) -> None:
    app = _member("app", nets=(SECOND, "further"))
    net = _second("app", "store", name="further", label=None, **changes)
    report = _addon_report([STORE, app], _second("meter", "app"), net)
    assert report.warnings["meter"] == [_warning("app", "further")]


def test_doctor_counts_a_network_shared_with_another_project_as_outside() -> None:
    app = _member("app", nets=(SECOND, "shared"))
    shared = _second("app", "elsewhere", name="shared", label=None)
    report = _addon_report([app], _second("meter", "app"), shared)
    assert report.warnings["meter"] == [_warning("app", "shared")]


def test_doctor_is_silent_on_a_closed_network_of_the_addon_alone() -> None:
    app = _member("app", nets=(SECOND, "back"))
    back = _second("app", "store", name="back", label=None)
    report = _addon_report([STORE, app], _second("meter", "app"), back)
    assert not report.warnings.get("meter")


def test_doctor_follows_the_networks_of_the_addon_to_the_one_that_leads_outside() -> None:
    """provider - data - app - back - web - open: two closed networks, then the
    way out. The container with the leg outside is named, not the first one."""
    app = _member("app", nets=(SECOND, "back"))
    web = _member("web", nets=("back", "meter-addon_open", "loop"))
    # A loop back to the start ends the search.
    late = _member("late", nets=("loop", SECOND))
    nets = (
        _second("meter", "app", "late"),
        _second("app", "web", name="back", label=None),
        _second("web", "late", name="loop", label=None),
        _outside("web"),
    )
    report = _addon_report([app, web, late], *nets)
    assert report.providers["meter"] == []
    assert report.warnings["meter"] == [_warning("web", "meter-addon_open")]


def test_doctor_does_not_claim_an_enforced_egress_next_to_that_warning(
    capsys: pytest.CaptureFixture[str],
) -> None:
    app = _member("app", nets=(SECOND, "meter-addon_open"))
    run = _fake(
        [EGRESS_C, WORKER],
        [_provider(), app],
        _net("meter", "egress", "w1"),
        _second("meter", "app"),
        _outside("app"),
    )
    assert doctor.main(["--project", "papaia-flow", "--activate", "meter"], run) == 0
    out = capsys.readouterr().out
    assert "egress enforced" not in out
    assert (
        "OK    provider meter (operator): network rules met;"
        " egress depends on the neighbours named below\n" in out
    )
    assert "ACTIVATED: provider meter (operator); egress depends on the neighbours" in out


@pytest.mark.parametrize("project", ["papaia", "papaia-flow"])
def test_doctor_refuses_the_second_network_in_a_project_of_the_platform(project: str) -> None:
    """There "the same project" would be the core or Flow itself."""
    run = _fake([EGRESS_C], [_provider(project=project)], _net("meter", "egress"), _second("meter"))
    errors = doctor.check("papaia-flow", run).providers["meter"]
    assert any(f"compose project {project} of the platform" in e for e in errors), errors


def test_doctor_tells_the_project_of_the_core_from_flows_own_network() -> None:
    """The provider's first network may carry any name; Flow's own does not."""
    relay = _container("relay", ["core-papaia-flow-net"], {})
    first = {**_net("meter", "egress"), "Name": "other"}
    provider = _provider("other", SECOND, project="core")
    run = _fake([EGRESS_C, relay], [provider], first, _second("meter"))
    errors = doctor.check("papaia-flow", run).providers["meter"]
    assert any("compose project core of the platform" in e for e in errors), errors


@pytest.mark.parametrize("failures", [1, 2])
def test_doctor_looks_again_once_when_something_vanished(
    failures: int, capsys: pytest.CaptureFixture[str]
) -> None:
    good = _fake([EGRESS_C, WORKER], [_meter()], _net("meter", "egress", "w1"))
    left = [failures]

    def run(*args: str) -> str:
        if args[:2] == ("network", "inspect") and left[0]:
            left[0] -= 1
            raise subprocess.CalledProcessError(1, "docker", stderr="no such network: x\n")
        return str(good(*args))

    code = doctor.main(["--project", "papaia-flow", "--activate", "meter"], run)
    out = capsys.readouterr().out
    if failures == 1:
        assert code == 0 and "OK    provider meter" in out
    else:  # fail closed, and no traceback
        assert code != 0 and "no such network: x" in out and "ACTIVATED" not in out


def test_doctor_gives_a_shipped_provider_no_second_network_by_its_name() -> None:
    """The label of an add-on's network means nothing for Flow's own
    providers: their exceptions stay the two named ones (ADR 0199, ADR 0200)."""
    labels = {
        doctor.PROVIDER_LABEL: "files",
        doctor.TRUST_LABEL: "platform",
        doctor.PROJECT_LABEL: "papaia-flow",
    }
    files = _container("files", [FIRST, SECOND], labels)
    mate = _container("mate", [SECOND], {doctor.PROJECT_LABEL: "papaia-flow"})
    run = _fake(
        [EGRESS_C, WORKER, files, mate],
        [],
        _net("files", "egress", "w1"),
        _second("files", "mate", label="files"),
    )
    errors = doctor.check("papaia-flow", run).providers["files"]
    assert any("exactly one allowed" in e for e in errors), errors


@pytest.mark.parametrize("name", ["http", "webhook"])
def test_doctor_gives_an_addon_s_provider_no_exception_of_a_shipped_one(name: str) -> None:
    label = {"http": "notice", "webhook": "hooks"}[name]
    provider = _member("meter", ADDON, (FIRST, SECOND), provider=name, trust="operator")
    report = _addon_report([STORE], _second("meter", "store", label=label), provider=provider)
    assert any("exactly one allowed" in e for e in report.providers[name]), report


# --- the certificate of an add-on's provider (ADR 0231) ---------------------------------

NOW = dt.datetime(2026, 12, 30, 12, tzinfo=dt.UTC)
AUTHORITY = pki.Authority.create_root(now=NOW - dt.timedelta(days=200)).intermediate(
    "provider", now=NOW - dt.timedelta(days=200)
)


def _certificate_warnings(
    issued: dt.datetime | None,
    started: dt.datetime = NOW - dt.timedelta(hours=1),
    *,
    path: str = "/run/flow/provider.pem",
    own: bool = False,
    failure: Exception | None = None,
) -> list[str]:
    provider = _meter("platform" if own else "operator")
    provider["Config"]["Env"] = [f"FLOW_PROVIDER_CERT={path}"]
    provider["State"]["StartedAt"] = started.strftime("%Y-%m-%dT%H:%M:%S.123456789Z")
    flow = [EGRESS_C, WORKER]
    base = _fake(
        [*flow, provider] if own else flow,
        [] if own else [provider],
        _net("meter", "egress", "w1"),
    )

    def run_docker(*args: str) -> str:
        if args == ("exec", "meter", "head", "-c", "65536", path):
            if issued is None:
                raise failure or subprocess.CalledProcessError(1, "head")
            return AUTHORITY.issue_provider("meter", now=issued).cert_pem.decode()
        return str(base(*args))

    report = doctor.check("papaia-flow", run_docker, NOW)
    assert report.providers["meter"] == []  # a warning, no error
    return report.warnings.get("meter", [])


@pytest.mark.parametrize(
    ("age", "expected"),
    [(0.5, None), (75.9, None), (76.1, "ends on"), (89.9, "ends on"), (90.1, "ended on")],
)
def test_doctor_announces_the_end_of_the_certificate(age: float, expected: str | None) -> None:
    issued = NOW - dt.timedelta(days=age)
    warnings = _certificate_warnings(issued)
    if expected is None:
        assert warnings == []
    else:
        (warning,) = warnings
        assert expected in warning and "enrol-provider" in warning


def test_doctor_names_a_provider_that_serves_the_certificate_before() -> None:
    """The process reads its certificate once, at its start."""
    issued = NOW - dt.timedelta(days=1)
    (warning,) = _certificate_warnings(issued, started=NOW - dt.timedelta(days=80))
    assert "stop and start its add-on" in warning


def test_doctor_names_a_certificate_it_cannot_read() -> None:
    (warning,) = _certificate_warnings(None)
    assert "cannot be read" in warning
    # A file that never answers (a pipe) ends with the time limit.
    (warning,) = _certificate_warnings(None, failure=subprocess.TimeoutExpired("docker", 30))
    assert "cannot be read" in warning
    # A relative name would be an option or a file of the working directory.
    (warning,) = _certificate_warnings(NOW, path="--help")
    assert "cannot be read" in warning


def test_doctor_reads_no_certificate_of_a_shipped_provider() -> None:
    assert _certificate_warnings(None, own=True) == []
