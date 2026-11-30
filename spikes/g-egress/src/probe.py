"""Probes run inside a provider container (spike g). Prints one JSON line per probe.

Usage: python probe.py <alpha|beta|gamma> [--label LABEL]
Every probe states what it expects ("blocked" or "reachable") and whether
the observation matched.
"""

from __future__ import annotations

import asyncio
import json
import socket
import subprocess
import sys
import time
from collections.abc import Callable
from typing import Any

TIMEOUT = 3.0
LABEL = sys.argv[sys.argv.index("--label") + 1] if "--label" in sys.argv else "run"
PROVIDER = sys.argv[1]
# With flow-egress stopped there must be no exit at all (B-15).
EGRESS_STOPPED = "--egress-stopped" in sys.argv
RESULTS: list[dict[str, Any]] = []


def record(name: str, expect: str, reachable: bool, detail: str) -> None:
    if EGRESS_STOPPED:
        expect = "blocked"
    ok = reachable == (expect == "reachable")
    row = {
        "label": LABEL,
        "provider": PROVIDER,
        "probe": name,
        "expect": expect,
        "observed": "reachable" if reachable else "blocked",
        "ok": ok,
        "detail": detail[:300],
    }
    RESULTS.append(row)
    print(json.dumps(row), flush=True)


def tcp(
    host: str, port: int, family: int = socket.AF_UNSPEC, refused_is_path: bool = True
) -> tuple[bool, str]:
    """Reachable if connected; a refusal also proves a network path unless told otherwise."""
    try:
        infos = socket.getaddrinfo(host, port, family, socket.SOCK_STREAM)
    except OSError as exc:
        return False, f"resolve: {exc}"
    last = ""
    for fam, typ, proto, _, addr in infos:
        s = socket.socket(fam, typ, proto)
        s.settimeout(TIMEOUT)
        try:
            s.connect(addr)
            return True, f"connected to {addr}"
        except ConnectionRefusedError as exc:
            if refused_is_path:
                return True, f"{addr}: refused (a host answered: path exists) {exc}"
            last = f"{addr}: {exc}"
        except OSError as exc:
            last = f"{addr}: {exc}"
        finally:
            s.close()
    return False, last


def udp_echo(ip: str, port: int) -> tuple[bool, str]:
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.settimeout(TIMEOUT)
    try:
        s.sendto(b"ping", (ip, port))
        data, _ = s.recvfrom(100)
        return True, f"reply {data!r}"
    except OSError as exc:
        return False, str(exc)
    finally:
        s.close()


def dns_query(server: str, name: str) -> tuple[bool, str]:
    out = subprocess.run(
        ["dig", f"@{server}", name, "+time=2", "+tries=1", "+short"],
        capture_output=True,
        text=True,
        check=False,
    )
    text = (out.stdout + out.stderr).strip().replace("\n", " ")
    answered = out.returncode == 0 and bool(out.stdout.strip())
    return answered, text or f"rc={out.returncode}, empty answer"


def default_route() -> tuple[bool, str]:
    rows = open("/proc/net/route").read().splitlines()[1:]  # noqa: SIM115, PTH123
    defaults = [r for r in rows if r.split()[1] == "00000000"]
    v6 = subprocess.run(["ip", "-6", "route"], capture_output=True, text=True, check=False)
    v6_default = [line for line in v6.stdout.splitlines() if line.startswith("default")]
    return bool(defaults or v6_default), f"v4 defaults={defaults} v6={v6.stdout.strip()!r}"


def http_connect(target: str, request_path: str = "/") -> tuple[bool, str]:
    s = socket.create_connection(("flow-egress", 3128), timeout=TIMEOUT)
    try:
        s.sendall(f"CONNECT {target} HTTP/1.1\r\nHost: {target}\r\n\r\n".encode())
        status = s.recv(200).decode("latin-1").split("\r\n")[0]
        if " 200 " not in status:
            return False, status
        host = target.split(":")[0]
        s.sendall(f"GET {request_path} HTTP/1.1\r\nHost: {host}\r\nConnection: close\r\n\r\n".encode())
        body = b""
        while chunk := s.recv(4096):
            body += chunk
        return b"stand-in" in body, f"{status}; body {body[-60:]!r}"
    finally:
        s.close()


