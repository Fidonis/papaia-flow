"""Protected hosts and the chain to the platform exit (FLO-56-A2, OPS-23-A4; ADR 0131).

The list of protected source systems wins over every list of Flow: when a
connection is saved, when the targets for flow-egress are published and
before every connection flow-egress opens. With an upstream exit flow-egress
opens nothing itself and asks that exit for every tunnel.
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

from papaia_flow_services import connections, protected_hosts
from papaia_flow_services.connections import ConnectionChangeError, ConnectionSpec, ConnectionStore
from papaia_flow_services.egress import ALWAYS_BLOCKED, Egress, upstream_of
from papaia_flow_services.protected_hosts import ProtectedHostsError, ProtectedHostsFile, parse

ERP = """\
# maintained by the operator
- name: erp
  hosts: [erp-sql.example.local, 10.20.0.15/32, "2001:db8:1::/48"]
  ports: [1433]
  catalog_entry: mssql.erp
"""


def run(coro: Any) -> Any:
    return asyncio.run(coro)


# -- the list ------------------------------------------------------------------------


def test_a_host_is_protected_by_name_address_and_range() -> None:
    listed = parse(ERP)
    assert listed.match("erp-sql.example.local") == "erp"
    assert listed.match("ERP-SQL.example.local.") == "erp"
    assert listed.match("10.20.0.15") == "erp"
    assert listed.match("2001:db8:1::7") == "erp"
    # A name that is not listed is protected through the address it resolves to.
    assert listed.match("alias.example.org", ["192.0.2.1", "10.20.0.15"]) == "erp"
    assert listed.match("alias.example.org", ["192.0.2.1"]) is None
    assert listed.match("10.20.0.16") is None


def test_an_address_embedded_in_ipv6_is_judged_like_the_ipv4_address() -> None:
    listed = parse(ERP)
    assert listed.match("::ffff:10.20.0.15") == "erp"  # IPv4-mapped
    assert listed.match("64:ff9b::a14:f") == "erp"  # NAT64 of 10.20.0.15
    assert listed.match("2002:a14:f::1") == "erp"  # 6to4 of 10.20.0.15
    assert listed.match("example.org", ["::ffff:10.20.0.15"]) == "erp"


def test_an_empty_list_protects_nothing() -> None:
    assert parse("").entries == ()
    assert parse("# nothing yet\n[]\n").match("erp-sql.example.local") is None


@pytest.mark.parametrize(
    "text",
    [
        "name: erp",  # not a list
        "- erp",  # not a mapping
        "- {name: erp}",  # no hosts
        "- {name: erp, hosts: []}",
        "- {name: ERP, hosts: [a.example.org]}",
        "- {name: erp, hosts: ['*.example.org']}",
        "- {name: erp, hosts: [a.example.org], port: [1433]}",  # unknown field
        "- {name: erp, hosts: [a.example.org], ports: [0]}",
        "- {name: erp, hosts: [a.example.org], ports: [true]}",
        "- {name: erp, hosts: [10.0.0.0/33]}",
        "- {name: erp, hosts: [a.example.org], catalog_entry: 7}",
        "- {name: erp, hosts: [a.example.org]}\n- {name: erp, hosts: [b.example.org]}",
        "- {name: erp, hosts: [a b]}",
        "{broken",
    ],
)
def test_a_malformed_list_is_refused_as_a_whole(text: str) -> None:
    with pytest.raises(ProtectedHostsError):
        parse(text)


def test_the_file_is_read_again_when_it_changes(tmp_path: Path) -> None:
    path = tmp_path / "protected-hosts.yaml"
    path.write_text("[]\n")
    source = ProtectedHostsFile(path, check_s=5.0)
    assert source.current(now=0.0).match("10.20.0.15") is None
    path.write_text(ERP)
    assert source.current(now=4.9).match("10.20.0.15") is None  # not looked at yet
    assert source.current(now=5.0).match("10.20.0.15") == "erp"  # within 5 s


def test_an_unreadable_list_protects_everything(tmp_path: Path) -> None:
    path = tmp_path / "protected-hosts.yaml"
    source = ProtectedHostsFile(path, check_s=0)
    assert source.current().match("api.example.org") == protected_hosts.UNREADABLE  # missing
    path.write_text("- {name: erp, hosts: [a.example.org], surprise: 1}")
    assert source.current().match("api.example.org") == protected_hosts.UNREADABLE
    path.write_text(ERP)
    assert source.current().match("api.example.org") is None
    # Without a configured file (an installation outside the platform) nothing is listed.
    assert ProtectedHostsFile(None).current().match("erp-sql.example.local") is None


def test_the_file_comes_from_the_environment(tmp_path: Path) -> None:
    assert protected_hosts.from_env({}).path is None
    assert protected_hosts.from_env({"FLOW_PROTECTED_HOSTS": ""}).path is None
    path = tmp_path / "protected-hosts.yaml"
    assert protected_hosts.from_env({"FLOW_PROTECTED_HOSTS": str(path)}).path == path


# -- saving a connection -------------------------------------------------------------

CRM = {
    "name": "crm",
    "contract": "sql@1",
    "provider": "sql",
    "effect": "read",
    "hosts": ["erp-sql.example.local:1433"],
    "data_class": "internal",
}


class FakePool:
    """Records the governance rows; a connection row would need a database."""

    def __init__(self) -> None:
        self.rows: list[tuple[Any, ...]] = []

    async def fetchval(self, _sql: str, *args: Any) -> int:
        self.rows.append(args)
        return len(self.rows)

    def acquire(self) -> Any:
        raise AssertionError("a refused connection never reaches the tables")


async def _no_lookup(_host: str) -> list[str]:
    return []


def _store(pool: FakePool, text: str = ERP, lookup: Any = _no_lookup) -> ConnectionStore:
    return ConnectionStore(pool, protected=lambda: parse(text), lookup=lookup)


@pytest.mark.parametrize(
    "host",
    ["erp-sql.example.local:1433", "erp-sql.example.local", "10.20.0.15:1433", "10.20.0.15"],
)
def test_a_connection_to_a_protected_host_is_refused_when_saved(host: str) -> None:
    pool = FakePool()
    spec = ConnectionSpec.parse({**CRM, "hosts": [host, "api.example.org"]})
    with pytest.raises(ConnectionChangeError) as refused:
        run(_store(pool).create(spec, actor="adm1"))
    assert refused.value.code == "FLOW-PROTECTED-HOST"
    assert "erp" in refused.value.detail
    # OPS-23-A4: the refusal is in the audit, with target and person, without content.
    ((action, kind, object_id, actor, detail),) = pool.rows
    assert (action, kind, object_id, actor) == (
        "connection.protected_host_denied",
        "connection",
        "crm",
        "adm1",
    )
    assert detail == {
        "host": host.partition(":")[0],
        "entry": "erp",
        "error_class": "protected_host",
    }


def test_a_name_that_resolves_to_a_protected_address_is_refused_when_saved() -> None:
    async def lookup(host: str) -> list[str]:
        return {"alias.example.org": ["10.20.0.15"]}.get(host, [])

    pool = FakePool()
    spec = ConnectionSpec.parse({**CRM, "hosts": ["alias.example.org:1433"]})
    with pytest.raises(ConnectionChangeError) as refused:
        run(_store(pool, lookup=lookup).create(spec, actor="adm1"))
    assert refused.value.code == "FLOW-PROTECTED-HOST"
    assert pool.rows[0][4]["host"] == "alias.example.org"


def test_an_unreadable_list_refuses_every_save() -> None:
    pool = FakePool()
    store = ConnectionStore(
        pool,
        protected=lambda: protected_hosts.ProtectedHosts(closed=True),
        lookup=_no_lookup,
    )
    spec = ConnectionSpec.parse({**CRM, "hosts": ["api.example.org"]})
    with pytest.raises(ConnectionChangeError) as refused:
        run(store.create(spec, actor="adm1"))
    assert refused.value.code == "FLOW-PROTECTED-HOST"


def test_the_refusal_has_its_status_and_its_texts() -> None:
    from papaia_flow_services import problems  # noqa: PLC0415 - only this test reads it

    assert problems.STATUS["FLOW-PROTECTED-HOST"] == 403  # noqa: PLR2004
    for lang in ("de", "en"):
        entry = problems.catalogue(lang)["FLOW-PROTECTED-HOST"]
        assert entry["text"] and entry["cause"] and entry["next"]


def test_published_targets_leave_protected_hosts_out(tmp_path: Path) -> None:
    class Approved:
        protected = staticmethod(lambda: parse(ERP))

        async def egress_targets(self) -> dict[str, list[str]]:
            return {
                "sql": ["10.20.0.15:1433", "erp-sql.example.local:1433"],
                "http": ["api.example.org:443", "erp-sql.example.local:443"],
            }

    path = tmp_path / "targets.json"
    assert run(connections.publish_egress_targets(Approved(), path))  # type: ignore[arg-type]
    assert json.loads(path.read_text()) == {"http": ["api.example.org:443"], "sql": []}


# -- before every call: flow-egress --------------------------------------------------


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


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


_LOOPBACK = {ipaddress.ip_network("127.0.0.0/8"), ipaddress.ip_network("::1/128")}
LOOPBACK_OPEN = [n for n in ALWAYS_BLOCKED if n not in _LOOPBACK]


def _config(target_port: int, connect_port: int, fwd_port: int, host: str) -> dict[str, Any]:
    return {
        "providers": {
            "erp": {
                "listen": "127.0.0.1",
                "connect_port": connect_port,
                "connect": [{"host": host, "port": target_port}],
                "forwards": [
                    {"connection": "db", "host": host, "port": target_port, "listen_port": fwd_port}
                ],
            }
        }
    }


@asynccontextmanager
async def proxy(config: dict[str, Any], **options: Any) -> AsyncIterator[Egress]:
    egress = Egress(config, LOOPBACK_OPEN, **options)
    await egress.start()
    try:
        yield egress
    finally:
        await egress.close()


async def _send(port: int, data: bytes) -> bytes:
    r, w = await asyncio.open_connection("127.0.0.1", port)
    w.write(data)
    await w.drain()
    out = b""
    try:
        while chunk := await asyncio.wait_for(r.read(400), 5):
            out += chunk
    except ConnectionResetError:
        pass
    w.close()
    return out


@pytest.mark.parametrize(
    ("host", "listed"),
    [
        ("127.0.0.1", "127.0.0.1"),  # the address itself
        ("localhost", "localhost"),  # the name
        ("localhost", "127.0.0.0/8"),  # the address the name resolves to
    ],
)
def test_flow_egress_refuses_a_protected_host_although_it_is_listed(
    host: str, listed: str, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path = tmp_path / "protected-hosts.yaml"
    path.write_text("[]\n")
    counted: list[str] = []

    async def body() -> None:
        async with echo() as target:
            cport, fport = _free_port(), _free_port()
            source = ProtectedHostsFile(path, check_s=0)
            line = f"CONNECT {host}:{target} HTTP/1.1\r\n\r\nping".encode()
            async with proxy(_config(target, cport, fport, host), protected=source) as egress:
                assert (await _send(cport, line)).startswith(b"HTTP/1.1 200")
                assert await _send(fport, b"raw") == b"raw"
                # The operator lists the system: the next call is refused, no restart.
                path.write_text(f"- {{name: erp, hosts: ['{listed}']}}\n")
                refused = await _send(cport, line)
                assert refused.startswith(b"HTTP/1.1 403")
                assert b"x-papaia-error: protected_host\r\n" in refused.lower()
                assert await _send(fport, b"raw") == b""
                await asyncio.sleep(0.1)
                counted.extend(egress.verdicts.lines())

    run(body())
    assert 'flow_egress_connections_total{outcome="denied",provider="erp"} 2' in counted
    lines = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    denied = [e for e in lines if e.get("event") == "protected_host_denied"]
    assert [e["mode"] for e in denied] == ["connect", "forward"]
    for entry in denied:
        assert entry["error_class"] == "protected_host"
        assert entry["entry"] == "erp"
        assert entry["provider"] == "erp"
        assert entry["correlation_id"]


def test_flow_egress_refuses_everything_while_the_list_is_unreadable(tmp_path: Path) -> None:
    async def body() -> None:
        async with echo() as target:
            cport, fport = _free_port(), _free_port()
            source = ProtectedHostsFile(tmp_path / "missing.yaml", check_s=0)
            line = f"CONNECT 127.0.0.1:{target} HTTP/1.1\r\n\r\n".encode()
            async with proxy(_config(target, cport, fport, "127.0.0.1"), protected=source):
                assert (await _send(cport, line)).startswith(b"HTTP/1.1 403")
                assert await _send(fport, b"raw") == b""

    run(body())


# -- the chain to the platform exit --------------------------------------------------


class PlatformExit:
    """Stands for the exit of the platform: CONNECT only, its own allow list."""

    def __init__(self, allowed: dict[str, int], error: str = "not_allowed") -> None:
        self.allowed = allowed  # "host:port" as asked -> local port it leads to
        self.error = error
        self.heads: list[str] = []
        self.port = 0

    async def handle(self, r: asyncio.StreamReader, w: asyncio.StreamWriter) -> None:
        head = (await r.readuntil(b"\r\n\r\n")).decode("latin-1")
        self.heads.append(head)
        method, target, _ = head.split("\r\n", 1)[0].split()
        if method != "CONNECT" or target not in self.allowed:
            w.write(f"HTTP/1.1 403 Forbidden\r\nX-Papaia-Error: {self.error}\r\n\r\n".encode())
            await w.drain()
            w.close()
            return
        up_r, up_w = await asyncio.open_connection("127.0.0.1", self.allowed[target])
        w.write(b"HTTP/1.1 200 Connection established\r\n\r\n")
        await w.drain()
        await asyncio.gather(Egress.pipe(r, up_w, [0]), Egress.pipe(up_r, w, [0]))

    @asynccontextmanager
    async def running(self) -> AsyncIterator[PlatformExit]:
        server = await asyncio.start_server(self.handle, "127.0.0.1", 0)
        self.port = server.sockets[0].getsockname()[1]
        try:
            yield self
        finally:
            server.close()
            await server.wait_closed()


def _never_direct(*_args: Any, **_kwargs: Any) -> Any:
    raise AssertionError("with an upstream exit flow-egress opens no target itself")


def test_with_an_upstream_exit_every_connection_is_a_tunnel_through_it(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """FLO-56-A2: outbound traffic leaves only through the exit of the
    platform. The name is passed on, so that exit compares it with its own
    list, resolves it and pins the address; a name flow-egress cannot resolve
    on its internal network is judged there."""

    async def body() -> None:
        async with echo() as target:
            name = "crm.example.test"  # resolves nowhere: reserved top-level domain
            exit_ = PlatformExit({f"{name}:443": target})
            cport, fport = _free_port(), _free_port()
            config = _config(target, cport, fport, name)
            config["providers"]["erp"]["connect"][0]["port"] = 443
            config["providers"]["erp"]["forwards"][0]["port"] = 443
            async with exit_.running():
                egress_options = {"upstream": ("127.0.0.1", exit_.port), "dial": _never_direct}
                async with proxy(config, **egress_options):
                    head = (
                        f"CONNECT {name}:443 HTTP/1.1\r\n"
                        "X-Papaia-Correlation-Id: 0195f0e2-run-7\r\n\r\nping"
                    ).encode()
                    ok = await _send(cport, head)
                    assert ok.startswith(b"HTTP/1.1 200") and ok.endswith(b"ping")
                    assert await _send(fport, b"raw") == b"raw"
            first, second = exit_.heads
            assert first.startswith(f"CONNECT {name}:443 HTTP/1.1\r\n")
            assert "X-Papaia-Correlation-Id: 0195f0e2-run-7\r\n" in first
            assert second.startswith(f"CONNECT {name}:443 HTTP/1.1\r\n")
            assert "X-Papaia-Correlation-Id: " in second  # a forward gets a new one

    run(body())
    lines = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    allowed = [e for e in lines if e.get("verdict") == "allowed"]
    assert allowed[0]["correlation_id"] == "0195f0e2-run-7"
    assert all(e["via"] == "upstream" for e in allowed)


def test_a_refusal_of_the_upstream_exit_reaches_the_caller_with_its_class(
    capsys: pytest.CaptureFixture[str],
) -> None:
    async def body() -> None:
        async with echo() as target:
            exit_ = PlatformExit({}, error="protected_host")
            cport, fport = _free_port(), _free_port()
            config = _config(target, cport, fport, "crm.example.test")
            async with exit_.running():
                egress_options = {"upstream": ("127.0.0.1", exit_.port), "dial": _never_direct}
                async with proxy(config, **egress_options):
                    refused = await _send(
                        cport, f"CONNECT crm.example.test:{target} HTTP/1.1\r\n\r\n".encode()
                    )
                    assert refused.startswith(b"HTTP/1.1 403")
                    assert b"x-papaia-error: protected_host\r\n" in refused.lower()
                    assert await _send(fport, b"raw") == b""

    run(body())
    lines = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    denied = [e for e in lines if e.get("verdict") == "denied"]
    assert [e["error_class"] for e in denied] == ["protected_host", "protected_host"]
    assert all(e["event"] == "protected_host_denied" for e in denied)


def test_the_local_checks_stay_in_front_of_the_upstream_exit(tmp_path: Path) -> None:
    path = tmp_path / "protected-hosts.yaml"
    path.write_text("- {name: erp, hosts: [crm.example.test]}\n")

    async def body() -> None:
        async with echo() as target:
            exit_ = PlatformExit({f"crm.example.test:{target}": target, "127.0.0.1:1": target})
            cport, fport = _free_port(), _free_port()
            config = _config(target, cport, fport, "crm.example.test")
            config["providers"]["erp"]["connect"].append({"host": "127.0.0.1", "port": 1})
            async with exit_.running():
                egress = Egress(
                    config,
                    ALWAYS_BLOCKED,
                    upstream=("127.0.0.1", exit_.port),
                    protected=ProtectedHostsFile(path, check_s=0),
                )
                await egress.start()
                try:
                    protected = await _send(
                        cport, f"CONNECT crm.example.test:{target} HTTP/1.1\r\n\r\n".encode()
                    )
                    assert b"x-papaia-error: protected_host" in protected.lower()
                    blocked = await _send(cport, b"CONNECT 127.0.0.1:1 HTTP/1.1\r\n\r\n")
                    assert blocked.startswith(b"HTTP/1.1 403")
                    unlisted = await _send(cport, b"CONNECT example.org:443 HTTP/1.1\r\n\r\n")
                    assert unlisted.startswith(b"HTTP/1.1 403")
                finally:
                    await egress.close()
            assert exit_.heads == []  # none of them was passed on

    run(body())


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("", None),
        ("egress-papaia-flow:3128", ("egress-papaia-flow", 3128)),
        ("10.0.0.7:3128", ("10.0.0.7", 3128)),
    ],
)
def test_the_upstream_exit_comes_from_the_environment(text: str, expected: Any) -> None:
    assert upstream_of({"FLOW_EGRESS_UPSTREAM": text}) == expected
    assert upstream_of({}) is None


@pytest.mark.parametrize(
    "text", ["http://egress:3128", "egress", "egress:0", "egress:70000", "user@egress:3128", ":1"]
)
def test_a_malformed_upstream_exit_stops_the_start(text: str) -> None:
    with pytest.raises(ValueError, match="FLOW_EGRESS_UPSTREAM"):
        upstream_of({"FLOW_EGRESS_UPSTREAM": text})
