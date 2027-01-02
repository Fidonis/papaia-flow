"""``flow-provider-host``: serves a shipped provider (T-67, ADR 0034).

``FLOW_PROVIDER`` selects the provider:

* ``files``: listener over mTLS with the provider certificate of the Flow CA;
  accepts only worker certificates. Root directory ``FLOW_FILES_ROOT``.
* ``sql``: parameterised statements against PostgreSQL through approved
  connections, same listener; the database only through a target-bound
  forward of ``flow-egress``.
* ``sql-standin``: the stand-in of the reference workflow R3 (recording sink,
  ``papaia_flow_providers.standins``), same listener. Records under
  ``FLOW_STANDIN_DIR``, optional fixed rows in ``FLOW_STANDIN_ROWS``.
* ``mcp``: the MCP bridge (AR-58, ADR 0075) for the MCP server at
  ``FLOW_MCP_URL``, serving the approved manifest in ``FLOW_MCP_MANIFEST``;
  same listener. An OIDC resource: the context assertion is enforced
  (``FLOW_CONTEXT_*``). Outbound traffic goes through ``HTTPS_PROXY``
  (flow-egress).
* ``link``: the bridge for the declared actions of an add-on (ADR 0115),
  same listener. ``FLOW_LINK_ADDON`` names the add-on, ``FLOW_LINK_DECLARATION``
  the file with its approved declaration (``flow link show <add-on>
  --declaration``), ``FLOW_LINK_SERVERS`` the addresses of its tool servers
  (``name=url,...``). The key of a ``service`` action comes by secret
  reference; the context assertion is enforced (``FLOW_CONTEXT_*``).
  ``FLOW_LINK_PLATFORM_CA`` names the CA bundle of the platform PKI, the only
  trust anchor of https addresses inside the installation (ADR 0198); without
  it they get no call.
* ``http``: calls of HTTP APIs through approved connections, same listener;
  out only through ``flow-egress`` (``HTTPS_PROXY``). ``FLOW_HTTP_INTERNAL_TARGETS``
  lists the whole addresses inside the installation a signed event of an
  approved notification channel may reach (ADR 0120), ``FLOW_HTTP_INTERNAL_CA``
  the CA their certificates are checked against.
* ``soap``: operations of SOAP services through approved connections, same
  listener and egress as ``http``.
* ``docs``: reads and writes documents, same listener; no connection and
  no way out.
* ``mail``: sends mail through approved connections, same listener; the
  SMTP server only through a target-bound forward of ``flow-egress``.
* ``modbus``: reads and writes registers of Modbus TCP devices through
  approved connections and polls them for changes (pull trigger), same
  listener; the device only through a target-bound forward of ``flow-egress``.
* ``mqtt``: the action ``publish`` on the same listener, and the stream
  bridge of the trigger ``message`` (one MQTT connection per leased
  subscription, settings and secrets by lease redemption, ADR 0089); the
  broker only through a target-bound forward of ``flow-egress``.
* ``webhook``: no listener for Flow; receives senders' webhooks on
  ``FLOW_WEBHOOK_PORT`` (plain HTTP behind the TLS proxy, own host name,
  OP-34) and delivers them like ``schedule`` over the stream bridge. Hook
  secrets come by lease redemption (ADR 0089); keys of ``oidc`` hooks from
  their ``jwks_url`` only through ``flow-egress`` (``HTTPS_PROXY``). With
  ``FLOW_WEBHOOK_MTLS_PORT``, ``FLOW_WEBHOOK_TLS_CERT``, ``FLOW_WEBHOOK_TLS_KEY``
  and ``FLOW_WEBHOOK_CLIENT_CA`` a second listener takes ``mtls`` hooks
  (ADR 0090).
* ``schedule``: no listener; the stream bridge delivers due times to
  ``FLOW_INGRESS_URL`` over mTLS, signed with the shared secret in
  ``FLOW_SIGNING_SECRET`` (a file).

``sql`` and ``docs`` hand rows over as artifact pages when a step asks for
an export (ADR 0080). They upload over the same mTLS and signing as the
stream bridge, so the export needs ``FLOW_INGRESS_URL`` with the settings of
the bridge; without them an export fails with ``permanent`` and everything
else works. ``link`` and ``mcp`` fetch the files a step hands to a file
field over the same channel (ADR 0228).
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import signal
import socket
import ssl
from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx
import uvicorn
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec

from papaia_flow_contract import link, spec
from papaia_flow_contract.context import ContextVerifier, jwks_keys
from papaia_flow_contract.signing import SigningAuth
from papaia_flow_contract.tls import MTLSProtocol, client_context, server_context
from papaia_flow_contract.tracing import ENV_ENDPOINT
from papaia_flow_providers import (
    docs,
    files,
    http_provider,
    link_bridge,
    mail,
    mcp_bridge,
    modbus,
    mqtt,
    schedule,
    soap,
    sql,
    standins,
    webhook,
    webhook_oidc,
)
from papaia_flow_providers.internal_target import InternalTargets
from papaia_flow_sdk import TELEMETRY, FlowClient, SecretRedeemer
from papaia_flow_sdk.serving import KEEP_ALIVE_SECONDS
from papaia_flow_services import security_profile
from papaia_flow_services.observability import Telemetry

log = logging.getLogger("flow.provider-host")

SHIPPED = {
    "files": files.MANIFEST,
    "schedule": schedule.MANIFEST,
    "sql": sql.MANIFEST,
    # Registered under the name "sql" (its manifest); the dev stack of R3.
    "sql-standin": standins.MANIFEST,
    "http": http_provider.MANIFEST,
    "soap": soap.MANIFEST,
    "docs": docs.MANIFEST,
    "mail": mail.MANIFEST,
    "modbus": modbus.MANIFEST,
    "mqtt": mqtt.MANIFEST,
    "webhook": webhook.MANIFEST,
}
STREAM = frozenset({"schedule", "webhook", "mqtt"})
# Shipped providers whose app needs no settings from the environment.
LISTENERS: dict[str, Callable[..., Any]] = {
    "http": http_provider.create_app,
    "soap": soap.create_app,
    "docs": docs.create_app,
    "sql": sql.create_app,
    "mail": mail.create_app,
    "modbus": modbus.create_app,
    "mqtt": mqtt.create_app,
}
# Providers with an artifact channel to Flow: exports of rows (ADR 0080),
# input artifacts and mail attachments (ADR 0096). ``files`` has one too, for
# read files, but its app also takes the root (see app_for).
EXPORTS: dict[str, Callable[..., Any]] = {
    "sql": sql.create_app,
    "docs": docs.create_app,
    "mail": mail.create_app,
}


def context_verifier(env: dict[str, str]) -> tuple[ContextVerifier | None, str]:
    """Verification of Flow's context assertion (ADR 0056) for a provider that
    is an OIDC resource: issuer, own audience and the public keys of
    ``flow-control`` from a JWKS file; mode ``enforce`` unless ``log`` or
    ``off`` is set explicitly. ``enforce`` without the verifier settings
    refuses to start (fail closed)."""
    mode = env.get("FLOW_CONTEXT_MODE", "enforce")
    if mode == "off":
        return None, mode
    missing = [
        k
        for k in ("FLOW_CONTEXT_ISSUER", "FLOW_CONTEXT_AUDIENCE", "FLOW_CONTEXT_JWKS")
        if not env.get(k)
    ]
    if missing:
        raise SystemExit(
            f"context mode {mode} needs {', '.join(missing)}; "
            "set FLOW_CONTEXT_MODE=off only for a provider that is no OIDC resource"
        )
    jwks = json.loads(Path(env["FLOW_CONTEXT_JWKS"]).read_text("utf-8"))
    verifier = ContextVerifier(
        env["FLOW_CONTEXT_ISSUER"], env["FLOW_CONTEXT_AUDIENCE"], jwks_keys(jwks)
    )
    return verifier, mode


def artifact_client(
    name: str, env: dict[str, str], manifest: dict[str, Any] | None = None
) -> FlowClient | None:
    """The provider's client of flow-ingress for artifacts (AR-62, ADR 0080, ADR 0096).
    ``manifest`` is the registration of a bridge, which is no shipped provider.
    None when the delivery gives the provider no way there: the provider still
    starts, and a call that needs the channel is refused (``permanent``)."""
    missing = [
        k for k in ("FLOW_INGRESS_URL", "FLOW_SIGNING_SECRET", "FLOW_SERVICE_CA") if not env.get(k)
    ]
    if missing:
        if env.get("FLOW_INGRESS_URL"):
            log.warning(
                "provider %s has FLOW_INGRESS_URL but no %s: no artifact channel",
                name,
                ", ".join(missing),
            )
        return None
    return FlowClient(
        stream_client(env),
        name,
        env.get("FLOW_INSTANCE", socket.gethostname()),
        spec.manifest_digest(SHIPPED[name] if manifest is None else manifest),
    )


def declared_secrets(name: str) -> frozenset[str]:
    """The secrets the contract of a shipped provider declares for its
    connection (``spec.connection.secrets``)."""
    manifest = SHIPPED.get(name)
    connection = (manifest["spec"].get("connection") or {}) if manifest else {}
    return frozenset(str(s) for s in connection.get("secrets") or ())


def redeemer(name: str, env: dict[str, str]) -> SecretRedeemer | None:
    """The way of a shipped provider to the secrets of a call (ADR 0053):
    redemption at flow-ingress over mTLS with the provider certificate, for a
    provider whose contract declares secrets. None for one that declares
    none (it never receives a value, FLOW-112), and None with a warning when
    the delivery gives a declaring provider no ``FLOW_INGRESS_URL``: its
    calls with secrets are then refused with ``secret_unredeemable``."""
    if not declared_secrets(name):
        return None
    if not env.get("FLOW_INGRESS_URL"):
        log.warning(
            "provider %s declares secrets but has no FLOW_INGRESS_URL:"
            " calls with secrets are refused (secret_unredeemable)",
            name,
        )
        return None
    return SecretRedeemer(stream_client(env), name, _certificate_key(env))


def app_for(name: str, env: dict[str, str]) -> Any:
    if name == "files":
        return files.create_app(Path(env["FLOW_FILES_ROOT"]), artifacts=artifact_client(name, env))
    # The secrets of a call come by its reference (ADR 0053, ADR 0119); only
    # a provider whose contract declares secrets takes a redeemer.
    redeem = redeemer(name, env)
    extra: dict[str, Any] = {} if redeem is None else {"redeem": redeem}
    if name in EXPORTS:
        return EXPORTS[name](artifacts=artifact_client(name, env), **extra)
    if name in LISTENERS:
        if name == "http":
            # Internal targets of approved notification channels (ADR 0120),
            # and answers kept as artifacts (ADR 0096).
            extra["internal"] = InternalTargets.from_env(env)
            extra["artifacts"] = artifact_client(name, env)
        return LISTENERS[name](**extra)
    if name == "sql-standin":
        rows = env.get("FLOW_STANDIN_ROWS")
        verifier, mode = context_verifier(env)
        return standins.create_app(
            Path(env["FLOW_STANDIN_DIR"]),
            Path(rows) if rows else None,
            context=verifier,
            context_mode=mode,
        )
    if name == "mcp":
        manifest = json.loads(Path(env["FLOW_MCP_MANIFEST"]).read_text("utf-8"))
        verifier, mode = context_verifier(env)
        upstream = httpx.AsyncClient(timeout=httpx.Timeout(60.0, connect=10.0))
        return mcp_bridge.create_app(
            manifest,
            env["FLOW_MCP_URL"],
            upstream,
            context=verifier,
            context_mode=mode,
            artifacts=artifact_client(manifest["metadata"]["name"], env, manifest),
        )
    if name == "link":
        return link_app(env)
    raise SystemExit(f"no shipped provider {name!r} to host")


LINK_PLATFORM_CA_ENV = link_bridge.PLATFORM_CA_SETTING
LINK_DIRECT_PEER_ENV = "FLOW_LINK_DIRECT_PEER"


def platform_context(env: dict[str, str]) -> ssl.SSLContext | None:
    """The TLS context of the link bridge for addresses inside the
    installation (ADR 0198): the CA bundle of the platform PKI in
    ``FLOW_LINK_PLATFORM_CA`` and no other trust anchor, the host name
    checked. None when the setting is empty or the file holds no CA
    certificate (missing, empty, broken, or a directory Docker made for a
    file that was not there): such addresses then get no call."""
    path = env.get(LINK_PLATFORM_CA_ENV, "").strip()
    if not path:
        log.warning(
            "%s is not set: https addresses inside the installation get no call",
            LINK_PLATFORM_CA_ENV,
        )
        return None
    try:
        # With a CA file the default context loads no other trust anchor.
        context = ssl.create_default_context(cafile=path)
    except (OSError, ssl.SSLError, ValueError) as exc:
        log.warning(
            "%s=%s holds no CA certificate (%s): https addresses inside the"
            " installation get no call",
            LINK_PLATFORM_CA_ENV,
            path,
            type(exc).__name__,
        )
        return None
    return context


def link_context(env: dict[str, str], declaration: dict[str, Any]) -> dict[str, str]:
    """The settings of the context assertion for the link bridge. Its audience
    is the one the approved declaration names, so nobody sets it a second time.
    A declaration without an audience gets no run token, and there is nothing
    to verify."""
    if env.get("FLOW_CONTEXT_MODE") == "off" or env.get("FLOW_CONTEXT_AUDIENCE"):
        return env
    audiences = {a["audience"] for a in declaration.get("actions", []) if a.get("audience")}
    if not audiences:
        return {**env, "FLOW_CONTEXT_MODE": "off"}
    if len(audiences) > 1:
        raise SystemExit(f"the declaration names several audiences: {', '.join(sorted(audiences))}")
    return {**env, "FLOW_CONTEXT_AUDIENCE": audiences.pop()}


def link_app(env: dict[str, str]) -> Any:
    """The link bridge of one add-on from its approved declaration."""
    addon = env["FLOW_LINK_ADDON"]
    approved = json.loads(Path(env["FLOW_LINK_DECLARATION"]).read_text("utf-8"))
    servers = dict(
        item.strip().split("=", 1)
        for item in env.get("FLOW_LINK_SERVERS", "").split(",")
        if "=" in item
    )
    verifier, mode = context_verifier(link_context(env, approved["declaration"]))
    redeem = None
    if "FLOW_INGRESS_URL" in env:
        redeem = SecretRedeemer(stream_client(env), link.provider_id(addon), _certificate_key(env))
    version = str(approved.get("version", "0.0.0"))
    manifest = link.manifest_of(addon, version, approved["declaration"])
    trust = platform_context(env)
    timeout = httpx.Timeout(60.0, connect=10.0)
    return link_bridge.create_app(
        addon,
        version,
        approved["declaration"],
        httpx.AsyncClient(timeout=timeout, follow_redirects=False),
        servers=servers,
        redeem=redeem,
        context=verifier,
        context_mode=mode,
        platform=None
        if trust is None
        else httpx.AsyncClient(verify=trust, timeout=timeout, follow_redirects=False),
        # The address of a catalog entry of the add-on is called direct, with the
        # platform CA and without the proxy of the environment: its service is
        # on a network of its own that only the bridge and that service share
        # (ADR 0198, amendment). Any other address keeps the client above.
        direct=None
        if trust is None
        else httpx.AsyncClient(
            verify=trust, timeout=timeout, follow_redirects=False, trust_env=False
        ),
        # The one service name of that add-on (FLOW_LINK_DIRECT_PEER): only a
        # catalog address with exactly this host is called direct.
        direct_peer=env.get(LINK_DIRECT_PEER_ENV, "").strip().lower(),
        artifacts=artifact_client(manifest["metadata"]["name"], env, manifest),
    )


# Pool of the answer waits of the webhook receiver (ADR 0121): one
# connection per wait it allows and a few for a new session; deliveries and
# leases keep the default pool of their own client.
WAITS_LIMITS = httpx.Limits(max_connections=webhook.WAITS_TOTAL + 4, max_keepalive_connections=20)


def stream_client(env: dict[str, str], limits: httpx.Limits | None = None) -> httpx.AsyncClient:
    """mTLS client of the stream bridge to flow-ingress; signs every body (SE-91)."""
    cert, key = Path(env["FLOW_PROVIDER_CERT"]), Path(env["FLOW_PROVIDER_KEY"])
    secret = Path(env["FLOW_SIGNING_SECRET"]).read_bytes().strip()
    return httpx.AsyncClient(
        base_url=env["FLOW_INGRESS_URL"],
        verify=client_context(cert, key, Path(env["FLOW_SERVICE_CA"])),
        auth=SigningAuth(secret=secret),
        limits=limits or httpx.Limits(max_connections=100, max_keepalive_connections=20),
    )


def provider_telemetry(env: dict[str, str]) -> Telemetry:
    """The telemetry of a hosted provider: the SDK's registry, served
    at ``/metrics`` (OP-27, OP-87). It sends no spans: the worker does
    (ADR 0240)."""
    quiet = {k: v for k, v in env.items() if k != ENV_ENDPOINT}
    return Telemetry.from_env(quiet, "flow-provider", TELEMETRY.registry)


async def serve_action(
    config: uvicorn.Config, telemetry: Telemetry
) -> None:  # pragma: no cover - process loop
    async with telemetry.running():
        await uvicorn.Server(config).serve()


def _certificate_key(env: dict[str, str]) -> ec.EllipticCurvePrivateKey:
    """Key of the provider certificate; it signs lease redemptions (ADR 0089)."""
    key = serialization.load_pem_private_key(
        Path(env["FLOW_PROVIDER_KEY"]).read_bytes(), password=None
    )
    if not isinstance(key, ec.EllipticCurvePrivateKey):
        raise SystemExit("the provider certificate key is no EC key")
    return key


def action_listener(env: dict[str, str], app: Any) -> uvicorn.Config:
    """The mTLS listener the workers call (provider certificate, worker CA)."""
    cert, key = Path(env["FLOW_PROVIDER_CERT"]), Path(env["FLOW_PROVIDER_KEY"])
    return uvicorn.Config(
        app,
        host=env.get("FLOW_LISTEN_HOST", "0.0.0.0"),  # noqa: S104 - provider network only
        port=int(env.get("FLOW_LISTEN_PORT", "8443")),
        http=MTLSProtocol,
        lifespan="off",
        log_level="warning",
        ssl_certfile=str(cert),
        ssl_context_factory=lambda _c, _d: server_context(cert, key, Path(env["FLOW_WORKER_CA"])),
        timeout_keep_alive=KEEP_ALIVE_SECONDS,
    )


def webhook_receiver(
    env: dict[str, str], client: FlowClient, http: httpx.AsyncClient
) -> webhook.WebhookReceiver:
    """The receiver with its secret source (lease redemption over the stream
    client's mTLS channel, ADR 0089) and the JWKS of ``oidc`` hooks, fetched
    only through ``HTTPS_PROXY`` (flow-egress)."""
    redeemer = SecretRedeemer(http, client.provider, _certificate_key(env))
    egress = httpx.AsyncClient(trust_env=True, follow_redirects=False)
    return webhook.WebhookReceiver(
        client,
        secrets=webhook.lease_secrets(redeemer),
        jwks=webhook_oidc.JwksCache(webhook_oidc.http_fetch(egress)),
    )


def webhook_servers(env: dict[str, str], runner: webhook.WebhookReceiver) -> list[uvicorn.Server]:
    """Plain listener behind the TLS proxy; with the mTLS settings a second
    listener that verifies client certificates for ``mtls`` hooks."""
    host = env.get("FLOW_LISTEN_HOST", "0.0.0.0")  # noqa: S104 - own network
    plain = uvicorn.Config(
        runner.app(),
        host=host,
        port=int(env.get("FLOW_WEBHOOK_PORT", "8080")),
        lifespan="off",
        log_level="warning",
        proxy_headers=False,
        timeout_keep_alive=KEEP_ALIVE_SECONDS,
    )
    servers = [uvicorn.Server(plain)]
    if env.get("FLOW_WEBHOOK_MTLS_PORT"):
        cert = Path(env["FLOW_WEBHOOK_TLS_CERT"])
        key = Path(env["FLOW_WEBHOOK_TLS_KEY"])
        client_ca = Path(env["FLOW_WEBHOOK_CLIENT_CA"])
        mtls = uvicorn.Config(
            runner.app(),
            host=host,
            port=int(env["FLOW_WEBHOOK_MTLS_PORT"]),
            http=MTLSProtocol,
            lifespan="off",
            log_level="warning",
            proxy_headers=False,
            ssl_certfile=str(cert),
            ssl_context_factory=lambda _c, _d: server_context(cert, key, client_ca),
            timeout_keep_alive=KEEP_ALIVE_SECONDS,
        )
        servers.append(uvicorn.Server(mtls))
    return servers


async def run_stream(env: dict[str, str]) -> None:  # pragma: no cover - process loop
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    loop.add_signal_handler(signal.SIGTERM, stop.set)
    loop.add_signal_handler(signal.SIGINT, stop.set)
    name = env.get("FLOW_PROVIDER", "schedule")
    telemetry = provider_telemetry(env)
    async with (
        stream_client(env) as http,
        stream_client(env, WAITS_LIMITS) as waits,
        telemetry.running(),
    ):
        client = FlowClient(
            http,
            name,
            env.get("FLOW_INSTANCE", socket.gethostname()),
            spec.manifest_digest(SHIPPED[name]),
            answers=waits if name == "webhook" else None,
        )
        runner: Any
        servers: list[uvicorn.Server] = []
        serving: list[asyncio.Task[None]] = []
        if name == "webhook":
            runner = webhook_receiver(env, client, http)
            servers = webhook_servers(env, runner)
            serving = [asyncio.create_task(s.serve()) for s in servers]
        elif name == "mqtt":
            runner = mqtt.MqttBridges(
                client, mqtt.lease_connector(SecretRedeemer(http, name, _certificate_key(env)))
            )
            # The listener of publish is built like any action's, with the
            # redeemer for a connection with credentials (ADR 0053).
            servers = [uvicorn.Server(action_listener(env, app_for(name, env)))]
            serving = [asyncio.create_task(s.serve()) for s in servers]
        else:
            runner = schedule.ScheduleRunner(client)
        while not stop.is_set():
            try:
                await runner.run(stop)
            except (httpx.HTTPError, OSError):
                # Flow not reachable yet or restarted: open a new session.
                await asyncio.sleep(2.0)
        for server in servers:
            server.should_exit = True
        for task in serving:
            await task


def main() -> None:  # pragma: no cover - process entry point
    env = dict(os.environ)
    security_profile.enforce(env)
    name = env.get("FLOW_PROVIDER", "files")
    if name in STREAM:
        asyncio.run(run_stream(env))
        return
    telemetry = provider_telemetry(env)
    asyncio.run(serve_action(action_listener(env, app_for(name, env)), telemetry))
