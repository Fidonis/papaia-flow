"""``flowctl install`` and ``flowctl uninstall`` (FLO-17, SA-01 to SA-04, SA-13)."""

from __future__ import annotations

import hashlib
import re
import socket
import stat
from pathlib import Path

from harness import Delivery

OK, FAILED, USAGE, REFUSED = 0, 1, 2, 3


def _secrets(delivery: Delivery) -> dict[str, str]:
    text = (delivery.home / "secrets" / "secrets.env").read_text()
    return dict(line.split("=", 1) for line in text.splitlines() if "=" in line)


def _state(delivery: Delivery) -> set[str]:
    """What the installer writes: nothing of it exists before a refused start."""
    return {p.name for p in delivery.home.iterdir() if p.name in ("config", "secrets", "logs")}


def _free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return int(probe.getsockname()[1])


def test_install_starts_the_delivery_and_names_the_address(delivery: Delivery) -> None:
    port = _free_port()
    done = delivery.run("install", "--host", "flow.example.com", "--port", str(port))
    assert done.code == OK, done.err
    assert f"https://flow.example.com:{port}/" in done.out
    # The identity provider first, then its setup, then every service.
    assert delivery.verbs()[:3] == ["up", "run", "up"]
    config = (delivery.home / "config" / "install.env").read_text()
    assert "FLOW_PUBLIC_HOST=flow.example.com" in config
    assert f"FLOW_OIDC_ISSUER=https://flow.example.com:{port}/idp/realms/flow" in config
    assert "state=installed" in (delivery.home / "config" / "installed").read_text()


def test_the_default_port_is_left_out_of_the_address(delivery: Delivery) -> None:
    # Port 443 may be taken on the machine of the test; the recorded runtime
    # says the edge of this installation holds it.
    delivery.scenario(edge=["papaia-flow-flow-edge-1"])
    (delivery.home / "config").mkdir()
    (delivery.home / "config" / "installed").write_text("state=installing\n")
    done = delivery.run("install", "--host", "flow.example.com")
    assert done.code == OK, done.err
    assert "https://flow.example.com/" in done.out
    config = (delivery.home / "config" / "install.env").read_text()
    assert "FLOW_OIDC_ISSUER=https://flow.example.com/idp/realms/flow" in config


def test_secrets_are_files_of_the_owner_only_and_never_printed(delivery: Delivery) -> None:
    done = delivery.run("install", "--host", "flow.example.com", "--port", str(_free_port()))
    assert done.code == OK, done.err
    directory = delivery.home / "secrets"
    assert stat.S_IMODE(directory.stat().st_mode) == 0o700
    assert stat.S_IMODE((directory / "secrets.env").stat().st_mode) == 0o600
    secrets = _secrets(delivery)
    assert len(secrets) >= 5
    assert len(set(secrets.values())) == len(secrets)
    logs = "".join(p.read_text() for p in (delivery.home / "logs").iterdir())
    for name, value in secrets.items():
        assert re.fullmatch(r"[0-9a-f]{64}", value), name
        assert value not in done.out + done.err, name
        assert value not in logs, name
    # No secret reaches the command line of the runtime either.
    for call in delivery.calls():
        assert not any(value in word for word in call for value in secrets.values())


def test_a_secret_in_the_output_of_the_runtime_is_not_written_to_the_log(
    delivery: Delivery,
) -> None:
    port = str(_free_port())
    assert delivery.run("install", "--host", "flow.example.com", "--port", port).code == OK
    leaked = next(iter(_secrets(delivery).values()))
    delivery.scenario(up_output=f"error near password {leaked}\n")
    assert delivery.run("install").code == OK
    logs = "".join(p.read_text() for p in (delivery.home / "logs").iterdir())
    assert "error near password" in logs
    assert leaked not in logs


def test_install_again_changes_no_secret_and_no_setting(delivery: Delivery) -> None:
    port = str(_free_port())
    assert delivery.run("install", "--host", "flow.example.com", "--port", port).code == OK
    files = [delivery.home / "secrets" / "secrets.env", delivery.home / "config" / "install.env"]
    before = [hashlib.sha256(f.read_bytes()).hexdigest() for f in files]
    again = delivery.run("install")
    assert again.code == OK, again.err
    assert [hashlib.sha256(f.read_bytes()).hexdigest() for f in files] == before
    assert delivery.verbs().count("up") == 4


def test_install_again_with_another_host_is_refused(delivery: Delivery) -> None:
    port = str(_free_port())
    assert delivery.run("install", "--host", "flow.example.com", "--port", port).code == OK
    other = delivery.run("install", "--host", "other.example.com")
    assert other.code == USAGE
    assert "flow.example.com" in other.err


def test_without_compose_v2_nothing_is_changed(delivery: Delivery) -> None:
    for version in ("", "1.29.2"):
        delivery.scenario(compose_version=version)
        done = delivery.run("install", "--host", "flow.example.com", "--port", str(_free_port()))
        assert done.code == REFUSED
        assert "Docker Compose v2" in done.err
        assert _state(delivery) == set()
        assert delivery.verbs() == []


def test_without_a_runtime_nothing_is_changed(delivery: Delivery) -> None:
    delivery.scenario(daemon=False)
    done = delivery.run("install", "--host", "flow.example.com", "--port", str(_free_port()))
    assert done.code == REFUSED
    assert _state(delivery) == set()


def test_a_taken_port_stops_the_install_before_any_change(delivery: Delivery) -> None:
    with socket.socket() as taken:
        taken.bind(("127.0.0.1", 0))
        taken.listen(1)
        port = taken.getsockname()[1]
        done = delivery.run("install", "--host", "flow.example.com", "--port", str(port))
    assert done.code == REFUSED
    assert f"Port {port}" in done.err
    assert _state(delivery) == set()
    assert delivery.verbs() == []


