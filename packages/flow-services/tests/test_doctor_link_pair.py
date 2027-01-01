"""``flow-doctor`` and the networks the core makes for a link bridge and the
service of an installed add-on (ADR 0198, amendment). Such a network carries
the label ``de.fidonis.papaia.link`` (``<module>:<add-on>``), is internal,
gives the Docker host no address and has exactly two members, the bridge and
the service. Every other second network of the bridge stays an error."""

from __future__ import annotations

from typing import Any

import pytest
from test_provider_networks import EGRESS_C, WORKER, _container, _fake, _link, _net

from papaia_flow_services import doctor

PAIR = "papaia-flow-link-addon"
LABEL = "papaia-flow:mail"
ISOLATED = {doctor.ISOLATED_OPTION: "isolated"}


def _pair_net(
    *,
    members: tuple[str, ...] = ("provider-link", "addon-service"),
    label: str | None = LABEL,
    internal: bool = True,
    options: dict[str, str] | None = None,
) -> dict[str, Any]:
    return {
        "Name": PAIR,
        "Driver": "bridge",
        "Internal": internal,
        "Options": ISOLATED if options is None else options,
        "Labels": {} if label is None else {doctor.LINK_LABEL: label},
        "Containers": {m: {"Name": m} for m in members},
    }


def _bridge() -> dict[str, Any]:
    link = _link()
    link["NetworkSettings"]["Networks"][PAIR] = {}
    return link


def _service(
    project: str | None = "papaia-mail",
    service: str | None = "mail-api",
    name: str = "addon-service",
) -> dict[str, Any]:
    labels: dict[str, str] = {}
    if project is not None:
        labels[doctor.PROJECT_LABEL] = project
    if service is not None:
        labels[doctor.SERVICE_LABEL] = service
    return _container(name, [PAIR], labels)


def _run(
    pair: dict[str, Any],
    capsys: pytest.CaptureFixture[str],
    second: dict[str, Any] | None = None,
) -> tuple[int, str]:
    member = second or _service()
    own = [EGRESS_C, WORKER, _bridge()]
    other = [_container("another", [PAIR], {})]
    # A member of Flow's own project is among the containers Flow's project lists.
    (
        own if member["Config"]["Labels"].get(doctor.PROJECT_LABEL) == "papaia-flow" else other
    ).append(member)
    run = _fake(own, other, _net("provider-link", "egress", "w1"), pair)
    code = doctor.main(["--project", "papaia-flow"], run)
    return code, capsys.readouterr().out


def test_a_labelled_internal_network_of_two_is_accepted(
    capsys: pytest.CaptureFixture[str],
) -> None:
    code, out = _run(_pair_net(), capsys)
    assert code == 0, out
    assert "OK    provider link (platform)" in out


def test_a_plain_internal_network_is_refused_and_the_message_names_the_option(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Compose ``internal: true`` sets ``Internal`` and nothing else: Docker
    still gives the host an address, so the core sets the driver option."""
    code, out = _run(_pair_net(options={}), capsys)
    assert code == 1
    assert "gateway_mode_ipv4=nat" in out
    assert "com.docker.network.bridge.gateway_mode_ipv4=isolated" in out


def test_a_network_without_the_label_is_still_a_second_network(
    capsys: pytest.CaptureFixture[str],
) -> None:
    code, out = _run(_pair_net(label=None), capsys)
    assert code == 1
    assert "exactly one allowed" in out


@pytest.mark.parametrize("label", ["", "addon", "Papaia Flow:addon", "a:b:c"])
def test_a_label_that_is_no_module_and_add_on_is_refused(
    label: str, capsys: pytest.CaptureFixture[str]
) -> None:
    code, out = _run(_pair_net(label=label), capsys)
    assert code == 1
    assert "<module>:<add-on>" in out


@pytest.mark.parametrize(
    "members",
    [
        ("provider-link",),
        ("provider-link", "addon-service", "another"),
        ("addon-service", "another"),
    ],
    ids=["one", "three", "without the bridge"],
)
def test_a_labelled_network_has_exactly_two_members_and_one_is_the_bridge(
    members: tuple[str, ...], capsys: pytest.CaptureFixture[str]
) -> None:
    code, out = _run(_pair_net(members=members), capsys)
    assert code == 1
    assert "exactly two members" in out


def test_a_labelled_network_that_is_not_internal_is_refused(
    capsys: pytest.CaptureFixture[str],
) -> None:
    code, out = _run(_pair_net(internal=False), capsys)
    assert code == 1
    assert "is not internal" in out


def test_the_label_opens_no_second_network_for_another_provider(
    capsys: pytest.CaptureFixture[str],
) -> None:
    labels = {doctor.PROVIDER_LABEL: "meter", doctor.TRUST_LABEL: "platform"}
    meter = _container("meter", ["papaia-flow-p-meter", PAIR], labels)
    run = _fake(
        [EGRESS_C, WORKER, meter],
        [],
        _net("meter", "egress", "w1"),
        _pair_net(members=("meter", "addon-service")),
    )
    assert doctor.main(["--project", "papaia-flow"], run) == 1
    assert "exactly one allowed" in capsys.readouterr().out


def test_the_bridge_network_itself_keeps_its_rules(capsys: pytest.CaptureFixture[str]) -> None:
    run = _fake(
        [EGRESS_C, WORKER, _bridge()],
        [_container("intruder", ["papaia-flow-p-meter"], {}), _service()],
        _net("provider-link", "egress", "w1", "intruder"),
        _pair_net(),
    )
    assert doctor.main(["--project", "papaia-flow"], run) == 1
    assert "other members ['intruder']" in capsys.readouterr().out


def test_the_second_member_must_not_be_of_flows_own_compose_project(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """A control service of this module in a labelled network is no add-on."""
    own = _service(project="papaia-flow", service="flow-control", name="addon-service")
    code, out = _run(_pair_net(), capsys, own)
    assert code == 1
    assert "container of Flow's own compose project" in out


def test_the_second_member_must_belong_to_a_compose_project(
    capsys: pytest.CaptureFixture[str],
) -> None:
    code, out = _run(_pair_net(), capsys, _service(project=None))
    assert code == 1
    assert "no container of a compose project" in out


@pytest.mark.parametrize(
    "member",
    [
        {"project": "papaia-other", "service": "other-api"},
        {"project": "papaia", "service": "mailbox"},  # a prefix of the letters is no name
    ],
)
def test_the_second_member_must_name_the_add_on_of_the_label(
    member: dict[str, str], capsys: pytest.CaptureFixture[str]
) -> None:
    code, out = _run(_pair_net(), capsys, _service(**member))
    assert code == 1
    assert "does not name the add-on 'mail'" in out


@pytest.mark.parametrize(
    "member",
    [
        {"project": "papaia-mail", "service": None},
        {"project": "papaia", "service": "mail-api"},
        {"project": "mail", "service": "x"},
    ],
    ids=["project", "service", "project equal"],
)
def test_the_add_on_is_named_by_its_project_or_its_service(
    member: dict[str, Any], capsys: pytest.CaptureFixture[str]
) -> None:
    code, out = _run(_pair_net(), capsys, _service(**member))
    assert code == 0, out
