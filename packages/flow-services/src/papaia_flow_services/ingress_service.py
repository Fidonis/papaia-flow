"""``flow-ingress``: the Flow side of the provider contract (SE-91, OP-07; ADR 0034).

Served only over mTLS with provider certificates of the Flow CA; every
request with a body is signed (Standard Webhooks profile). The database
connection uses the ingress role (``roles.ingress_grants``). Shared signing
secrets (``v1``) are files ``<provider>.secret`` in the secrets directory,
never in the database.

Secret redemptions of providers (ADR 0053) are relayed to flow-control
(``FLOW_CONTROL_URL``) with the service client certificate ``service/ingress``
(``FLOW_CLIENT_CERT``/``FLOW_CLIENT_KEY``, server checked against
``FLOW_SERVICE_CA``). The answer is sealed to the provider; nothing is kept.

With ``FLOW_LINK_PORT`` a second listener takes the events of add-ons
(``POST /links/{add-on}/events/{event}``, ADR 0115): plain HTTP on the
platform network behind the TLS proxy, every body signed with the signing
secret of the link, no client certificate. The secrets are asked from
flow-control over the same service channel and kept in memory only.

The platform core renders the address of that listener for the add-ons that
send events (ADR 0204): ``http://flow-link-in:8446`` in ``standard`` and
``https`` under a name of the certificate of ``flow-link-in`` under
``kritis`` only. ``flow-link-in`` forwards bytes and holds no key, so the
listener serves with that certificate (``FLOW_LINK_CERT``/``FLOW_LINK_KEY``,
directory ``FLOW_LINK_TLS_DIR``) under ``kritis`` and plain HTTP otherwise,
also with the certificate handed over (:func:`link_tls`).

Deliveries are shed with ``429`` while the event queue is too deep or too
old (:mod:`papaia_flow_contract.load_shed`, ADR 0110).

Receivers of webhooks wait at ``GET /provider/v1/answers`` for the answer of
a run (ADR 0121): at most ``FLOW_ANSWER_TIMEOUT_MAX_S`` (GW-05: 10 s, up to
30 s; kritis 10 s), ``FLOW_ANSWER_WAITS_PER_TRIGGER`` callers per
subscription and ``FLOW_ANSWER_WAITS_MAX`` per process.
"""

from __future__ import annotations

import asyncio
import logging
import os
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx
import uvicorn

from papaia_flow_contract.answers import AnswerWaits
from papaia_flow_contract.app import Security, create_secured_app
from papaia_flow_contract.ingress import PgIngress
from papaia_flow_contract.load_shed import LoadGate, Thresholds, pg_sample
from papaia_flow_contract.tls import MTLSProtocol, Revocations, client_context, server_context
from papaia_flow_engine import pool as engine_pool
from papaia_flow_interpreter.evaluator import Evaluator
from papaia_flow_sdk.serving import KEEP_ALIVE_SECONDS
from papaia_flow_services import secret_files, security_profile, suite_pki
from papaia_flow_services.health import (
    ProcessServer,
    ProcessState,
    database_probe,
    drain_delay,
    install_drain,
    probes_running,
)
from papaia_flow_services.link_receiver import LinkReceiver, SecretRelay
from papaia_flow_services.observability import HttpTelemetry, Telemetry


def secrets_from(directory: Path | None) -> Callable[[str], Iterable[bytes]]:
    """Shared ``v1`` secrets per provider from ``<provider>.secret`` files."""

    def of(provider: str) -> Iterable[bytes]:
        if directory is None:
            return ()
        path = directory / f"{provider}.secret"
        if not provider.replace("_", "").isalnum() or not path.is_file():
            return ()
        return (path.read_bytes().strip(),)

    return of


REDEMPTION_PATH = "/control/v1/secret-redemptions"
RELAY_TIMEOUT_S = 10.0


@dataclass
class ControlRelay:
    """Relays a redemption to flow-control; passes status and answer through."""

    http: httpx.AsyncClient
    base_url: str

    async def __call__(self, certificate: str, request: Any) -> tuple[int, Any]:
        try:
            resp = await self.http.post(
                self.base_url.rstrip("/") + REDEMPTION_PATH,
                json={"certificate": certificate, "request": request},
                timeout=RELAY_TIMEOUT_S,
            )
            answer = resp.json()
        except (httpx.HTTPError, ValueError):
            return 503, {"reason": "control_unavailable"}
        if resp.status_code in (200, 400, 403) and isinstance(answer, dict):  # noqa: PLR2004
            return resp.status_code, answer
        return 503, {"reason": "control_unavailable"}


def control_relay(env: dict[str, str]) -> ControlRelay | None:
    """The relay when the service client certificate is configured."""
    if "FLOW_CONTROL_URL" not in env:
        return None
    ctx = client_context(
        Path(env["FLOW_CLIENT_CERT"]), Path(env["FLOW_CLIENT_KEY"]), Path(env["FLOW_SERVICE_CA"])
    )
    return ControlRelay(httpx.AsyncClient(verify=ctx), env["FLOW_CONTROL_URL"])


LINK_TLS_DIR = "FLOW_LINK_TLS_DIR"


def link_tls(env: Mapping[str, str]) -> tuple[str | None, str | None]:
    """Certificate and key of the listener for events of add-ons: only under
    ``kritis``, where the core names it with ``https``; in ``standard`` it
    names it with ``http``. Set together or not at all; a wrong setting stops
    the start (ValueError)."""
    cert = env.get("FLOW_LINK_CERT", "").strip() or None
    key = env.get("FLOW_LINK_KEY", "").strip() or None
    if (cert is None) != (key is None):
        raise ValueError("FLOW_LINK_CERT and FLOW_LINK_KEY are set together or not at all")
    try:
        profile = security_profile.profile_of(env)
    except security_profile.ProfileError as exc:
        raise ValueError(str(exc)) from exc
    if profile != security_profile.KRITIS:
        return None, None
    return cert, key