def test_remains_of_an_earlier_installation_are_listed(delivery: Delivery) -> None:
    delivery.scenario(volumes=["papaia-flow_flow-pgdata"], networks=["papaia-flow_flow-data"])
    done = delivery.run("install", "--host", "flow.example.com", "--port", str(_free_port()))
    assert done.code == REFUSED
    assert "papaia-flow_flow-pgdata" in done.err
    assert "papaia-flow_flow-data" in done.err
    assert _state(delivery) == set()
    assert delivery.verbs() == []


def test_inputs_are_checked_at_the_boundary(delivery: Delivery) -> None:
    bad: tuple[list[str], ...] = (
        ["install"],  # no host on the first run
        ["install", "--host", "flow example"],
        ["install", "--host", "flow.example.com;id"],
        ["install", "--host", "-flow.example.com"],
        ["install", "--host", "a" * 254],
        ["install", "--host", "flow.example.com", "--port", "0"],
        ["install", "--host", "flow.example.com", "--port", "65536"],
        ["install", "--host", "flow.example.com", "--port", "44a"],
        ["install", "--host", "flow.example.com", "--idp=other"],
        ["install", "--host", "flow.example.com", "--project", "Flow!"],
        ["install", "--host", "flow.example.com", "--unknown"],
        ["install", "--host"],
        ["frobnicate"],
        [],
    )
    for args in bad:
        done = delivery.run(*args)
        assert done.code == USAGE, args
        assert _state(delivery) == set(), args
    assert delivery.verbs() == []


def test_a_failed_start_is_named_with_the_log(delivery: Delivery) -> None:
    delivery.scenario(up=1)
    done = delivery.run("install", "--host", "flow.example.com", "--port", str(_free_port()))
    assert done.code == FAILED
    assert "logs/install-" in done.err
    assert "state=installing" in (delivery.home / "config" / "installed").read_text()


def test_the_runtime_sees_no_setting_of_the_calling_shell(delivery: Delivery) -> None:
    """A variable of the shell would win over the files of the installation."""
    probe = delivery.bin / "docker"
    text = probe.read_text().replace(
        "args = sys.argv[1:]",
        "args = sys.argv[1:]\nimport os\n"
        "(here / 'env.log').write_text(' '.join(sorted(os.environ)))",
    )
    probe.write_text(text)
    done = delivery.run(
        "install",
        "--host",
        "flow.example.com",
        "--port",
        str(_free_port()),
        env={"PAPAIA_FLOW_IMAGE": "example.org/other:1", "FLOW_DB_PASSWORD": "x"},
    )
    assert done.code == OK, done.err
    seen = (delivery.bin / "env.log").read_text().split()
    assert "PAPAIA_FLOW_IMAGE" not in seen
    assert "FLOW_DB_PASSWORD" not in seen


def test_uninstall_keeps_the_data_unless_purged(delivery: Delivery) -> None:
    assert (
        delivery.run("install", "--host", "flow.example.com", "--port", str(_free_port())).code
        == OK
    )
    done = delivery.run("uninstall")
    assert done.code == OK, done.err
    state = delivery.scenario()
    assert state["containers"] == [] and state["networks"] == []
    assert state["volumes"] == ["papaia-flow_flow-pgdata"]
    assert (delivery.home / "secrets" / "secrets.env").is_file()
    assert not (delivery.home / "config" / "installed").exists()
    # The data and its secrets are still there: installing again is no leftover.
    assert delivery.run("install").code == OK


def test_uninstall_purge_leaves_no_container_network_volume_or_secret(
    delivery: Delivery,
) -> None:
    assert (
        delivery.run("install", "--host", "flow.example.com", "--port", str(_free_port())).code
        == OK
    )
    done = delivery.run("uninstall", "--purge")
    assert done.code == OK, done.err
    state = delivery.scenario()
    assert (state["containers"], state["networks"], state["volumes"]) == ([], [], [])
    assert not (delivery.home / "secrets").exists()
    assert not (delivery.home / "config" / "install.env").exists()


def test_uninstall_purge_removes_remains_without_a_configuration(delivery: Delivery) -> None:
    delivery.scenario(
        containers=["papaia-flow-flow-db-1"],
        networks=["papaia-flow_flow-data"],
        volumes=["papaia-flow_flow-pgdata"],
    )
    done = delivery.run("uninstall", "--purge")
    assert done.code == OK, done.err
    state = delivery.scenario()
    assert (state["containers"], state["networks"], state["volumes"]) == ([], [], [])


def test_uninstall_reports_what_could_not_be_removed(delivery: Delivery) -> None:
    delivery.scenario(volumes=["papaia-flow_flow-pgdata"])
    program = delivery.bin / "docker"
    program.write_text(program.read_text().replace('["volume", "rm"]', '["volume", "rm-off"]'))
    done = delivery.run("uninstall", "--purge")
    assert done.code == FAILED
    assert "papaia-flow_flow-pgdata" in done.err


def test_messages_come_in_english_on_request(delivery: Delivery) -> None:
    delivery.scenario(compose_version="")
    done = delivery.run(
        "install", "--host", "flow.example.com", "--port", "8443", env={"FLOWCTL_LANG": "en"}
    )
    assert done.code == REFUSED
    assert "is missing" in done.err


def test_the_delivery_names_its_version(delivery: Delivery) -> None:
    done = delivery.run("version")
    assert done.code == OK
    assert done.out.strip() == Path(delivery.home / "VERSION").read_text().strip()
