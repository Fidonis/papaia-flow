"""flow-egress and flow-doctor (OP-86, SE-33, T-68, B-15).

The proxy runs in-process on loopback; loopback is then removed from the
blocked ranges for the allowed paths only.
"""

from __future__ import annotations

import asyncio
import ipaddress
import json
import socket
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import pytest

from papaia_flow_services import doctor
from papaia_flow_services.egress import ALWAYS_BLOCKED, Egress, channel_targets


def run(coro: Any) -> Any:
    return asyncio.run(coro)


@asynccontextmanager
async def echo() -> AsyncIterator[int]:
    async def handle(r: asyncio.StreamReader, w: asyncio.StreamWriter) -> None:
        w.write(await r.read(100))
        await w.drain()
        w.close()

    server = await asyncio.start_server(handle, "127.0.0.1", 0)
    try:
        yield server.sockets[0].getsockname()[1]
    finally:
        server.close()
        await server.wait_closed()


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


@asynccontextmanager
async def proxy(
    config: dict[str, Any], *, block_loopback: bool, targets: Path | None = None
) -> AsyncIterator[Egress]:
    blocked = (
        ALWAYS_BLOCKED
        if block_loopback
        else [n for n in ALWAYS_BLOCKED if n != ipaddress.ip_network("127.0.0.0/8")]
    )
    egress = Egress(config, blocked, targets=targets, targets_check_s=0)
    await egress.start()
    try:
        yield egress
    finally:
        await egress.close()


async def _connect(port: int, line: bytes) -> bytes:
    r, w = await asyncio.open_connection("127.0.0.1", port)
    w.write(line)
    await w.drain()
    data = b""
    try:
        while chunk := await asyncio.wait_for(r.read(200), 5):
            data += chunk
    except ConnectionResetError:
        pass  # the proxy closed a refused connection
    w.close()
    return data


def _config(target_port: int, connect_port: int, fwd_port: int) -> dict[str, Any]:
    return {
        "providers": {
            "erp": {
                "listen": "127.0.0.1",
                "connect_port": connect_port,
                "connect": [{"host": "127.0.0.1", "port": target_port}],
                "forwards": [
                    {
                        "connection": "db",
                        "host": "127.0.0.1",
                        "port": target_port,
                        "listen_port": fwd_port,
                    }
                ],
            }
        }
    }


def test_connect_and_forward_reach_only_listed_targets(capsys: pytest.CaptureFixture[str]) -> None:
    counted: list[str] = []

    async def body() -> None:
        async with echo() as target:
            cport, fport = _free_port(), _free_port()
            async with proxy(_config(target, cport, fport), block_loopback=False) as egress:
                ok = await _connect(
                    cport, f"CONNECT 127.0.0.1:{target} HTTP/1.1\r\n\r\nping".encode()
                )
                assert ok.startswith(b"HTTP/1.1 200")
                assert ok.endswith(b"ping")
                other = await _connect(cport, b"CONNECT example.org:443 HTTP/1.1\r\n\r\n")
                assert other.startswith(b"HTTP/1.1 403")
                method = await _connect(cport, b"GET http://x/ HTTP/1.1\r\n\r\n")
                assert method.startswith(b"HTTP/1.1 405")
                assert await _connect(fport, b"raw") == b"raw"
                await asyncio.sleep(0.1)
                counted.extend(egress.verdicts.lines())

    run(body())
    # OP-27: verdicts per provider, never the target.
    assert 'flow_egress_connections_total{outcome="allowed",provider="erp"} 2' in counted
    assert 'flow_egress_connections_total{outcome="denied",provider="erp"} 2' in counted
    assert all("example.org" not in line for line in counted)
    lines = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    verdicts = [(e.get("mode"), e.get("verdict")) for e in lines if "verdict" in e]
    assert ("connect", "allowed") in verdicts
    assert ("forward", "allowed") in verdicts
    assert all("ping" not in json.dumps(e) for e in lines)  # never contents


