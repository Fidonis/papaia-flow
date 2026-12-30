"""Running a provider as a process (AR-35, OP-107).

``main(provider)`` is the entry point of a provider built from the template.
It serves the provider side over mTLS and, when the provider has stream
triggers, runs the stream bridge. Settings come from the environment, the
same names the shipped providers use:

* ``FLOW_PROVIDER_CERT``, ``FLOW_PROVIDER_KEY``: the provider's certificate
  and key from the Flow CA.
* ``FLOW_WORKER_CA``: the CA of the callers (flow-worker, flow-poller).
* ``FLOW_LISTEN_HOST``, ``FLOW_LISTEN_PORT``: listener, ``0.0.0.0:8443``.
* ``FLOW_INGRESS_URL``, ``FLOW_SERVICE_CA``: the client of flow-ingress for
  stream triggers, artifacts, the back channel and secret redemption. Every
  body is signed (SE-91) with ``FLOW_SIGNING_KEY`` (a file with an Ed25519
  private key, scheme ``v1a``; its public key is registered with the
  provider) or, for a provider of the platform, ``FLOW_SIGNING_SECRET`` (a
  file with the shared secret, scheme ``v1``).
* ``FLOW_INSTANCE``: the instance name, the host name by default.
* ``FLOW_BUFFER_DIR``: disk buffers of the network edge (GW-56); memory
  buffers without it.

Without ``FLOW_PROVIDER_CERT`` the listener refuses to start: a provider is
never served without mTLS. With flow-ingress settings, calls whose connection
carries a ``secret_ref`` are redeemed there with the certificate key.

``keygen PATH`` writes a new Ed25519 signing key (mode 0600) and prints the
public key for ``flow provider register --signing-key``.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import signal
import socket
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx
import uvicorn
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from papaia_flow_contract_core import sealing, spec
from papaia_flow_contract_core.signing import SigningAuth, public_key_text
from papaia_flow_contract_core.tls import MTLSProtocol, client_context, server_context
from papaia_flow_sdk.app import SecretRedeemer
from papaia_flow_sdk.client import FlowClient
from papaia_flow_sdk.provider import Provider
from papaia_flow_sdk.serving import KEEP_ALIVE_SECONDS
from papaia_flow_sdk.stream import StreamBridge


@dataclass(frozen=True)
class Settings:
    cert: Path
    key: Path
    worker_ca: Path
    host: str
    port: int
    instance: str
    ingress_url: str | None
    service_ca: Path | None
    signing_secret: Path | None
    signing_key: Path | None
    buffer_dir: Path | None

    @classmethod
    def from_env(cls, env: dict[str, str]) -> Settings:
        missing = [
            k
            for k in ("FLOW_PROVIDER_CERT", "FLOW_PROVIDER_KEY", "FLOW_WORKER_CA")
            if not env.get(k)
        ]
        if missing:
            raise SystemExit(f"a provider is served over mTLS only; set {', '.join(missing)}")
        ingress = env.get("FLOW_INGRESS_URL") or None
        if ingress:
            if not env.get("FLOW_SERVICE_CA"):
                raise SystemExit("FLOW_INGRESS_URL needs FLOW_SERVICE_CA")
            if bool(env.get("FLOW_SIGNING_KEY")) == bool(env.get("FLOW_SIGNING_SECRET")):
                raise SystemExit("FLOW_INGRESS_URL needs FLOW_SIGNING_KEY or FLOW_SIGNING_SECRET")
        return cls(
            cert=Path(env["FLOW_PROVIDER_CERT"]),
            key=Path(env["FLOW_PROVIDER_KEY"]),
            worker_ca=Path(env["FLOW_WORKER_CA"]),
            host=env.get("FLOW_LISTEN_HOST", "0.0.0.0"),  # noqa: S104 - own network
            port=int(env.get("FLOW_LISTEN_PORT", "8443")),
            instance=env.get("FLOW_INSTANCE") or socket.gethostname(),
            ingress_url=ingress,
            service_ca=Path(env["FLOW_SERVICE_CA"]) if ingress else None,
            signing_secret=_path(env, "FLOW_SIGNING_SECRET") if ingress else None,
            signing_key=_path(env, "FLOW_SIGNING_KEY") if ingress else None,
            buffer_dir=Path(env["FLOW_BUFFER_DIR"]) if env.get("FLOW_BUFFER_DIR") else None,
        )


def _path(env: dict[str, str], key: str) -> Path | None:
    return Path(env[key]) if env.get(key) else None


def signing(settings: Settings) -> SigningAuth:
    """``v1a`` with the provider's Ed25519 key, else ``v1`` with the shared secret."""
    if settings.signing_key is not None:
        key = serialization.load_pem_private_key(settings.signing_key.read_bytes(), None)
        if not isinstance(key, Ed25519PrivateKey):
            raise SystemExit("FLOW_SIGNING_KEY is no Ed25519 private key")
        return SigningAuth(private_key=key)
    if settings.signing_secret is not None:
        return SigningAuth(secret=settings.signing_secret.read_bytes().strip())
    raise ValueError("no signing settings")


