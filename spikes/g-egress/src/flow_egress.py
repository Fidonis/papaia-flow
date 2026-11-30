"""Spike (g) egress proxy: the only exit for provider networks (OP-86, SE-33).

Two mechanisms, both per provider and bound to the provider's network:

* HTTP ``CONNECT`` on port 3128 for hosts in the provider's ``connect`` list;
* target-bound TCP forwards: one listening port per approved connection that
  always connects to exactly one target (raw protocols: SQL, SMB, SFTP, MQTT,
  Modbus TCP, IMAP). No UDP.

The provider is recognised by the local address the connection arrived on:
the proxy has one address per provider network and binds every listener to
that address only. Every target is resolved once, all addresses are checked
against the blocked ranges, and the connection is pinned to the checked
address. One JSON line per connection goes to stdout (target and byte counts).
"""

from __future__ import annotations

import asyncio
import ipaddress
import json
import socket
import sys
import time
from pathlib import Path
from typing import Any

ALWAYS_BLOCKED = [
    ipaddress.ip_network(n)
    for n in (
        "127.0.0.0/8",
        "169.254.0.0/16",  # link-local incl. 169.254.169.254
        "0.0.0.0/8",
        "::1/128",
        "fe80::/10",
        "fc00::/7",
        "::ffff:0:0/96",  # IPv4-mapped
    )
]


def log(**fields: Any) -> None:
    fields["ts"] = round(time.time(), 3)
    print(json.dumps(fields), flush=True)


class Egress:
    def __init__(self, config: dict[str, Any]) -> None:
        self.config = config
        self.blocked = ALWAYS_BLOCKED + [
            ipaddress.ip_network(n) for n in config.get("provider_subnets", [])
        ]

    async def resolve_checked(self, host: str, port: int) -> str:
        loop = asyncio.get_running_loop()
        infos = await loop.getaddrinfo(host, port, type=socket.SOCK_STREAM)
        addrs = sorted({info[4][0] for info in infos})
        for addr in addrs:
            ip = ipaddress.ip_address(addr)
            if any(ip in net for net in self.blocked):
                raise PermissionError(f"{host} resolves to blocked address {addr}")
        if not addrs:
            raise PermissionError(f"{host} does not resolve")
        return addrs[0]

    async def pipe(
        self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter, counter: list[int]
    ) -> None:
        try:
            while data := await reader.read(65536):
                counter[0] += len(data)
                writer.write(data)
                await writer.drain()
        except (ConnectionError, asyncio.IncompleteReadError):
            pass
        finally:
            try:
                writer.close()
            except Exception:  # noqa: BLE001, S110 - best effort close
                pass

    async def splice(
        self,
        client_r: asyncio.StreamReader,
        client_w: asyncio.StreamWriter,
        ip: str,
        port: int,
        meta: dict[str, Any],
        greeting: bytes = b"",
    ) -> None:
        try:
            up_r, up_w = await asyncio.wait_for(asyncio.open_connection(ip, port), 5)
        except (OSError, TimeoutError) as exc:
            log(verdict="upstream_failed", error=str(exc), **meta)
            if greeting:
                client_w.write(b"HTTP/1.1 502 Bad Gateway\r\n\r\n")
            client_w.close()
            return
        if greeting:
            client_w.write(greeting)
            await client_w.drain()
        up, down = [0], [0]
        await asyncio.gather(
            self.pipe(client_r, up_w, up), self.pipe(up_r, client_w, down)
        )
        log(verdict="closed", bytes_out=up[0], bytes_in=down[0], pinned_ip=ip, **meta)

    def forward_handler(self, provider: str, fwd: dict[str, Any]):  # type: ignore[no-untyped-def]
        async def handle(r: asyncio.StreamReader, w: asyncio.StreamWriter) -> None:
            meta = {
                "provider": provider,
                "connection": fwd["connection"],
                "target": f"{fwd['host']}:{fwd['port']}",
                "peer": w.get_extra_info("peername")[0],
            }
            try:
                ip = await self.resolve_checked(fwd["host"], fwd["port"])
            except (PermissionError, OSError) as exc:
                log(verdict="denied", reason=str(exc), **meta)
                w.close()
                return
            log(verdict="allowed", mode="forward", **meta)
            await self.splice(r, w, ip, fwd["port"], meta)

        return handle

    def connect_handler(self, provider: str, allowed: set[str]):  # type: ignore[no-untyped-def]
        async def handle(r: asyncio.StreamReader, w: asyncio.StreamWriter) -> None:
            peer = w.get_extra_info("peername")[0]
            try:
                head = await asyncio.wait_for(r.readuntil(b"\r\n\r\n"), 10)
            except (asyncio.IncompleteReadError, asyncio.LimitOverrunError, TimeoutError):
                w.close()
                return
            parts = head.split(b"\r\n", 1)[0].decode("latin-1").split()
            if len(parts) != 3 or parts[0] != "CONNECT":  # noqa: PLR2004
                log(verdict="denied", provider=provider, peer=peer, reason="method")
                w.write(b"HTTP/1.1 405 Method Not Allowed\r\n\r\n")
                w.close()
                return
            target = parts[1].lower()
            host, _, port_s = target.rpartition(":")
            meta = {"provider": provider, "mode": "connect", "target": target, "peer": peer}
            if target not in allowed or not port_s.isdigit():
                log(verdict="denied", reason="not in target list", **meta)
                w.write(b"HTTP/1.1 403 Forbidden\r\n\r\n")
                w.close()
                return
            try:
                ip = await self.resolve_checked(host, int(port_s))
            except (PermissionError, OSError) as exc:
                log(verdict="denied", reason=str(exc), **meta)
                w.write(b"HTTP/1.1 403 Forbidden\r\n\r\n")
                w.close()
                return
            log(verdict="allowed", **meta)
            await self.splice(
                r, w, ip, int(port_s), meta, greeting=b"HTTP/1.1 200 Connection established\r\n\r\n"
            )

        return handle

    async def run(self) -> None:
        servers = []
        for provider, spec in self.config["providers"].items():
            listen = spec["listen"]
            allowed = {f"{c['host']}:{c['port']}".lower() for c in spec.get("connect", [])}
            servers.append(
                await asyncio.start_server(self.connect_handler(provider, allowed), listen, 3128)
            )
            for fwd in spec.get("forwards", []):
                servers.append(
                    await asyncio.start_server(
                        self.forward_handler(provider, fwd), listen, fwd["listen_port"]
                    )
                )
            log(
                event="listening",
                provider=provider,
                listen=listen,
                connect=sorted(allowed),
                forwards={f["listen_port"]: f"{f['host']}:{f['port']}" for f in spec.get("forwards", [])},
            )
        await asyncio.gather(*(s.serve_forever() for s in servers))


def main() -> None:
    config = json.loads(Path(sys.argv[1]).read_text())
    asyncio.run(Egress(config).run())


if __name__ == "__main__":
    main()
