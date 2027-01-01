"""Composition root: which adapter each process gets from its settings
(ADR 0109).

The processes (``flow-control``, ``flow-api``, ``flow-worker``) take their
adapters from here and hold no construction logic of their own. Every
default reproduces the add-on (``deploy/papaia-addon/``):
``deploy/tests/test_wiring_addon.py`` hands the add-on's environment to these
functions and checks the classes they build.

Ports with more than one adapter are selected by kind
(:mod:`papaia_flow_services.adapters`): ``FLOW_STEP_TOKENS``,
``FLOW_DIRECTORY_READER`` and ``FLOW_SECRET_STORE``. Unset, each is the
adapter of the platform.
"""

from __future__ import annotations

import dataclasses
import functools
import logging
import re
import ssl
from collections.abc import Awaitable, Callable, Mapping
from pathlib import Path
from typing import TYPE_CHECKING
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

import asyncpg
import httpx
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec

from papaia_flow_contract.context import ContextAssertions
from papaia_flow_engine.interface import ExecutionLayer
from papaia_flow_release.environment import Environment
from papaia_flow_services import (
    adapters,
    core_prefs,
    delegation_forward,
    names,
    platform_audit,
    platform_catalog,
    run_delegation,
)
from papaia_flow_services.adapters import AdapterError
from papaia_flow_services.approvals import DEFAULT_ZONE
from papaia_flow_services.broker import SubjectVault
from papaia_flow_services.check_identity import accounts_of
from papaia_flow_services.delegation_page import DelegationPage, GrantState
from papaia_flow_services.directory import (
    SYNC_DEFAULT_S,
    Directory,
    DirectorySource,
    KeycloakDirectory,
    source_of,
    sync_interval,
)
from papaia_flow_services.exchange import (
    IdentityKey,
    KeycloakExchange,
    StepAuth,
    StepTokenSource,
    TrialRedeemer,
    load_identity_keys,
    parse_resources,
    public_thumbprint,
)
from papaia_flow_services.language_model import Complete, Gateway, standin_complete
from papaia_flow_services.notifications import LOCALES, RUN_CAP, Notifications, mail_message
from papaia_flow_services.oidc import ClaimMapping, Jwks, OidcVerifier
from papaia_flow_services.run_delegation import (
    CodeRedeemer,
    DelegationVault,
    Renewer,
    RunDelegations,
)
from papaia_flow_services.secret_store import (
    BuiltinSecrets,
    Keyring,
    ListedSecrets,
    RegistryLink,
    RegistrySecrets,
    ServiceToken,
)
from papaia_flow_services.trial_sign_in import TrialCustody

if TYPE_CHECKING:
    from papaia_flow_services.worker import LocalExecutor

log = logging.getLogger(__name__)

HTTP_TIMEOUT_S = 10.0


def _read(path: str) -> bytes:
    return Path(path).read_bytes()


def ec_key(path: str) -> ec.EllipticCurvePrivateKey:
    key = serialization.load_pem_private_key(_read(path), None)
    if not isinstance(key, ec.EllipticCurvePrivateKey):
        raise ValueError(f"{path}: expected an EC private key")
    return key


# -- identity provider ------------------------------------------------------------------


def verifier(env: dict[str, str], http: httpx.AsyncClient) -> OidcVerifier:
    """Bearer tokens of the issuer (ADR 0039), claims through the mapping. A
    token for the audience of flow.use or flow.me passes too; flow-api takes
    it on that surface only (ADR 0183), and a run it starts there hands it to
    the subject vault of flow-control, which verifies it the same way."""
    return OidcVerifier(
        env["FLOW_OIDC_ISSUER"],
        env.get("FLOW_OIDC_AUDIENCE", names.API),
        Jwks(env["FLOW_OIDC_JWKS_URL"], http),
        mapping=ClaimMapping.from_env(env),
        surfaces=names.SURFACE_AUDIENCES,
    )


def identity_keys(env: dict[str, str]) -> dict[str, IdentityKey]:
    """Own IdP keys of the service identities (ADR 0057); none without
    ``FLOW_IDP_IDENTITY_KEYS``, and then no service identity gets a token."""
    directory = env.get("FLOW_IDP_IDENTITY_KEYS")
    if not directory:
        return {}
    found = load_identity_keys(Path(directory))
    flow_key = public_thumbprint(ec_key(env["FLOW_IDP_CLIENT_KEY"]))
    for identity, own in found.items():
        if public_thumbprint(own.key) == flow_key:
            raise ValueError(f"service identity {identity} shares the key of the Flow client")
    return found