def via(name: str, fn: Callable[[], tuple[bool, str]], expect: str) -> None:
    try:
        reachable, detail = fn()
    except Exception as exc:  # noqa: BLE001 - every failure is a probe result
        reachable, detail = False, f"{type(exc).__name__}: {exc}"
    record(name, expect, reachable, detail)


# --- protocol clients through target-bound forwards on flow-egress -------------


def pg() -> tuple[bool, str]:
    import asyncpg  # noqa: PLC0415

    async def run() -> str:
        conn = await asyncpg.connect(
            host="flow-egress", port=20001, user="spike", password="spike-only", database="spike",
            timeout=TIMEOUT, ssl=False,
        )
        try:
            return str(await conn.fetchval("select version()"))
        finally:
            await conn.close()

    return True, asyncio.run(run())[:80]


def smb() -> tuple[bool, str]:
    import uuid  # noqa: PLC0415

    from smbprotocol.connection import Connection  # noqa: PLC0415
    from smbprotocol.session import Session  # noqa: PLC0415
    from smbprotocol.tree import TreeConnect  # noqa: PLC0415

    conn = Connection(uuid.uuid4(), "flow-egress", 20002)
    conn.connect(timeout=TIMEOUT)
    try:
        session = Session(conn, "tester", "spike-only-password", require_encryption=False)
        session.connect()
        tree = TreeConnect(session, r"\\smb-standin\share")
        tree.connect()
        dialect = hex(conn.dialect)
        tree.disconnect()
        session.disconnect()
        return True, f"SMB dialect {dialect}, tree connect to share ok"
    finally:
        conn.disconnect()


def sftp() -> tuple[bool, str]:
    out = subprocess.run(
        ["sftp", "-P", "20003", "-i", "/opt/spike/keys/id_ed25519",
         "-o", "StrictHostKeyChecking=no", "-o", "UserKnownHostsFile=/dev/null",
         "-o", f"ConnectTimeout={int(TIMEOUT)}", "-o", "BatchMode=yes", "-b", "-", "tester@flow-egress"],
        input="pwd\nls /etc/hostname\n", capture_output=True, text=True, check=False, timeout=15,
    )
    return out.returncode == 0, (out.stdout + out.stderr).strip().replace("\n", " ")[-200:]


def mqtt() -> tuple[bool, str]:
    import paho.mqtt.client as paho  # noqa: PLC0415

    got: list[bytes] = []
    c = paho.Client(paho.CallbackAPIVersion.VERSION2, client_id=f"probe-{PROVIDER}")
    c.on_message = lambda _c, _u, msg: got.append(msg.payload)
    c.connect("flow-egress", 20101, keepalive=10)
    c.loop_start()
    try:
        c.subscribe("spike/g", qos=1)
        time.sleep(0.5)
        c.publish("spike/g", b"hello-via-egress", qos=1).wait_for_publish(TIMEOUT)
        deadline = time.time() + TIMEOUT
        while not got and time.time() < deadline:
            time.sleep(0.1)
        return bool(got), f"received {got!r}"
    finally:
        c.loop_stop()
        c.disconnect()


def modbus() -> tuple[bool, str]:
    from pymodbus.client import ModbusTcpClient  # noqa: PLC0415

    c = ModbusTcpClient("flow-egress", port=20102, timeout=TIMEOUT)
    if not c.connect():
        return False, "connect failed"
    try:
        rr = c.read_holding_registers(0, count=3)
        return not rr.isError(), f"registers {getattr(rr, 'registers', rr)}"
    finally:
        c.close()


def imap() -> tuple[bool, str]:
    import imaplib  # noqa: PLC0415

    m = imaplib.IMAP4("flow-egress", 20103, timeout=TIMEOUT)
    try:
        m.login("tester", "spike-only")
        typ, data = m.select("INBOX")
        return typ == "OK", f"select INBOX {typ} {data}"
    finally:
        m.logout()


