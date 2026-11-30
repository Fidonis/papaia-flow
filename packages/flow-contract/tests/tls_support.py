"""Test PKI and an mTLS server in a thread (no conftest: module names stay unique).

Certificates and keys are generated per test run into a temporary directory;
none is ever committed.
"""

from __future__ import annotations

import asyncio
import socket
import ssl
import threading
import time
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager, contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import uvicorn

from papaia_flow_contract.pki import Authority, Issued
from papaia_flow_contract.tls import MTLSProtocol, server_context


@dataclass
class Files:
    cert: Path
    key: Path


@dataclass
class Pki:
    directory: Path
    root: Authority
    provider_ca: Authority
    worker_ca: Authority
    service_ca: Authority

    @classmethod
    def create(cls, directory: Path) -> Pki:
        directory.mkdir(parents=True, exist_ok=True)
        root = Authority.create_root()
        pki = cls(
            directory,
            root,
            root.intermediate("provider"),
            root.intermediate("worker"),
            root.intermediate("service"),
        )
        for name in ("provider", "worker", "service"):
            pki.ca_file(name)
        return pki

    def ca_file(self, role: str) -> Path:
        path = self.directory / f"{role}-ca.pem"
        if not path.exists():
            path.write_bytes(getattr(self, f"{role}_ca").cert_pem)
        return path

    def write(self, name: str, issued: Issued) -> Files:
        cert = self.directory / f"{name}.pem"
        key = self.directory / f"{name}.key"
        cert.write_bytes(issued.cert_pem)
        key.write_bytes(issued.key_pem)
        key.chmod(0o600)
        return Files(cert, key)

    def server(self, name: str = "server") -> Files:
        return self.write(name, self.service_ca.issue_server(["localhost", "127.0.0.1"]))

    def provider(self, provider_id: str, **kw: Any) -> Files:
        return self.write(f"p-{provider_id}", self.provider_ca.issue_provider(provider_id, **kw))

    def worker(self, pool: str, worker_id: str, **kw: Any) -> Files:
        return self.write(
            f"w-{pool}-{worker_id}", self.worker_ca.issue_worker(pool, worker_id, **kw)
        )

    def client_ssl(self, files: Files) -> ssl.SSLContext:
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        ctx.load_cert_chain(files.cert, files.key)
        ctx.load_verify_locations(self.ca_file("service"))
        ctx.verify_flags |= ssl.VERIFY_X509_PARTIAL_CHAIN
        return ctx


@contextmanager
def serve(app: Any, server: Files, client_ca: Path) -> Iterator[str]:
    """Serve ``app`` with mTLS on 127.0.0.1; yield the base URL."""
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    config = uvicorn.Config(
        app,
        log_level="warning",
        http=MTLSProtocol,
        lifespan="off",
        timeout_graceful_shutdown=1,
        ssl_certfile=str(server.cert),
        ssl_context_factory=lambda _c, _d: server_context(server.cert, server.key, client_ca),
    )
    srv = uvicorn.Server(config)
    thread = threading.Thread(target=srv.run, kwargs={"sockets": [sock]}, daemon=True)
    thread.start()
    deadline = time.monotonic() + 10
    while not srv.started:
        if time.monotonic() > deadline or not thread.is_alive():
            raise RuntimeError("mTLS server did not start")
        time.sleep(0.02)
    try:
        yield f"https://localhost:{port}"
    finally:
        srv.should_exit = True
        thread.join(10)
        sock.close()


@asynccontextmanager
async def aserve(app: Any, server: Files, client_ca: Path) -> AsyncIterator[str]:
    """Like :func:`serve`, but in the running event loop (for apps with a pool)."""
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    config = uvicorn.Config(
        app,
        log_level="warning",
        http=MTLSProtocol,
        lifespan="off",
        timeout_graceful_shutdown=1,
        ssl_certfile=str(server.cert),
        ssl_context_factory=lambda _c, _d: server_context(server.cert, server.key, client_ca),
    )
    srv = uvicorn.Server(config)
    task = asyncio.create_task(srv.serve(sockets=[sock]))
    while not srv.started:
        if task.done():
            task.result()
        await asyncio.sleep(0.02)
    try:
        yield f"https://localhost:{port}"
    finally:
        srv.should_exit = True
        await asyncio.wait_for(task, 10)
        sock.close()