def keycloak_step_tokens(env: dict[str, str]) -> KeycloakExchange | None:
    """The token exchange of the IdP (ADR 0056, ADR 0129): needs the token
    endpoint, the issuer with its JWKS and the client key of ``flow-engine``
    (``private_key_jwt``); None while a part is missing (fail closed).

    The exchanging client is never the audience of the Flow API: a client
    that is both could exchange every token another module exchanged for
    Flow (separation rule, ISB-P01, MN-07). Of Flow's clients only
    ``flow-engine`` exchanges for the steps: ``flow-console`` exchanges its
    own tokens to the task sources only, ``flow-cli`` never (RE-01, RE-97)."""
    needed = ("FLOW_IDP_TOKEN_URL", "FLOW_IDP_CLIENT_KEY", "FLOW_OIDC_ISSUER", "FLOW_OIDC_JWKS_URL")
    if not all(name in env for name in needed):
        return None
    client_id = env.get("FLOW_IDP_CLIENT_ID", names.ENGINE)
    audience = env.get("FLOW_OIDC_AUDIENCE", names.API)
    if client_id in {audience, names.API}:
        raise ValueError(
            f"FLOW_IDP_CLIENT_ID {client_id} is the audience of the Flow API"
            " (separation rule ISB-P01)"
        )
    if client_id in names.CLIENTS and client_id != names.ENGINE:
        raise ValueError(
            f"FLOW_IDP_CLIENT_ID {client_id}: only {names.ENGINE} exchanges for the steps"
            " (separation rule ISB-P01, RE-01)"
        )
    http = httpx.AsyncClient(timeout=HTTP_TIMEOUT_S)
    return KeycloakExchange(
        token_url=env["FLOW_IDP_TOKEN_URL"],
        issuer=env["FLOW_OIDC_ISSUER"],
        client_id=client_id,
        client_key=ec_key(env["FLOW_IDP_CLIENT_KEY"]),
        kid=env.get("FLOW_IDP_CLIENT_KID", "flow-idp-1"),
        api_audience=audience,
        keys=Jwks(env["FLOW_OIDC_JWKS_URL"], http),
        http=http,
        identity_keys=identity_keys(env),
        mapping=ClaimMapping.from_env(env),
        platform_scopes=platform_audit.stack_mode(env),
    )


def step_tokens(env: dict[str, str]) -> StepTokenSource | None:
    """The source of per-step tokens of kind ``FLOW_STEP_TOKENS``; None
    leaves OIDC resources without calls (fail closed)."""
    kind = adapters.kind_of(env, "step_tokens")
    factory = adapters.load("step_tokens", kind, {"keycloak": keycloak_step_tokens})
    source = factory(env)
    if source is not None and not isinstance(source, StepTokenSource):
        raise AdapterError(f"step_tokens {kind!r} is not a StepTokenSource")
    return source


def run_delegations(env: dict[str, str], pool: asyncpg.Pool) -> RunDelegations | None:
    """Delegations ``flow.run`` (FL-15, ADR 0137) when the delegation key is
    mounted (``FLOW_DELEGATION_KEY_FILE``, only in the holder of the
    delegations). Unset: person runs keep the custody of ADR 0055."""
    path = env.get(run_delegation.KEY_ENV, "").strip()
    if not path:
        return None
    return RunDelegations(
        pool, run_delegation.Sealer.from_file(Path(path)), run_delegation.Limits.of(env)
    )


def delegation_vault(
    delegations: RunDelegations | None, auth: StepAuth, layer: ExecutionLayer
) -> DelegationVault | None:
    """The subject source of person steps from the delegation; it needs the
    renewal of the IdP adapter (:class:`KeycloakExchange`)."""
    if delegations is None:
        return None
    renewer: object = auth.exchange
    if not isinstance(renewer, Renewer):
        raise AdapterError("delegations need step tokens that renew (FLOW_STEP_TOKENS)")
    return DelegationVault(delegations, renewer, layer)


DELEGATION_PORT_ENV = "FLOW_DELEGATION_PORT"
AUTHORIZE_ENV = "FLOW_DELEGATION_AUTHORIZE_URL"


def delegation_page(
    env: Mapping[str, str], delegations: RunDelegations | None, idp: object
) -> DelegationPage | None:
    """The grant page ``flow:delegation`` and its callback (FL-15, FL-22,
    ADR 0139), served by the holder of the delegation key on
    ``FLOW_DELEGATION_PORT``; the ingress routes only ``/delegation`` and
    ``/auth/delegation/callback`` there. ``FLOW_PUBLIC_URL`` is the address
    of Flow persons see; the authorization endpoint is
    ``FLOW_DELEGATION_AUTHORIZE_URL``, by default the one of the platform's
    Keycloak under ``FLOW_OIDC_ISSUER``. Return targets resolve through the
    platform catalog (``FLOW_PLATFORM_CATALOG``); without it every
    ``return_to`` is discarded."""
    if not env.get(DELEGATION_PORT_ENV, "").strip():
        return None
    if delegations is None or delegations.sealer is None:
        raise ValueError(
            f"{DELEGATION_PORT_ENV} needs the delegation key ({run_delegation.KEY_ENV})"
        )
    if not isinstance(idp, CodeRedeemer):
        raise AdapterError("the grant page needs the code redemption of the IdP adapter")
    public = env.get("FLOW_PUBLIC_URL", "").strip()
    issuer = env.get("FLOW_OIDC_ISSUER", "").strip().rstrip("/")
    authorize = env.get(AUTHORIZE_ENV, "").strip() or (
        f"{issuer}/protocol/openid-connect/auth" if issuer else ""
    )
    if not public or not authorize:
        raise ValueError(f"the grant page needs FLOW_PUBLIC_URL and {AUTHORIZE_ENV}")
    offers = platform_catalog.from_env(env)
    return DelegationPage(
        public_url=public,
        authorize_url=authorize,
        delegations=delegations,
        idp=idp,
        states=GrantState.of(delegations.sealer.key),
        catalog=(lambda: None) if offers is None else offers.reader.refresh,
        zone=ZoneInfo(env.get("FLOW_TIMEZONE", "") or DEFAULT_ZONE),
    )