def test_connection_hosts_open_and_close_the_way_out(tmp_path: Path) -> None:
    """T-06, SE-23, SE-33: besides its static list a provider reaches only the
    hosts of approved connections bound to it; flow-control publishes them,
    a withdrawn or foreign connection closes the way, a broken file opens
    nothing (fail closed)."""

    async def body() -> None:
        async with echo() as target:
            cport, fport = _free_port(), _free_port()
            config = _config(target, cport, fport)
            config["providers"]["erp"]["connect"] = []
            targets = tmp_path / "egress-targets.json"
            line = f"CONNECT 127.0.0.1:{target} HTTP/1.1\r\n\r\nping".encode()
            async with proxy(config, block_loopback=False, targets=targets):
                assert (await _connect(cport, line)).startswith(b"HTTP/1.1 403")  # no file
                targets.write_text(json.dumps({"erp": [f"127.0.0.1:{target}"]}))
                assert (await _connect(cport, line)).startswith(b"HTTP/1.1 200")
                targets.write_text(json.dumps({"other": [f"127.0.0.1:{target}"]}))
                assert (await _connect(cport, line)).startswith(b"HTTP/1.1 403")
                targets.write_text("{broken")
                assert (await _connect(cport, line)).startswith(b"HTTP/1.1 403")

    run(body())


def test_blocked_addresses_are_refused_even_when_listed() -> None:
    async def body() -> None:
        async with echo() as target:
            cport, fport = _free_port(), _free_port()
            async with proxy(_config(target, cport, fport), block_loopback=True):
                refused = await _connect(
                    cport, f"CONNECT 127.0.0.1:{target} HTTP/1.1\r\n\r\n".encode()
                )
                assert refused.startswith(b"HTTP/1.1 403")
                assert await _connect(fport, b"raw") == b""

    run(body())


def test_provider_subnets_are_blocked() -> None:
    egress = Egress({"providers": {}, "provider_subnets": ["10.0.0.0/8"]})

    async def body() -> None:
        with pytest.raises(PermissionError):
            await egress.resolve_checked("10.1.2.3", 80)

    run(body())