def flow_http(settings: Settings) -> httpx.AsyncClient:
    """mTLS client of flow-ingress that signs every body (SE-91)."""
    if not (settings.ingress_url and settings.service_ca):
        raise ValueError("no flow-ingress settings")
    return httpx.AsyncClient(
        base_url=settings.ingress_url,
        verify=client_context(settings.cert, settings.key, settings.service_ca),
        auth=signing(settings),
    )


def redeemer(provider: Provider, flow: FlowClient | None, settings: Settings) -> Any:
    """Secret redemption at flow-ingress with the certificate key (SE-91 b)."""
    if flow is None:
        return None
    key = sealing.load_certificate_key(settings.key.read_bytes())
    return SecretRedeemer(flow.http, provider.name, key)


def keygen(path: Path) -> str:
    """A new Ed25519 signing key at ``path`` (0600); returns the public key text."""
    key = Ed25519PrivateKey.generate()
    pem = key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    )
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "wb") as out:
        out.write(pem)
    return public_key_text(key)


def flow_client(provider: Provider, settings: Settings) -> FlowClient | None:
    """The provider's client of the Flow side, or ``None`` without settings."""
    if not settings.ingress_url:
        return None
    manifest = provider.manifest()
    return FlowClient(
        flow_http(settings),
        manifest["metadata"]["name"],
        settings.instance,
        spec.manifest_digest(manifest),
    )


def server_config(app: Any, settings: Settings) -> uvicorn.Config:
    """The mTLS listener of the provider side (callers from the worker CA)."""
    return uvicorn.Config(
        app,
        host=settings.host,
        port=settings.port,
        http=MTLSProtocol,
        lifespan="off",
        log_level="warning",
        proxy_headers=False,
        ssl_certfile=str(settings.cert),
        ssl_context_factory=lambda _c, _d: server_context(
            settings.cert, settings.key, settings.worker_ca
        ),
        timeout_keep_alive=KEEP_ALIVE_SECONDS,
    )


async def run(provider: Provider, settings: Settings, stop: asyncio.Event) -> None:
    """Listener and, for stream triggers, the stream bridge until ``stop``."""
    flow = provider.flow = flow_client(provider, settings)
    app = provider.app(redeem=redeemer(provider, flow, settings))
    server = uvicorn.Server(server_config(app, settings))
    tasks = [asyncio.create_task(server.serve())]
    streams = [t for t in provider.triggers.values() if t.delivery == "stream"]
    if streams and flow is None:
        raise SystemExit("stream triggers need FLOW_INGRESS_URL")
    if streams and flow is not None:
        bridge = StreamBridge(provider, flow, buffer_dir=settings.buffer_dir)
        tasks.append(asyncio.create_task(_bridge(bridge, stop)))
    await stop.wait()
    server.should_exit = True
    await asyncio.gather(*tasks, return_exceptions=True)


async def _bridge(bridge: StreamBridge, stop: asyncio.Event) -> None:  # pragma: no cover
    while not stop.is_set():
        try:
            await bridge.run(stop)
        except (httpx.HTTPError, OSError):
            await asyncio.sleep(2.0)  # Flow not reachable yet or restarted


def main(provider: Provider, argv: list[str] | None = None) -> int:
    """``serve`` (default), ``manifest`` (prints the manifest as JSON) or
    ``keygen PATH`` (a new signing key; prints its public key)."""
    parser = argparse.ArgumentParser(prog=provider.name)
    parser.add_argument(
        "command", nargs="?", default="serve", choices=["serve", "manifest", "keygen"]
    )
    parser.add_argument("path", nargs="?", type=Path)
    args = parser.parse_args(argv)
    if args.command == "manifest":
        sys.stdout.write(json.dumps(provider.manifest(), indent=2, sort_keys=True) + "\n")
        return 0
    if args.command == "keygen":
        if args.path is None:
            parser.error("keygen needs the path of the new key")
        sys.stdout.write(keygen(args.path) + "\n")
        return 0
    settings = Settings.from_env(dict(os.environ))  # pragma: no cover

    async def serve() -> None:  # pragma: no cover - process loop
        stop = asyncio.Event()
        loop = asyncio.get_running_loop()
        loop.add_signal_handler(signal.SIGTERM, stop.set)
        loop.add_signal_handler(signal.SIGINT, stop.set)
        await run(provider, settings, stop)

    asyncio.run(serve())  # pragma: no cover
    return 0  # pragma: no cover