def require_link_tls(env: Mapping[str, str]) -> None:
    """Refuse the start under ``kritis`` while the certificate or key of the
    listener is not readable (fail closed, ADR 0128)."""
    cert, key = link_tls(env)
    if cert is None or key is None:
        return
    directory = env.get(LINK_TLS_DIR, "").strip()
    tls = suite_pki.ServiceTls(Path(directory) if directory else Path(cert).parent)
    tls.require("tls.crt", "tls.key")


def link_listener(
    env: dict[str, str], pool: Any, ingress: PgIngress
) -> tuple[LinkReceiver, uvicorn.Config] | None:
    """The receiver for events of add-ons and its listener; None when it is
    not configured or flow-control cannot be asked for the signing secrets."""
    relay = control_relay(env)
    if "FLOW_LINK_PORT" not in env or relay is None:
        return None
    secrets = SecretRelay(relay.http, relay.base_url)
    receiver = LinkReceiver(pool, ingress, Evaluator(), secrets, forget=secrets.forget)
    cert, key = link_tls(env)
    config = uvicorn.Config(
        receiver.app(),
        host=env.get("FLOW_LISTEN_HOST", "0.0.0.0"),  # noqa: S104 - container network only
        port=int(env["FLOW_LINK_PORT"]),
        lifespan="off",
        log_level="warning",
        ssl_certfile=cert,
        ssl_keyfile=key,
        timeout_keep_alive=KEEP_ALIVE_SECONDS,
    )
    return receiver, config


async def serve(env: dict[str, str]) -> None:  # pragma: no cover - process entry point
    stop = asyncio.Event()
    pool = await engine_pool.create_pool(env["FLOW_DSN"], min_size=2, max_size=10)
    key_file = Path(env["FLOW_ARTIFACT_KEY"])
    ingress = PgIngress(pool, key_file.read_bytes())  # noqa: ASYNC240 - once at start
    secrets_dir = Path(env["FLOW_SIGNING_SECRETS"]) if "FLOW_SIGNING_SECRETS" in env else None
    security = Security(
        Revocations(Path(env["FLOW_REVOCATIONS"]) if "FLOW_REVOCATIONS" in env else None),
        secrets_of=secrets_from(secrets_dir),
    )
    cert, key = Path(env["FLOW_INGRESS_CERT"]), Path(env["FLOW_INGRESS_KEY"])
    telemetry = Telemetry.from_env(env, "flow-ingress")
    # Deliveries are shed with 429 while the event queue is too deep or old (ADR 0110).
    gate = LoadGate(pg_sample(pool), Thresholds.from_env(env))
    # Webhook callers wait here for the answer of their run, bounded (ADR 0121).
    answers = AnswerWaits.from_env(pool, env, registry=telemetry.registry)
    app = create_secured_app(
        ingress,
        security,
        relay=control_relay(env),
        registry=telemetry.registry,
        gate=gate,
        answers=answers,
    )
    config = uvicorn.Config(
        HttpTelemetry(app, telemetry),
        host=env.get("FLOW_LISTEN_HOST", "0.0.0.0"),  # noqa: S104 - container network only
        port=int(env.get("FLOW_LISTEN_PORT", "8443")),
        http=MTLSProtocol,
        lifespan="off",
        log_level="warning",
        ssl_certfile=str(cert),
        ssl_context_factory=lambda _c, _d: server_context(cert, key, Path(env["FLOW_PROVIDER_CA"])),
        timeout_keep_alive=KEEP_ALIVE_SECONDS,
    )
    server = ProcessServer(config)
    # Ready while the database answers, whatever flow-control does; on SIGTERM
    # not ready first, then drain (ADR 0110).
    state = ProcessState()
    drain = install_drain(state, stop, drain_delay(env))
    # New files of the suite PKI: drain and restart with them (ADR 0128).
    pki_watch = suite_pki.start_watch(env, drain)  # noqa: F841 - runs with the loop
    # And of the certificate of the listener for events of add-ons (ADR 0204).
    link_watch = (  # noqa: F841 - runs with the loop
        suite_pki.start_watch({suite_pki.ENV: env.get(LINK_TLS_DIR, "")}, drain)
        if link_tls(env)[0] is not None
        else None
    )
    async with telemetry.running(), probes_running(env, {"database": database_probe(pool)}, state):
        serving = asyncio.create_task(server.serve())
        links = link_listener(env, pool, ingress)
        side: list[asyncio.Task[Any]] = []
        if links is not None:
            link_server = ProcessServer(links[1])
            side = [
                asyncio.create_task(link_server.serve()),
                asyncio.create_task(links[0].replay_forever(stop)),
            ]
        await stop.wait()
        server.should_exit = True
        if links is not None:
            link_server.should_exit = True
        await asyncio.gather(serving, *side)
    await pool.close()


def main() -> None:  # pragma: no cover - process entry point
    logging.basicConfig(level=logging.INFO, format='{"level":"%(levelname)s","msg":"%(message)s"}')
    secret_files.start("flow-ingress")
    security_profile.enforce(os.environ)
    tls = suite_pki.from_env(os.environ)
    if tls is not None:
        # verify-full towards the database with the CA of the suite PKI (ADR 0128).
        tls.require("ca.crt")
    require_link_tls(os.environ)
    asyncio.run(serve(dict(os.environ)))