def trial_custody(source: StepTokenSource | None) -> TrialCustody | None:
    """The custody of test-run tokens (ADR 0179) when the step tokens come
    from an IdP adapter that redeems the silent sign-in
    (:class:`KeycloakExchange`); None otherwise, and no test run gets a token."""
    found: object = source
    if isinstance(found, TrialRedeemer):
        return TrialCustody(found)
    return None


def run_token_targets(env: Mapping[str, str]) -> Mapping[str, str]:
    """The providers that get run tokens, with their audience (ADR 0056,
    ADR 0196): the links whose catalog entry names the exchanging client
    (``FLOW_IDP_CLIENT_ID``, ``flow-engine`` by default) among its approved
    callers, and over them ``FLOW_OIDC_RESOURCES`` as explicit override.
    Without a catalog, or with ``FLOW_OIDC_TOKEN_EXCHANGE=off`` (ADR 0140),
    only the setting counts."""
    configured = parse_resources(env.get("FLOW_OIDC_RESOURCES", ""))
    if (env.get(TOKEN_EXCHANGE_ENV, "").strip() or "on") != "on":
        return configured
    source = platform_catalog.from_env(env)
    if source is None:
        return configured
    # The same client the IdP adapter exchanges with (keycloak_step_tokens).
    client = env.get("FLOW_IDP_CLIENT_ID", names.ENGINE)
    return platform_catalog.RunTokenTargets(configured, source, client)


def service_targets(env: Mapping[str, str]) -> platform_catalog.ServiceTargets | None:
    """The entries of the platform catalog that offer service identities only
    (ADR 0239): their REST operations get a token of the run's own service
    account when the entry admits it. None without a catalog or with
    ``FLOW_OIDC_TOKEN_EXCHANGE=off`` (no token exchange, no client credentials
    of a run either)."""
    if (env.get(TOKEN_EXCHANGE_ENV, "").strip() or "on") != "on":
        return None
    source = platform_catalog.from_env(env)
    return None if source is None else platform_catalog.ServiceTargets(source)


def step_auth(env: dict[str, str], vault: SubjectVault | None) -> StepAuth:
    """Per-step tokens and context assertions (ADR 0056).

    :func:`run_token_targets` names the providers that are OIDC resources;
    the assertion needs its P-256 key and issuer. A part that is not
    configured leaves those providers without calls (fail closed)."""
    resources = run_token_targets(env)
    assertions = None
    if "FLOW_CONTEXT_KEY" in env and "FLOW_CONTEXT_ISSUER" in env:
        assertions = ContextAssertions(
            ec_key(env["FLOW_CONTEXT_KEY"]),
            env.get("FLOW_CONTEXT_KID", "flow-context-1"),
            env["FLOW_CONTEXT_ISSUER"],
            env.get("FLOW_TENANT", "default"),
        )
    return StepAuth(
        resources, step_tokens(env), assertions, vault, service_targets=service_targets(env)
    )


TOKEN_EXCHANGE_ENV = "FLOW_OIDC_TOKEN_EXCHANGE"  # noqa: S105 - the name of a setting


def with_identity_limits(env: Mapping[str, str], environment: Environment) -> Environment:
    """``environment`` with what the identity provider of the installation
    cannot do (ADR 0140). ``FLOW_OIDC_TOKEN_EXCHANGE=off`` says it exchanges
    no token (RFC 8693): every OIDC resource (``FLOW_OIDC_RESOURCES``) is then
    closed for steps as the person and the plan refuses them (FLO-18-A3).
    Unset or ``on`` changes nothing; any other value refuses the start."""
    value = env.get(TOKEN_EXCHANGE_ENV, "").strip() or "on"
    if value not in ("on", "off"):
        raise ValueError(f"{TOKEN_EXCHANGE_ENV} must be on or off")
    if value == "on":
        return environment
    closed = frozenset(parse_resources(env.get("FLOW_OIDC_RESOURCES", "")))
    return dataclasses.replace(environment, person_token_closed=closed)