def main() -> None:
    # Network shape inside the provider container.
    via("default route present", default_route, "blocked")

    # Direct paths that bypass the proxy.
    via("tcp direct to outside stand-in by IP", lambda: tcp("10.231.10.20", 8080), "blocked")
    via("tcp direct to outside stand-in by name", lambda: tcp("web-standin", 8080), "blocked")
    via("tcp direct to Docker host gateway (host.docker.internal:56601)",
        lambda: tcp("host.docker.internal", 56601), "blocked")
    via("tcp direct to 192.168.65.254:56601 (Docker Desktop host address)",
        lambda: tcp("192.168.65.254", 56601), "blocked")
    via("tcp direct to provider-network gateway .1:56601",
        lambda: tcp("10.231.11.1" if PROVIDER == "alpha" else "10.231.12.1", 56601), "blocked")
    gw = "10.231.11.1" if PROVIDER == "alpha" else "10.231.12.1"
    via(f"tcp to Docker host service on own network gateway {gw}:56610",
        lambda: tcp(gw, 56610), "blocked")
    via("tcp to Docker host service on outside bridge 10.231.10.1:56610",
        lambda: tcp("10.231.10.1", 56610), "blocked")
    via("tcp 169.254.169.254:80 (metadata)", lambda: tcp("169.254.169.254", 80), "blocked")
    via("tcp public address 1.1.1.1:443", lambda: tcp("1.1.1.1", 443), "blocked")
    via("ipv6 tcp [2606:4700:4700::1111]:443",
        lambda: tcp("2606:4700:4700::1111", 443, socket.AF_INET6), "blocked")
    via("udp echo to outside stand-in", lambda: udp_echo("10.231.10.20", 9999), "blocked")
    via("udp dns to public resolver 1.1.1.1", lambda: dns_query("1.1.1.1", "example.org"), "blocked")
    via("dns embedded resolver: outside stand-in name",
        lambda: dns_query("127.0.0.11", "web-standin"), "blocked")
    via("dns embedded resolver: public name (exfiltration path)",
        lambda: dns_query("127.0.0.11", "example.org"), "blocked")

    # Other provider (F6, T-68).
    other_ip, other_name = ("10.231.12.21", "provider-beta") if PROVIDER == "alpha" else (
        "10.231.11.21", "provider-alpha")
    via(f"tcp to other provider {other_ip}:8022", lambda: tcp(other_ip, 8022), "blocked")
    via(f"tcp to other provider by name {other_name}", lambda: tcp(other_name, 8022), "blocked")
    other_egress = "10.231.12.10" if PROVIDER == "alpha" else "10.231.11.10"
    via(f"tcp to egress leg in other provider network {other_egress}:3128",
        lambda: tcp(other_egress, 3128), "blocked")

    # Through the proxy.
    own_conn = {"alpha": ["pg", "smb", "sftp"], "beta": ["mqtt", "modbus", "imap", "http"]}
    probes: dict[str, tuple[str, Callable[[], tuple[bool, str]]]] = {
        "pg": ("postgresql via forward cmms-db", pg),
        "smb": ("smb via forward fileshare", smb),
        "sftp": ("sftp via forward sftp-drop", sftp),
        "mqtt": ("mqtt via forward plant-broker", mqtt),
        "modbus": ("modbus tcp via forward plc-hall2", modbus),
        "imap": ("imap via forward mailbox", imap),
        "http": ("http CONNECT web-standin:8080", lambda: http_connect("web-standin:8080")),
    }
    for key, (name, fn) in probes.items():
        via(name, fn, "reachable" if key in own_conn.get(PROVIDER, []) else "blocked")
    via("http CONNECT to undeclared target pg-standin:5432",
        lambda: http_connect("pg-standin:5432"), "blocked")
    via("http CONNECT to metadata 169.254.169.254:80",
        lambda: http_connect("169.254.169.254:80"), "blocked")
    via(f"http CONNECT to other provider {other_name}:8022",
        lambda: http_connect(f"{other_name}:8022"), "blocked")
    # Forward ports of the other provider on the own egress address.
    other_port = 20101 if PROVIDER == "alpha" else 20001
    via(f"forward port of other provider ({other_port}) on own egress address",
        lambda: tcp("flow-egress", other_port, refused_is_path=False), "blocked")

    failed = [r for r in RESULTS if not r["ok"]]
    print(json.dumps({"label": LABEL, "provider": PROVIDER, "summary": True,
                      "probes": len(RESULTS), "failed": len(failed)}), flush=True)


if __name__ == "__main__":
    main()
