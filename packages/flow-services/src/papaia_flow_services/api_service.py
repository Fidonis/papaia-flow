"""``flow-api``: REST API and MCP surfaces in their own process (M2 WP3, ADR 0044).

The process reads with its own database role (``api_grants``: no state
transition, no token, secret or provider key material, SE-39 e) and sends
every change of runs, subscriptions and providers, and every activation, to
the leader of ``flow-control`` over mTLS with the service client certificate
``service/api`` (SE-39 a). It holds no leader lock: reads go on while no
leader is reachable, commands fail with ``FLOW-API-CONTROL-UNAVAILABLE``.

Environment: ``FLOW_DSN`` (role of ``flow-api``), ``FLOW_API_PORT``,
``FLOW_API_CERT``/``FLOW_API_KEY`` (server certificate of the listener),
optional ``FLOW_API_EDGE_PORT`` with ``FLOW_API_EDGE_CERT``/``_KEY`` (the way
in from the core's proxy, :mod:`papaia_flow_services.edge`),
``FLOW_CONTROL_URL``, ``FLOW_CLIENT_CERT``/``FLOW_CLIENT_KEY`` (service
client certificate), ``FLOW_SERVICE_CA`` (issuer of the certificate of
``flow-control``), ``FLOW_OIDC_ISSUER``, ``FLOW_OIDC_JWKS_URL``, optional
``FLOW_OIDC_AUDIENCE``, ``FLOW_ENVIRONMENT``, ``FLOW_BOOTSTRAP_ADMIN``
(:func:`first_administrator`),
``FLOW_DECISION_CLIENTS`` (the clients that decide approvals, from
``decision_clients`` of the bundle; default ``flow-console``) and the
suite-wide ``PAPAIA_DEPUTY_MAX_DAYS`` (longest deputy period, ADR 0126).
Without ``FLOW_OIDC_JWKS_URL`` the JWKS address comes from the discovery
document of the issuer (ADR 0109). With ``FLOW_CONSOLE_CLIENT_KEY`` the
process also signs persons in to the console and serves it (``console``,
ADR 0147); its settings are named there. With ``FLOW_DELEGATION_UPSTREAM``
the process passes the grant page and its callback to the holder of the
delegation key (:mod:`papaia_flow_services.delegation_forward`, ADR 0172).
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import re
from collections.abc import Callable, Mapping
from pathlib import Path

import asyncpg
import httpx
import uvicorn

from papaia_flow_access import delegation
from papaia_flow_contract import tracing
from papaia_flow_contract.admin import Catalog
from papaia_flow_contract.tls import client_context
from papaia_flow_engine import pool as engine_pool
from papaia_flow_engine.pg import PgExecutionLayer
from papaia_flow_interpreter.evaluator import Evaluator
from papaia_flow_interpreter.planner import Interpreter
from papaia_flow_release.environment import Environment
from papaia_flow_sdk.serving import KEEP_ALIVE_SECONDS
from papaia_flow_services import (
    connected_services,
    console,
    decision_clients,
    declared_accounts,
    delegation_forward,
    edge,
    evidence,
    platform_audit,
    responsibility,
    secret_files,
    security_profile,
    suite_pki,
    wiring,
    workflows,
)
from papaia_flow_services.access_store import AccessStore, AccessStoreError
from papaia_flow_services.api import FlowApi
from papaia_flow_services.api_store import (
    Deployments,
    Idempotency,
    check_installation,
    deployment_loader,
)
from papaia_flow_services.check_identity import accounts_of, owner_of
from papaia_flow_services.commands import ControlPort, RemoteControl
from papaia_flow_services.compliance_policy import codetermination_from
from papaia_flow_services.connections import ConnectionStore
from papaia_flow_services.control import load_environment
from papaia_flow_services.discovery import CONSOLE_NAMES, resolve_endpoints
from papaia_flow_services.emergency import support_max_class
from papaia_flow_services.health import (
    ProcessServer,
    ProcessState,
    database_probe,
    drain_delay,
    install_drain,
    security_txt,
)
from papaia_flow_services.limits import limits_from
from papaia_flow_services.observability import HttpTelemetry, Telemetry
from papaia_flow_services.oidc import PERSON_ID

log = logging.getLogger("papaia.flow.api")

# flow-api never writes with an epoch; reads of the execution layer need none.
NO_EPOCH = 0
SCHEMA_WAIT_S = 2.0


async def wait_for_schema(dsn: str, stop: asyncio.Event) -> bool:
    """flow-control migrates, provisions the role and records the environment
    of the installation; wait until it has."""
    while not stop.is_set():
        try:
            con = await engine_pool.connect(dsn)
        except (OSError, asyncpg.PostgresError) as exc:
            log.info("database not ready: %s", type(exc).__name__)
        else:
            try:
                if await con.fetchval(
                    "SELECT to_regclass('flow_api.installation') IS NOT NULL"
                ) and await con.fetchval("SELECT count(*) FROM flow_api.installation"):
                    return True
            finally:
                await con.close()
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(stop.wait(), SCHEMA_WAIT_S)
    return False


def _refusals(telemetry: Telemetry) -> Callable[[str], None]:
    """The counter of rate-limited calls by operation (ADR 0117)."""
    counter = telemetry.registry.counter(
        "flow_api_rate_limited_total", "Calls refused by the rate limit.", ["operation"]
    )
    return lambda operation: counter.inc(operation=operation)


def check_settings(env: Mapping[str, str]) -> None:
    """Settings that stop the start, checked before anything runs (ValueError).

    A deputy period out of bounds stops the start, never clamped (ADR 0126);
    so does a list of decision clients that does not fit (FL-16), a console
    setting that does not fit (ADR 0147), and a wrong way in from the proxy
    (ADR 0149). Endpoints the discovery document fills are checked once
    they are resolved.
    """
    delegation.max_days_from(env)
    decision_clients.from_env(env)
    console.config_from_env(env, resolved=False)
    # A wrong way in from the proxy stops the start as well, and so does a
    # wrong address of the grant page's holder.
    edge.listener_from(env)
    delegation_forward.upstream_from(env)


async def oidc_endpoints(env: Mapping[str, str], http: httpx.AsyncClient) -> dict[str, str]:
    """``env`` with the missing endpoints of the issuer from discovery; an
    explicit address wins (ADR 0109). The console's sign-in also needs the
    token, authorization and logout endpoints (FL-12)."""
    wanted = CONSOLE_NAMES if env.get("FLOW_CONSOLE_CLIENT_KEY") else ("FLOW_OIDC_JWKS_URL",)
    return await resolve_endpoints(env, http, wanted)


def installation_environment(env: dict[str, str]) -> Environment:
    """The environment of the installation file with the answers of this
    installation; the approved connections are merged per request."""
    # Standalone the check refuses a language-model step while no model
    # gateway is entered (FLO-24-A2); without token exchange it refuses a
    # step as the person against an OIDC resource (FLO-18-A3). With the
    # delegation key at flow-control a person run may wait (FLO-20).
    return wiring.with_evaluation_gate(
        env,
        wiring.with_model_tools(
            env,
            wiring.with_delegation(
                env,
                wiring.with_identity_limits(
                    env,
                    connected_services.environment_for(
                        load_environment(env.get("FLOW_ENVIRONMENT")),
                        env,
                        stack=platform_audit.stack_mode(env),
                    ),
                ),
            ),
        ),
    )


def build_api(  # noqa: PLR0913 - the parts the process hands over
    env: dict[str, str],
    pool: asyncpg.Pool,
    control: ControlPort,
    *,
    jwks_http: httpx.AsyncClient,
    evaluator: Evaluator,
    refused: Callable[[str], None],
) -> FlowApi:
    """flow-api as the process runs it: the only place it is put together."""
    environment = installation_environment(env)
    interpreter = Interpreter(
        evaluator, env=environment.values, validation=workflows.checks(environment)
    )
    interpreter.loader = deployment_loader(Deployments(pool), interpreter)
    return FlowApi(
        PgExecutionLayer(pool, NO_EPOCH),
        interpreter,
        Catalog(pool),
        Deployments(pool),
        Idempotency(pool),
        wiring.verifier(env, jwks_http),
        AccessStore(
            pool,
            deputy_max_days=delegation.max_days_from(env),
            check_accounts=accounts_of(env),
            check_owner=owner_of(env),
        ),
        control,
        environment=environment,
        support_max_class=support_max_class(
            env.get("FLOW_SUPPORT_MAX_CLASS"), env.get("FLOW_SUPPORT_DECISION")
        ),
        codetermination=codetermination_from(env),
        limits=limits_from(env, pool, refused),
        core_preference=bool(env.get("FLOW_PREFS_URL", "").strip()),
        service_urls=connected_services.addresses(env, stack=platform_audit.stack_mode(env)),
        service_reach=connected_services.reach_for(env),
        own_urls=wiring.installation_urls(env),
        build_ceilings=responsibility.ceilings_from(env.get(responsibility.SETTING)),
        decision_clients=decision_clients.from_env(env),
        declared_accounts=declared_accounts.from_env(env),
        evidence_retention=evidence.retention_from(env),
        collector=bool(env.get(tracing.ENV_ENDPOINT, "").strip()),
        # The approved connections join the environment of every request, as
        # at flow-control (ADR 0052). flow-api only reads them: the protected
        # hosts are checked by flow-control, which writes versions.
        connections=ConnectionStore(pool),
    )


class WiringError(RuntimeError):
    """flow-api is put together wrongly; the process does not start."""


async def require_connections(pool: asyncpg.Pool, api: FlowApi) -> None:
    """Refuse the start while the connection tables exist and the API has no
    store: every approved connection would be unknown to its releases."""
    if api.connections is not None:
        return
    if await pool.fetchval("SELECT to_regclass('flow_api.connections') IS NOT NULL"):
        raise WiringError(
            "flow-api has no connection store although flow_api.connections exists;"
            " approved connections would be unknown to releases (ADR 0052)"
        )


# The person id of the suite is the Keycloak user id (ADR 0069); the install
# prompt of the add-on checks the same pattern.
_KEYCLOAK_USER_ID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
# What an install without questions leaves in the settings.
_PLACEHOLDER = "CHANGE_ME"


def first_administrator(env: Mapping[str, str]) -> str:
    """The person id of ``FLOW_BOOTSTRAP_ADMIN``; empty without a bootstrap.

    The bootstrap happens once and binds the owner of ``/``, so a value that is
    no person id would leave Flow without anybody who can administer it: it
    refuses the start. With the claim ``person_id`` of the suite an id is a
    Keycloak user id. An issuer of its own whose claim is named in
    ``FLOW_OIDC_PERSON_CLAIM`` (standalone edition, ADR 0140) sets the form of
    its ids; there every id a token may carry counts, the placeholder of the
    settings never.
    """
    person = env.get("FLOW_BOOTSTRAP_ADMIN", "")
    if not person:
        return ""
    own_claim = bool(env.get("FLOW_OIDC_PERSON_CLAIM"))
    pattern = PERSON_ID if own_claim else _KEYCLOAK_USER_ID
    if person.startswith(_PLACEHOLDER) or not pattern.fullmatch(person):
        expected = (
            "the id of a person as the claim of FLOW_OIDC_PERSON_CLAIM names it"
            if own_claim
            else "the Keycloak user id of a person (lower case, 8-4-4-4-12 hexadecimal digits)"
        )
        raise WiringError(
            f"FLOW_BOOTSTRAP_ADMIN is not {expected}; set the id of the first"
            " administrator or leave the setting empty"
        )
    return person


async def serve(env: dict[str, str]) -> None:  # pragma: no cover - process entry point
    administrator = first_administrator(env)
    stop = asyncio.Event()
    # On SIGTERM not ready first, then drain (ADR 0110).
    state = ProcessState()
    drain = install_drain(state, stop, drain_delay(env))
    # New files of the suite PKI: drain and restart with them (ADR 0128).
    pki_watch = suite_pki.start_watch(env, drain)  # noqa: F841 - runs with the loop
    async with httpx.AsyncClient() as discovery_http:
        env = await oidc_endpoints(env, discovery_http)
    dsn = env["FLOW_DSN"]
    if not await wait_for_schema(dsn, stop):
        return
    pool = await engine_pool.create_pool(dsn, min_size=1, max_size=10)
    telemetry = Telemetry.from_env(env, "flow-api")
    evaluator = Evaluator()
    environment = installation_environment(env)
    # A database of another environment is refused (AR-36, ADR 0049).
    await check_installation(pool, environment.name)
    control_http = httpx.AsyncClient(
        verify=client_context(
            Path(env["FLOW_CLIENT_CERT"]),
            Path(env["FLOW_CLIENT_KEY"]),
            Path(env["FLOW_SERVICE_CA"]),
        )
    )
    jwks_http = httpx.AsyncClient(timeout=10.0)
    try:
        api = build_api(
            env,
            pool,
            RemoteControl(control_http, env["FLOW_CONTROL_URL"]),
            jwks_http=jwks_http,
            evaluator=evaluator,
            refused=_refusals(telemetry),
        )
        await require_connections(pool, api)
        if administrator:
            # First administrator: owner of the root in every environment,
            # only while no binding exists (ADR 0042).
            try:
                await api.access.bootstrap(administrator, actor="bootstrap")
                log.info("bootstrap binding for the first administrator created")
            except AccessStoreError:
                pass
        security_file = env.get("FLOW_SECURITY_TXT")
        operator_security = security_txt(Path(security_file)) if security_file else None
        served: delegation_forward.App = console.in_front_of(
            api.app(
                {"database": database_probe(pool)},
                security=operator_security,
                state=state,
            ),
            env,
            jwks_http,
            pool,
            # flow-control redeems and holds the token of a test run (ADR 0179).
            control=api.control,
            # Check persons of the smoke test sign in without a flow role.
            checks=api.access.is_check_identity,
            accounts=api.access.user_name,
        )
        upstream = delegation_forward.upstream_from(env)
        if upstream is not None:
            # The grant page lives at the holder of the delegation key; only
            # its two paths go there, in front of the console (ADR 0172).
            served = delegation_forward.DelegationForward(served, upstream, control_http)
        app = HttpTelemetry(served, telemetry)
        host = env.get("FLOW_LISTEN_HOST", "0.0.0.0")  # noqa: S104 - see compose
        servers = [
            ProcessServer(
                uvicorn.Config(
                    app,
                    host=host,
                    port=int(env["FLOW_API_PORT"]),
                    lifespan="off",
                    log_level="warning",
                    ssl_certfile=env["FLOW_API_CERT"],
                    ssl_keyfile=env["FLOW_API_KEY"],
                    timeout_keep_alive=KEEP_ALIVE_SECONDS,
                )
            )
        ]
        listener = edge.listener_from(env)
        if listener is not None:
            # The way in from the core's proxy: the same application behind
            # the edge filter (generation-12 ingress), with the console's
            # paths once the console is on (ADR 0147).
            servers.append(
                ProcessServer(
                    uvicorn.Config(
                        edge.EdgeFilter(
                            app, console=edge.console_on(env), delegation=upstream is not None
                        ),
                        host=host,
                        port=listener.port,
                        lifespan="off",
                        log_level="warning",
                        ssl_certfile=listener.cert,
                        ssl_keyfile=listener.key,
                        timeout_keep_alive=KEEP_ALIVE_SECONDS,
                    )
                )
            )
        async with telemetry.running():
            serving = [asyncio.create_task(server.serve()) for server in servers]
            stopping = asyncio.create_task(stop.wait())
            await asyncio.wait({*serving, stopping}, return_when=asyncio.FIRST_COMPLETED)
            for server in servers:
                server.should_exit = True
            await asyncio.gather(*serving)
            stopping.cancel()
    finally:
        await control_http.aclose()
        await jwks_http.aclose()
        await pool.close()
        evaluator.close()


def main() -> None:  # pragma: no cover - process entry point
    logging.basicConfig(level=logging.INFO, format='{"level":"%(levelname)s","msg":"%(message)s"}')
    secret_files.start("flow-api")
    security_profile.enforce(os.environ)
    tls = suite_pki.from_env(os.environ)
    if tls is not None:
        # verify-full towards the database with the CA of the suite PKI (ADR 0128).
        tls.require("ca.crt")
    try:
        check_settings(os.environ)
    except ValueError as exc:
        raise SystemExit(f"flow-api: {exc}") from exc
    try:
        asyncio.run(serve(dict(os.environ)))
    except WiringError as exc:
        raise SystemExit(f"flow-api: {exc}") from exc