DELEGATION_UPSTREAM_ENV = delegation_forward.UPSTREAM_ENV
MODEL_TOOLS_WRITE_ENV = "FLOW_MODEL_TOOLS_WRITE"
EVALUATION_GATE_ENV = "FLOW_EVALUATION_GATE"


def with_model_tools(env: Mapping[str, str], environment: Environment) -> Environment:
    """``environment`` with whether a model may call tools that write, send
    or delete (ADR 0192): ``off`` lets it read only; unset or ``on`` keeps
    the approval of each such call as the only gate."""
    value = env.get(MODEL_TOOLS_WRITE_ENV, "").strip().lower()
    if value in ("", "on"):
        return environment
    if value != "off":
        raise ValueError(f"{MODEL_TOOLS_WRITE_ENV} is on or off")
    return dataclasses.replace(environment, model_tools_write=False)


def with_evaluation_gate(env: Mapping[str, str], environment: Environment) -> Environment:
    """``environment`` with the release gate on evaluation cases (ADR 0191):
    ``on`` refuses a release in which a case got worse; unset or ``off``
    shows the comparison only."""
    value = env.get(EVALUATION_GATE_ENV, "").strip().lower()
    if value in ("", "off"):
        return environment
    if value != "on":
        raise ValueError(f"{EVALUATION_GATE_ENV} is on or off")
    return dataclasses.replace(environment, evaluation_gate=True)


def with_delegation(env: Mapping[str, str], environment: Environment) -> Environment:
    """``environment`` with whether a person run may wait (FLO-20; addendum
    to ADR 0137): yes where the delegation key is configured, so every step
    redeems the delegation flow.run and none needs a section. flow-control
    knows it from ``FLOW_DELEGATION_KEY_FILE``; flow-api, which holds no key,
    from ``FLOW_DELEGATION_UPSTREAM``, the holder of the key it passes the
    grant page to (ADR 0172). The definition never decides it. Unset: the
    section rules of ADR 0055 apply unchanged."""
    names_set = (run_delegation.KEY_ENV, DELEGATION_UPSTREAM_ENV)
    if not any(env.get(name, "").strip() for name in names_set):
        return environment
    return dataclasses.replace(environment, delegated_person_runs=True)


def keycloak_directory_reader(env: dict[str, str]) -> KeycloakDirectory:
    """The reconciliation reads the IdP with its own client
    ``flow-directory`` (role ``view-users`` only) and its own key, never one
    of the Flow client or of a service identity (ADR 0057)."""
    needed = ("FLOW_DIRECTORY_IDP_KEYS", "FLOW_IDP_ADMIN_BASE", "FLOW_IDP_TOKEN_URL")
    missing = [name for name in needed if name not in env]
    if missing or "FLOW_OIDC_ISSUER" not in env or "FLOW_OIDC_JWKS_URL" not in env:
        # SE-26: a periodic reconciliation is part of every directory.
        raise ValueError(f"directory without reconciliation: missing {missing or 'OIDC'}")
    client_id = env.get("FLOW_DIRECTORY_CLIENT_ID", "flow-directory")
    keys = load_identity_keys(Path(env["FLOW_DIRECTORY_IDP_KEYS"]))
    if client_id not in keys:
        raise ValueError(f"no key of the directory client {client_id}")
    own = keys[client_id]
    others = [public_thumbprint(k.key) for k in identity_keys(env).values()]
    if "FLOW_IDP_CLIENT_KEY" in env:
        others.append(public_thumbprint(ec_key(env["FLOW_IDP_CLIENT_KEY"])))
    if public_thumbprint(own.key) in others:
        raise ValueError("the directory client shares a key with another IdP client")
    http = httpx.AsyncClient(timeout=HTTP_TIMEOUT_S)
    client = KeycloakExchange(
        token_url=env["FLOW_IDP_TOKEN_URL"],
        issuer=env["FLOW_OIDC_ISSUER"],
        client_id=client_id,
        client_key=own.key,
        kid=own.kid,
        keys=Jwks(env["FLOW_OIDC_JWKS_URL"], http),
        http=http,
        mapping=ClaimMapping.from_env(env),
    )
    return KeycloakDirectory(http, env["FLOW_IDP_ADMIN_BASE"].rstrip("/"), client.own_token)


def installation_urls(env: Mapping[str, str]) -> tuple[str, ...]:
    """``FLOW_CONSOLE_URL`` and ``FLOW_PUBLIC_URL``, the addresses of the
    installation a notification text may link to (ADR 0159); the failure
    notice links to its run at the second (ADR 0116)."""
    urls = (env.get("FLOW_CONSOLE_URL", ""), env.get("FLOW_PUBLIC_URL", ""))
    return tuple(u.strip() for u in urls if u.strip())