def test_a_host_with_both_kinds_of_address_is_pinned_to_ipv4(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    egress = Egress({"providers": {}})

    async def answers(host: str, port: int, **_: Any) -> list[Any]:
        six = (socket.AF_INET6, socket.SOCK_STREAM, 6, "", ("2001:db8::5", port, 0, 0))
        four = (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("192.0.2.5", port))
        return [six, four]

    async def body() -> None:
        monkeypatch.setattr(asyncio.get_running_loop(), "getaddrinfo", answers)
        assert await egress.resolve_checked("api.example.org", 443) == "192.0.2.5"

    run(body())


def test_every_address_of_a_host_is_checked_not_only_the_pinned_one(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    egress = Egress({"providers": {}, "provider_subnets": ["2001:db8::/32"]})

    async def answers(host: str, port: int, **_: Any) -> list[Any]:
        six = (socket.AF_INET6, socket.SOCK_STREAM, 6, "", ("2001:db8::5", port, 0, 0))
        four = (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("192.0.2.5", port))
        return [six, four]

    async def body() -> None:
        monkeypatch.setattr(asyncio.get_running_loop(), "getaddrinfo", answers)
        with pytest.raises(PermissionError):
            await egress.resolve_checked("api.example.org", 443)

    run(body())


def test_unreachable_upstream_answers_502() -> None:
    async def body() -> None:
        dead, cport, fport = _free_port(), _free_port(), _free_port()
        async with proxy(_config(dead, cport, fport), block_loopback=False):
            reply = await _connect(cport, f"CONNECT 127.0.0.1:{dead} HTTP/1.1\r\n\r\n".encode())
            assert reply.startswith(b"HTTP/1.1 502")

    run(body())


def _channel(connect_port: int) -> dict[str, Any]:
    return {
        "providers": {},
        "channels": {
            "siem": {
                "listen": "127.0.0.1",
                "subnet": "10.231.50.0/24",
                "connect_port": connect_port,
                "targets_env": "FLOW_EGRESS_SIEM_TARGET",
            }
        },
    }


def test_a_channel_takes_its_targets_from_the_environment_only() -> None:
    """ADR 0098: the SIEM channel of flow-control lists the targets of
    FLOW_SIEM_TARGET, given to flow-egress by the operator; plain targets
    are refused and an empty setting opens nothing."""
    config = _channel(3128)
    env = {"FLOW_EGRESS_SIEM_TARGET": "tcp+tls://SIEM.example:6514, https://siem.example/in"}
    assert channel_targets(config, env) == {
        "siem": frozenset({"siem.example:6514", "siem.example:443"})
    }
    assert channel_targets(config, {}) == {"siem": frozenset()}
    with pytest.raises(ValueError, match="tcp\\+tls"):
        channel_targets(config, {"FLOW_EGRESS_SIEM_TARGET": "udp://siem:514"})


def test_a_channel_reaches_its_targets_and_nothing_flow_control_publishes(
    tmp_path: Path,
) -> None:
    targets = tmp_path / "targets.json"

    async def body() -> None:
        async with echo() as target, echo() as other:
            cport = _free_port()
            # flow-control writes the file of approved connections; for a
            # channel it widens nothing, also under the channel's own name.
            targets.write_text(json.dumps({"siem": [f"127.0.0.1:{other}"]}))
            blocked = [n for n in ALWAYS_BLOCKED if n != ipaddress.ip_network("127.0.0.0/8")]
            egress = Egress(
                _channel(cport),
                blocked,
                targets=targets,
                targets_check_s=0,
                channels={"siem": frozenset({f"127.0.0.1:{target}"})},
            )
            await egress.start()
            try:
                ok = await _connect(
                    cport, f"CONNECT 127.0.0.1:{target} HTTP/1.1\r\n\r\nping".encode()
                )
                assert ok.startswith(b"HTTP/1.1 200")
                assert ok.endswith(b"ping")
                widened = await _connect(
                    cport, f"CONNECT 127.0.0.1:{other} HTTP/1.1\r\n\r\n".encode()
                )
                assert widened.startswith(b"HTTP/1.1 403")
            finally:
                await egress.close()

    run(body())


def test_a_channel_without_targets_has_no_listener_and_its_subnet_is_blocked() -> None:
    async def body() -> None:
        cport = _free_port()
        egress = Egress(_channel(cport), channels={"siem": frozenset()})
        await egress.start()
        try:
            assert egress.servers == []
            with pytest.raises(OSError):
                await asyncio.open_connection("127.0.0.1", cport)
            # No provider can tunnel into the network of flow-control.
            with pytest.raises(PermissionError):
                await egress.resolve_checked("10.231.50.5", 8445)
        finally:
            await egress.close()

    run(body())


# --- flow-doctor ---------------------------------------------------------------------------


def _fake(
    networks: dict[str, dict[str, Any]], containers: list[dict[str, Any]], routes: str
) -> doctor.Docker:
    def run_docker(*args: str) -> str:
        if args[0] == "ps":
            return "\n".join(c["Id"] for c in containers)
        if args[:2] == ("container", "inspect"):
            return json.dumps(containers)
        if args[:2] == ("network", "inspect"):
            return json.dumps([networks[n] for n in args[2:]])
        if args[0] == "exec" and args[-1] == "/proc/net/route":
            return "Iface Destination Gateway\n" + routes
        return ""

    return run_docker


def _container(name: str, nets: list[str], labels: dict[str, str]) -> dict[str, Any]:
    return {
        "Id": name,
        "Name": f"/{name}",
        "Config": {"Labels": labels},
        "State": {"Running": True},
        "NetworkSettings": {"Networks": dict.fromkeys(nets, {})},
    }


EGRESS = _container("egress", ["p-erp"], {"com.docker.compose.service": "flow-egress"})


def _net(
    internal: bool = True,
    mode: str | None = "isolated",
    members: tuple[str, ...] = ("erp", "egress"),
) -> dict[str, Any]:
    opts = {"com.docker.network.bridge.gateway_mode_ipv4": mode} if mode else {}
    return {
        "Name": "p-erp",
        "Internal": internal,
        "Options": opts,
        "Containers": {m: {"Name": m} for m in members},
    }


def _erp(trust: str = "external", nets: tuple[str, ...] = ("p-erp",)) -> dict[str, Any]:
    labels = {"de.fidonis.flow.provider": "erp", "de.fidonis.flow.trust": trust}
    return _container("erp", list(nets), labels)


def test_doctor_accepts_an_isolated_provider(capsys: pytest.CaptureFixture[str]) -> None:
    run_docker = _fake({"p-erp": _net()}, [EGRESS, _erp()], "")
    assert doctor.main(["--activate", "erp"], run_docker) == 0
    assert "ACTIVATED: provider erp (external)" in capsys.readouterr().out


@pytest.mark.parametrize(
    ("networks", "containers", "routes", "expected"),
    [
        ({"p-erp": _net(internal=False)}, [EGRESS, _erp()], "", "is not internal"),
        ({"p-erp": _net(mode=None)}, [EGRESS, _erp()], "", "gateway_mode_ipv4=nat"),
        ({"p-erp": _net(members=("erp", "egress", "db"))}, [EGRESS, _erp()], "", "other members"),
        ({"p-erp": _net()}, [EGRESS, _erp()], "eth0 00000000 0100A8C0\n", "IPv4 default route"),
        (
            {"p-erp": _net(), "x": {**_net(), "Name": "x"}},
            [EGRESS, _erp(nets=("p-erp", "x"))],
            "",
            "exactly one",
        ),
        ({"p-erp": _net()}, [_erp()], "", "flow-egress is not running"),
    ],
)
def test_doctor_refuses_external_provider_on_any_error(
    networks: dict[str, Any],
    containers: list[dict[str, Any]],
    routes: str,
    expected: str,
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert doctor.main(["--activate", "erp"], _fake(networks, containers, routes)) == 2
    out = capsys.readouterr().out
    assert expected in out
    assert "REFUSED" in out


def _http(nets: tuple[str, ...] = ("p-http", "notice")) -> dict[str, Any]:
    labels = {"de.fidonis.flow.provider": "http", "de.fidonis.flow.trust": "platform"}
    return _container("http", list(nets), labels)


def _notice(members: tuple[str, ...] = ("http", "relay"), **kw: Any) -> dict[str, Any]:
    net = {**_net(members=members, **kw), "Name": "notice"}
    return {**net, "Labels": {"de.fidonis.flow.network": "notice"}}


RELAY = _container("relay", ["notice"], {"de.fidonis.flow.role": "notice-relay"})
P_HTTP = {**_net(members=("http", "egress")), "Name": "p-http"}


def _http_report(networks: dict[str, Any], containers: list[dict[str, Any]]) -> list[str]:
    return doctor.check("p", _fake(networks, containers, "")).providers["http"]


def test_doctor_accepts_the_notice_network_of_the_http_provider() -> None:
    """ADR 0199: the one exception, the relay network of ADR 0120."""
    report = _http_report({"p-http": P_HTTP, "notice": _notice()}, [EGRESS, _http(), RELAY])
    assert report == []
    # The profile off: the network holds the provider alone.
    empty = _notice(members=("http",))
    assert _http_report({"p-http": P_HTTP, "notice": empty}, [EGRESS, _http()]) == []


@pytest.mark.parametrize(
    ("notice", "containers", "expected"),
    [
        (_notice(members=("http", "relay", "egress")), [EGRESS, RELAY], "other members"),
        (_notice(mode=None), [EGRESS, RELAY], "gateway_mode_ipv4=nat"),
        (_notice(internal=False), [EGRESS, RELAY], "is not internal"),
        ({**_notice(), "Labels": {}}, [EGRESS, RELAY], "exactly one"),
    ],
)
def test_doctor_holds_the_notice_network_to_the_rules(
    notice: dict[str, Any], containers: list[dict[str, Any]], expected: str
) -> None:
    report = _http_report({"p-http": P_HTTP, "notice": notice}, [*containers, _http()])
    assert any(expected in e for e in report), report


def test_doctor_accepts_the_edge_on_the_second_network_of_the_receiver() -> None:
    """ADR 0200: the edge forwards webhooks; no other member, no other provider."""
    labels = {"de.fidonis.flow.provider": "webhook", "de.fidonis.flow.trust": "platform"}
    receiver = _container("hook", ["p-hook", "hooks"], labels)
    edge = _container("edge", ["hooks"], {"de.fidonis.flow.role": "hook-edge"})
    p_hook = {**_net(members=("hook", "egress")), "Name": "p-hook"}
    hooks = {
        **_net(members=("hook", "edge")),
        "Name": "hooks",
        "Labels": {"de.fidonis.flow.network": "hooks"},
    }
    networks = {"p-hook": p_hook, "hooks": hooks}
    report = doctor.check("p", _fake(networks, [EGRESS, receiver, edge], "")).providers
    assert report["webhook"] == []
    # The relay of notifications is no member of the receiver's network.
    crowded = {**hooks, "Containers": {m: {"Name": m} for m in ("hook", "edge", "relay")}}
    networks["hooks"] = crowded
    report = doctor.check("p", _fake(networks, [EGRESS, receiver, edge, RELAY], "")).providers
    assert any("other members" in e for e in report["webhook"])
    # The http provider gets no second network labelled for the receiver.
    networks = {"p-http": P_HTTP, "hooks": {**hooks, "Containers": {"http": {"Name": "http"}}}}
    report_http = _http_report(networks, [EGRESS, _http(("p-http", "hooks"))])
    assert any("exactly one" in e for e in report_http)


def test_doctor_allows_the_notice_network_to_no_other_provider() -> None:
    erp = _erp(trust="platform", nets=("p-erp", "notice"))
    networks = {"p-erp": _net(), "notice": _notice(members=("erp", "relay"))}
    report = doctor.check("p", _fake(networks, [EGRESS, erp, RELAY], "")).providers["erp"]
    assert any("exactly one" in e for e in report), report


def test_doctor_accepts_workers_and_ingress_as_peers() -> None:
    worker = _container("w1", ["p-erp"], {"de.fidonis.flow.role": "worker"})
    net = _net(members=("erp", "egress", "w1"))
    assert (
        doctor.main(["--activate", "erp"], _fake({"p-erp": net}, [EGRESS, _erp(), worker], "")) == 0
    )


def test_doctor_accepts_the_poller_as_peer() -> None:
    poller = _container("p1", ["p-erp"], {"de.fidonis.flow.role": "poller"})
    net = _net(members=("erp", "egress", "p1"))
    assert (
        doctor.main(["--activate", "erp"], _fake({"p-erp": net}, [EGRESS, _erp(), poller], "")) == 0
    )


def test_doctor_accepts_flow_prometheus_as_peer() -> None:
    # ADR 0098: flow-prometheus scrapes the provider on its one network.
    prom = _container("prom", ["p-erp"], {"de.fidonis.flow.role": "metrics"})
    net = _net(members=("erp", "egress", "prom"))
    assert (
        doctor.main(["--activate", "erp"], _fake({"p-erp": net}, [EGRESS, _erp(), prom], "")) == 0
    )


def test_doctor_refuses_flow_control_in_a_provider_network(
    capsys: pytest.CaptureFixture[str],
) -> None:
    # flow-control holds the database connection (ADR 0038).
    control = _container("ctl", ["p-erp"], {"de.fidonis.flow.role": "control"})
    net = _net(members=("erp", "egress", "ctl"))
    run_docker = _fake({"p-erp": net}, [EGRESS, _erp(), control], "")
    assert doctor.main(["--activate", "erp"], run_docker) == 2
    assert "other members ['ctl']" in capsys.readouterr().out


def test_doctor_lets_internal_provider_through_but_reports(
    capsys: pytest.CaptureFixture[str],
) -> None:
    run_docker = _fake({"p-erp": _net(internal=False)}, [EGRESS, _erp(trust="internal")], "")
    assert doctor.main(["--activate", "erp"], run_docker) == 1
    assert doctor.main(["--activate", "missing"], run_docker) == 2
    assert "ERROR provider erp" in capsys.readouterr().out


@pytest.mark.parametrize("mode", ["log", "off"])
def test_doctor_warns_when_a_provider_does_not_enforce_the_context(
    capsys: pytest.CaptureFixture[str], mode: str
) -> None:
    erp = _erp()
    erp["Config"]["Env"] = [f"FLOW_CONTEXT_MODE={mode}"]
    assert doctor.main([], _fake({"p-erp": _net()}, [EGRESS, erp], "")) == 0
    out = capsys.readouterr().out
    assert f"WARN  provider erp (external): FLOW_CONTEXT_MODE={mode}" in out


def test_doctor_is_silent_on_the_default_context_mode(capsys: pytest.CaptureFixture[str]) -> None:
    assert doctor.main([], _fake({"p-erp": _net()}, [EGRESS, _erp()], "")) == 0
    assert "WARN" not in capsys.readouterr().out