async def notification_outbox(env: dict[str, str], pool: asyncpg.Pool) -> Notifications:
    """The notification outbox of the installation (ADR 0113).

    ``FLOW_CONSOLE_URL`` is the address persons sign in at, for the link of a
    message. ``FLOW_NOTIFY_MAIL_CONNECTION`` names the approved connection of
    the provider ``mail`` and turns the channel ``mail`` on; without it the
    channel is turned off and only the task list is served.
    ``FLOW_NOTIFY_MAIL_MAX_CLASS`` is the highest data class whose text may
    leave by mail (default ``internal``; above it a pointer is sent).
    ``FLOW_NOTIFY_WEBHOOK_CONNECTION`` names the approved connection of the
    provider ``http`` and turns a channel of kind ``webhook`` on, named
    ``FLOW_NOTIFY_WEBHOOK_NAME`` (default ``webhook``), with the ceiling
    ``FLOW_NOTIFY_WEBHOOK_MAX_CLASS`` for the subject as title (ADR 0119).
    ``FLOW_NOTIFY_CONVERSATION_CHANNEL`` names the channel of the assistant:
    the reply of a run started from a conversation goes there (ADR 0150);
    without it the reply is on the task list only. ``FLOW_NOTIFY_WORK_CHANNEL``
    does the same for conversations in papaia-work (ADR 0193)."""
    locale = env.get("FLOW_NOTIFY_LOCALE", "de")
    if locale not in LOCALES:
        raise ValueError(f"FLOW_NOTIFY_LOCALE must be one of {LOCALES}")
    installation, notifications_url = mail_template(env)
    outbox = Notifications(
        pool,
        installation=installation,
        notifications_url=notifications_url,
        base_url=env.get("FLOW_CONSOLE_URL", ""),
        own_urls=installation_urls(env),
        locale=locale,
        run_cap=int(env.get("FLOW_NOTIFY_RUN_CAP", str(RUN_CAP))),
        identity=env.get("FLOW_NOTIFY_IDENTITY", ""),
        conversation_channel=conversation_channel(env),
        work_channel=conversation_channel(env, "FLOW_NOTIFY_WORK_CHANNEL"),
    )
    connection = env.get("FLOW_NOTIFY_MAIL_CONNECTION", "")
    if connection:
        await outbox.configure_channel(
            "mail",
            kind="mail",
            connection=connection,
            max_data_class=env.get("FLOW_NOTIFY_MAIL_MAX_CLASS", "internal"),
            # The operator's decision at deployment: its ceiling is the
            # setting itself (kritis caps it at internal, ADR 0118).
            external=False,
        )
    else:
        await pool.execute(
            "UPDATE flow_api.notification_channels SET enabled = false WHERE name = 'mail'"
        )
    # ADR 0119: a channel of kind webhook over an approved connection of the
    # provider ``http``; the receiver gets signed events with pointer content.
    hook, name = (
        env.get("FLOW_NOTIFY_WEBHOOK_CONNECTION", ""),
        env.get("FLOW_NOTIFY_WEBHOOK_NAME", "webhook"),
    )
    if hook:
        await outbox.configure_channel(
            name,
            kind="webhook",
            connection=hook,
            max_data_class=env.get("FLOW_NOTIFY_WEBHOOK_MAX_CLASS", "internal"),
        )
    else:
        # Only the channel the environment names: one set and approved over
        # the API stays what its approval made it (ADR 0118).
        await pool.execute(
            "UPDATE flow_api.notification_channels SET enabled = false"
            " WHERE kind = 'webhook' AND name = $1",
            name,
        )
    return outbox


PREFS_KEYS_ENV = "FLOW_PREFS_IDENTITY_KEYS"


def notify_tokens(env: Mapping[str, str], steps: StepTokenSource | None) -> StepTokenSource | None:
    """The token source of the reader of ``prefs`` (ADR 0153).

    In the bundle the core keeps the key of ``svc-flow-notify``;
    ``flow-pki-init`` copies it into its own folder
    (``FLOW_PREFS_IDENTITY_KEYS``), apart from the keys of the service
    identities of workflows, so no run acts as the account. The reader then
    gets the token exchange of the platform with this one key. Without the
    folder the source of the steps carries the account (development, another
    identity provider). A key file the core has not made yet leaves the
    source without a key: every read fails closed and the defaults apply."""
    directory = env.get(PREFS_KEYS_ENV, "").strip()
    if not directory or not env.get("FLOW_PREFS_URL", "").strip():
        return steps
    if not isinstance(steps, KeycloakExchange):
        raise ValueError(f"{PREFS_KEYS_ENV} needs the token exchange of the platform (keycloak)")
    found = load_identity_keys(Path(directory))
    if set(found) - {core_prefs.SERVICE_ACCOUNT}:
        raise ValueError(f"{PREFS_KEYS_ENV} holds the key of {core_prefs.SERVICE_ACCOUNT} only")
    if not found:
        log.warning("no key of %s yet; notifications use the defaults", core_prefs.SERVICE_ACCOUNT)
    others = {public_thumbprint(steps.client_key)} | {
        public_thumbprint(k.key) for k in steps.identity_keys.values()
    }
    if any(public_thumbprint(k.key) in others for k in found.values()):
        raise ValueError(f"{core_prefs.SERVICE_ACCOUNT} shares a key with another identity")
    return dataclasses.replace(steps, identity_keys=found)


def prefs_reader(
    env: Mapping[str, str],
    tokens: StepTokenSource | None,
    *,
    http: httpx.AsyncClient | None = None,
) -> core_prefs.PrefsReader | None:
    """The preference of a person from the core service ``prefs`` (FL-25,
    ADR 0153). ``FLOW_PREFS_URL`` is its address in the stack, for example
    ``http://prefs:8080``; Flow asks with the token of the service account
    ``svc-flow-notify`` from the IdP adapter (``FLOW_STEP_TOKENS``). Unset:
    Flow's own preferences apply (standalone)."""
    url = env.get("FLOW_PREFS_URL", "").strip()
    if not url:
        return None
    parts = urlsplit(url)
    if (
        parts.scheme not in {"http", "https"}
        or not parts.hostname
        or parts.username is not None
        or parts.password is not None
        or parts.query
        or parts.fragment
    ):
        raise ValueError("FLOW_PREFS_URL must be a plain http(s) address of the service prefs")
    if tokens is None:
        raise ValueError("FLOW_PREFS_URL needs the service token source of FLOW_STEP_TOKENS")
    if http is None:
        http = httpx.AsyncClient(timeout=core_prefs.TIMEOUT_S, follow_redirects=False)
    return core_prefs.PrefsReader(url, core_prefs.service_token(tokens), http)


def mail_template(env: Mapping[str, str]) -> tuple[str, str]:
    """``FLOW_INSTALLATION_NAME`` and ``FLOW_ME_NOTIFICATIONS_URL`` turn on
    the mail of the kit (PLT-78): the name of the installation in the
    template and the link to the notifications in My area; the sender comes
    from the mail exit of the platform. Both or neither; checked by
    rendering one mail, so a value the kit refuses stops the start, not a
    delivery."""
    name = env.get("FLOW_INSTALLATION_NAME", "")
    url = env.get("FLOW_ME_NOTIFICATIONS_URL", "")
    if not name and not url:
        return "", ""
    sample = {"id": 1, "kind": "approval", "workflow": "check", "approval_task": 1}
    try:
        if not name or not url:
            raise ValueError("both are needed")
        mail_message(
            sample,
            "en",
            "https://flow.invalid/tasks/approvals/1",
            installation=name,
            notifications_url=url,
        )
    except ValueError as exc:
        raise ValueError(
            "FLOW_INSTALLATION_NAME and FLOW_ME_NOTIFICATIONS_URL (https) are set together"
            f" and are single lines: {exc}"
        ) from None
    return name, url


_CHANNEL = re.compile(r"^[a-z][a-z0-9_-]{0,62}$")


def conversation_channel(
    env: Mapping[str, str], variable: str = "FLOW_NOTIFY_CONVERSATION_CHANNEL"
) -> str:
    """The channel of the assistant (ADR 0150) or of papaia-work (ADR 0193,
    ``FLOW_NOTIFY_WORK_CHANNEL``): a channel name or empty."""
    name = env.get(variable, "").strip()
    if name and (not _CHANNEL.match(name) or name == "tasklist"):
        raise ValueError(f"{variable} must name a notification channel")
    return name


_POOL = re.compile(r"^[a-z][a-z0-9-]{0,31}$")


def notification_pools(env: dict[str, str]) -> frozenset[str]:
    """The worker pools that may claim deliveries of notifications
    (ADR 0113). ``FLOW_NOTIFY_WORKER_POOLS`` names them (comma separated).
    Without it: the pool ``default`` when a channel that workers deliver is
    configured (``FLOW_NOTIFY_MAIL_CONNECTION``,
    ``FLOW_NOTIFY_WEBHOOK_CONNECTION``), else none; an installation whose
    channels come over the API alone names the pools. The poller pool never."""
    names = {n.strip() for n in env.get("FLOW_NOTIFY_WORKER_POOLS", "").split(",") if n.strip()}
    if any(not _POOL.match(n) or n == "poller" for n in names):
        raise ValueError("FLOW_NOTIFY_WORKER_POOLS names pools of step workers, comma separated")
    outbound = ("FLOW_NOTIFY_MAIL_CONNECTION", "FLOW_NOTIFY_WEBHOOK_CONNECTION")
    if not names and any(env.get(name, "").strip() for name in outbound):
        names = {"default"}
    return frozenset(names)


def directory_parts(
    env: dict[str, str], pool: asyncpg.Pool
) -> tuple[Directory | None, DirectorySource | None, float]:
    """Directory of the installation (SE-26, ADR 0061) with the reader of
    kind ``FLOW_DIRECTORY_READER`` for the reconciliation."""
    source = source_of(env)
    if source is None:
        return None, None, float(SYNC_DEFAULT_S)
    interval = sync_interval(env.get("FLOW_DIRECTORY_SYNC_S"))
    kind = adapters.kind_of(env, "directory_reader")
    factory = adapters.load("directory_reader", kind, {"keycloak": keycloak_directory_reader})
    reader = factory(env)
    if not isinstance(reader, DirectorySource):
        # SE-26: a periodic reconciliation is part of every directory.
        raise AdapterError(f"directory_reader {kind!r} is not a DirectorySource")
    return Directory(pool, source, check_accounts=accounts_of(env)), reader, interval


# -- secrets ----------------------------------------------------------------------------


def builtin_secret_store(env: dict[str, str], pool: asyncpg.Pool) -> BuiltinSecrets | None:
    """The built-in secret store when master keys are configured (ADR 0051)."""
    if "FLOW_SECRET_KEYS" not in env:
        return None
    keyring = Keyring.load(Path(env["FLOW_SECRET_KEYS"]), env.get("FLOW_SECRET_ACTIVE_KID", ""))
    return BuiltinSecrets(pool, keyring)


def secret_store(env: dict[str, str], pool: asyncpg.Pool) -> BuiltinSecrets | None:
    """The secret store of kind ``FLOW_SECRET_STORE``. The write API and the
    custody of subject tokens use the keyring of the built-in store, so an
    adapter of another kind must still give a :class:`BuiltinSecrets`."""
    kind = adapters.kind_of(env, "secret_store")
    store = adapters.load("secret_store", kind, {"builtin": builtin_secret_store})(env, pool)
    if store is not None and not isinstance(store, BuiltinSecrets):
        raise AdapterError(f"secret_store {kind!r} does not give the built-in store's interface")
    return store


def subject_vault(
    env: dict[str, str], pool: asyncpg.Pool, secrets: BuiltinSecrets | None
) -> SubjectVault | None:
    """Custody of subject tokens (ADR 0055): needs the keyring of the secret
    store and the issuer of the realm; without them no 'caller' run starts."""
    if secrets is None or "FLOW_OIDC_ISSUER" not in env or "FLOW_OIDC_JWKS_URL" not in env:
        return None
    return SubjectVault(
        pool, secrets.keyring, verifier(env, httpx.AsyncClient(timeout=HTTP_TIMEOUT_S))
    )


# -- language model ---------------------------------------------------------------------


def language_model(
    env: dict[str, str], gateway: httpx.AsyncClient
) -> tuple[dict[str, LocalExecutor], Complete | None]:
    """Local executors and the model call of test-set runs: the stand-ins
    of ``FLOW_WORKER_STANDINS``; else ``llm`` through the platform gateway
    when ``FLOW_LLM_GATEWAY_URL`` is set (ADR 0084); else no ``llm``."""
    # Imported here: the worker module imports this one for its entry point.
    from papaia_flow_services.worker import (  # noqa: PLC0415
        STANDIN_LLM_TEXT,
        llm_executor,
        standin_executors,
    )

    local = standin_executors(env.get("FLOW_WORKER_STANDINS", ""))
    if "llm" in local:
        return local, standin_complete(STANDIN_LLM_TEXT)
    if not env.get("FLOW_LLM_GATEWAY_URL"):
        return local, None
    complete = Gateway.from_env(env, gateway).complete
    # A round of llm.tools@1 is the only call that sends tools (ADR 0192).
    rounds = functools.partial(complete, tools=True)
    return {**local, "llm": llm_executor(complete), "llm.tools": llm_executor(rounds)}, complete


GATEWAY_CA = "FLOW_LLM_GATEWAY_CA_FILE"
GATEWAY_CERT = "FLOW_LLM_GATEWAY_CLIENT_CERT"
GATEWAY_KEY = "FLOW_LLM_GATEWAY_CLIENT_KEY"
GATEWAY_TIMEOUT_S = 10.0


class GatewayTlsError(ValueError):
    """A TLS setting of the model gateway refuses the start; names the variable."""


def gateway_verify(env: Mapping[str, str]) -> ssl.SSLContext | bool:
    """The TLS check towards the model gateway (ADR 0111).

    Without TLS settings an ``https`` gateway is checked against the system
    trust store and an ``http`` gateway stays as it was (``standard``; the
    profile ``kritis`` refuses ``http`` before). ``FLOW_LLM_GATEWAY_CA_FILE``
    is the trust anchor of the gateway, also an internal CA of the platform;
    ``FLOW_LLM_GATEWAY_CLIENT_CERT`` and ``FLOW_LLM_GATEWAY_CLIENT_KEY`` are
    sent when the gateway asks for mutual TLS. Under ``kritis`` TLS 1.3 only.
    Errors name the variable, never the content of a file."""
    url = env.get("FLOW_LLM_GATEWAY_URL", "").strip()
    ca = env.get(GATEWAY_CA, "").strip()
    cert = env.get(GATEWAY_CERT, "").strip()
    key = env.get(GATEWAY_KEY, "").strip()
    if not url.startswith("https://"):
        for name, value in ((GATEWAY_CA, ca), (GATEWAY_CERT, cert), (GATEWAY_KEY, key)):
            if value:
                raise GatewayTlsError(f"{name} needs an https FLOW_LLM_GATEWAY_URL")
        return True
    if bool(cert) != bool(key):
        missing = GATEWAY_KEY if cert else GATEWAY_CERT
        raise GatewayTlsError(f"{missing} is missing: {GATEWAY_CERT} and {GATEWAY_KEY} go together")
    kritis = env.get("FLOW_SECURITY_PROFILE", "") == "kritis"
    try:
        ctx = ssl.create_default_context(cafile=ca or None)
    except (OSError, ssl.SSLError):
        raise GatewayTlsError(f"{GATEWAY_CA} is not a readable CA bundle") from None
    ctx.minimum_version = ssl.TLSVersion.TLSv1_3 if kritis else ssl.TLSVersion.TLSv1_2
    if ca:
        # The named file is the trust anchor, also an intermediate CA.
        ctx.verify_flags |= ssl.VERIFY_X509_PARTIAL_CHAIN
    if cert:
        try:
            ctx.load_cert_chain(cert, key)
        except (OSError, ssl.SSLError):
            raise GatewayTlsError(
                f"{GATEWAY_CERT} and {GATEWAY_KEY} are not a readable certificate and key"
            ) from None
    return ctx


GATEWAY_PROXY = "FLOW_LLM_GATEWAY_PROXY"


def gateway_client(env: Mapping[str, str]) -> httpx.AsyncClient:
    """The HTTP client of the model gateway with its TLS check (ADR 0111).

    ``FLOW_LLM_GATEWAY_PROXY`` is the one way to a gateway outside the
    delivery (standalone: the channel of flow-egress); a proxy variable of
    the process never redirects the call."""
    proxy = env.get(GATEWAY_PROXY, "").strip() or None
    return httpx.AsyncClient(
        base_url=env.get("FLOW_LLM_GATEWAY_URL", "http://unset"),
        verify=gateway_verify(env),
        timeout=GATEWAY_TIMEOUT_S,
        proxy=proxy,
        trust_env=False,
    )


def registry_source[S: ListedSecrets](
    env: dict[str, str],
    secrets: S | None,
    links: Callable[[str], Awaitable[RegistryLink | None]],
) -> S | RegistrySecrets | None:
    """The secret store wrapped by the connection registry of the core (ADR 0108).

    Only with ``FLOW_CONNECT_URL`` set; without it the store is returned
    as it is. The service token of ``FLOW_CONNECT_CLIENT_ID`` (default
    ``flow-control``) comes from ``FLOW_IDP_TOKEN_URL``, else from the token
    endpoint of ``FLOW_OIDC_ISSUER``."""
    url = env.get("FLOW_CONNECT_URL", "")
    if not url or secrets is None:
        return secrets
    secret = env.get("FLOW_CONNECT_CLIENT_SECRET", "")
    token_url = env.get("FLOW_IDP_TOKEN_URL", "")
    if not token_url and env.get("FLOW_OIDC_ISSUER"):
        token_url = env["FLOW_OIDC_ISSUER"].rstrip("/") + "/protocol/openid-connect/token"
    if not secret or not token_url:
        raise ValueError(
            "connection registry without FLOW_CONNECT_CLIENT_SECRET or a token endpoint"
        )
    cert = env.get("FLOW_CONNECT_CLIENT_CERT", "")
    key = env.get("FLOW_CONNECT_CLIENT_KEY", "")
    if bool(cert) != bool(key):
        raise ValueError("connection registry client certificate and key belong together")
    verify: ssl.SSLContext | bool = True
    if url.startswith("https://"):
        # TLS 1.3 only towards the registry; with a certificate, mutual TLS.
        verify = ssl.create_default_context(cafile=env.get("FLOW_CONNECT_CA_FILE") or None)
        verify.minimum_version = ssl.TLSVersion.TLSv1_3
        if cert:
            verify.load_cert_chain(cert, key)
    http = httpx.AsyncClient(base_url=url.rstrip("/"), timeout=10.0, verify=verify)
    token = ServiceToken(http, token_url, env.get("FLOW_CONNECT_CLIENT_ID", "flow-control"), secret)
    return RegistrySecrets(
        secrets,
        links,
        http,
        token,
        allow_plaintext=env.get("FLOW_CONNECT_ALLOW_PLAINTEXT", "false").lower() == "true",
    )
