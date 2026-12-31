"""Security profile of a Flow process (ADR 0110).

``FLOW_SECURITY_PROFILE`` is ``standard`` (default) or ``kritis``; the add-on
takes it from the platform-wide ``PAPAIA_SECURITY_PROFILE``. ``standard``
changes nothing. Under ``kritis`` a process refuses to start while one of
its settings weakens transport security, verification or isolation, and
names every such setting at once. An unknown profile refuses the start in
any profile: a typing error must never fall back to the weaker one.

Every service entry point calls :func:`enforce` before it opens a connection.
The ``sql`` provider additionally refuses the connection modes ``disable``
and ``require`` under ``kritis`` (``papaia_flow_providers.sql``); the
registry of add-on links and the link bridge refuse every declared address
``http://`` (ADR 0115).
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from urllib.parse import parse_qsl, urlsplit

log = logging.getLogger("papaia.flow.security")

ENV = "FLOW_SECURITY_PROFILE"
STANDARD = "standard"
KRITIS = "kritis"
PROFILES = (STANDARD, KRITIS)

# Addresses that carry tokens, secrets, run data or spans: https only.
HTTPS_ONLY = (
    "FLOW_CONNECT_URL",
    "FLOW_OIDC_ISSUER",
    "FLOW_OIDC_JWKS_URL",
    "FLOW_OIDC_DISCOVERY_URL",
    "FLOW_IDP_TOKEN_URL",
    "FLOW_IDP_DEVICE_URL",
    "FLOW_IDP_REVOKE_URL",
    "FLOW_IDP_ADMIN_BASE",
    "FLOW_LLM_GATEWAY_URL",
    "FLOW_CONTROL_URL",
    "FLOW_INGRESS_URL",
    "FLOW_CALLBACK_BASE",
    "FLOW_API_URL",
    "FLOW_MCP_URL",
    "FLOW_OTEL_EXPORTER_OTLP_ENDPOINT",
    # Addresses persons receive in a notification (ADR 0113, ADR 0116).
    "FLOW_CONSOLE_URL",
    "FLOW_PUBLIC_URL",
    # Where the grant page sends the person to sign in (ADR 0139).
    "FLOW_DELEGATION_AUTHORIZE_URL",
    # The relay for other modules reaches flow-api (ADR 0127).
    "FLOW_RELAY_UPSTREAM",
)
# Classes whose text may leave by mail under kritis (ADR 0113, ADR 0118).
MAIL_TEXT_CLASSES = ("public", "internal")
_OFF = {"", "0", "false", "no", "off"}
ANSWER_CEILING_S = 10  # GW-05
_WEAK_SSLMODES = {"disable", "allow", "prefer"}


class ProfileError(SystemExit):
    """The start is refused; the message names the settings."""


@dataclass(frozen=True)
class Finding:
    variable: str
    reason: str


Rule = Callable[[Mapping[str, str]], str | None]


def _switch_on(name: str) -> Rule:
    def rule(env: Mapping[str, str]) -> str | None:
        return "must be off" if env.get(name, "").strip().lower() not in _OFF else None

    return rule


def _https(name: str) -> Rule:
    def rule(env: Mapping[str, str]) -> str | None:
        value = env.get(name, "").strip()
        if value and urlsplit(value).scheme != "https":
            return "must be an https URL"
        return None

    return rule


def _registry_part(name: str) -> Rule:
    def rule(env: Mapping[str, str]) -> str | None:
        url = env.get("FLOW_CONNECT_URL", "").strip()
        if urlsplit(url).scheme == "https" and not env.get(name, "").strip():
            return "the connection registry needs mutual TLS (certificate and key)"
        return None

    return rule


def _context_mode(env: Mapping[str, str]) -> str | None:
    mode = env.get("FLOW_CONTEXT_MODE", "").strip()
    return "must be enforce" if mode and mode != "enforce" else None


def _standins(env: Mapping[str, str]) -> str | None:
    return "stand-ins are for development" if env.get("FLOW_WORKER_STANDINS", "").strip() else None


def _standin_provider(env: Mapping[str, str]) -> str | None:
    name = env.get("FLOW_PROVIDER", "").strip()
    return "stand-ins are for development" if name.endswith("-standin") else None


def _dsn(env: Mapping[str, str]) -> str | None:
    query = dict(parse_qsl(urlsplit(env.get("FLOW_DSN", "")).query))
    mode = query.get("sslmode", "").lower()
    return f"sslmode={mode} does not require TLS" if mode in _WEAK_SSLMODES else None


def _https_list(name: str) -> Rule:
    """``<name>=<url>,...``: every address is https."""

    def rule(env: Mapping[str, str]) -> str | None:
        for item in env.get(name, "").split(","):
            _, sep, url = item.strip().partition("=")
            if sep and urlsplit(url.strip()).scheme != "https":
                return "every address must be an https URL"
        return None

    return rule


def _mail_class(env: Mapping[str, str]) -> str | None:
    value = env.get("FLOW_NOTIFY_MAIL_MAX_CLASS", "").strip()
    if value and value not in MAIL_TEXT_CLASSES:
        return "texts above internal leave by mail as a pointer only"
    return None


def _webhook_class(env: Mapping[str, str]) -> str | None:
    value = env.get("FLOW_NOTIFY_WEBHOOK_MAX_CLASS", "").strip()
    if value and value not in MAIL_TEXT_CLASSES:
        return "titles above internal leave by webhook as the name of the workflow only"
    return None


def _internal_targets(env: Mapping[str, str]) -> str | None:
    """Internal targets of notification channels (ADR 0120): https only,
    checked against the CA of the platform."""
    names = [t.strip() for t in env.get("FLOW_HTTP_INTERNAL_TARGETS", "").split(",") if t.strip()]
    if any(urlsplit(name).scheme != "https" for name in names):
        return "every internal target must be an https URL"
    if names and not env.get("FLOW_HTTP_INTERNAL_CA", "").strip():
        return "internal targets need the CA of the platform in FLOW_HTTP_INTERNAL_CA"
    return None


def _answer_ceiling(env: Mapping[str, str]) -> str | None:
    """The answer to the caller of a webhook within GW-05 (ADR 0121)."""
    value = env.get("FLOW_ANSWER_TIMEOUT_MAX_S", "").strip()
    try:
        raised = bool(value) and int(value) > ANSWER_CEILING_S
    except ValueError:
        raised = True
    return f"a webhook caller waits at most {ANSWER_CEILING_S} s (GW-05)" if raised else None


def _export_key(env: Mapping[str, str]) -> str | None:
    anchor = env.get("FLOW_GOVERNANCE_KEY", "").strip()
    if not anchor:
        return None  # not flow-control
    key = env.get("FLOW_EXPORT_KEY", "").strip()
    if not key or key == anchor:
        return "bundles need a signing key apart from the anchor key of the governance chain"
    return None


def _relay_tls(name: str) -> Rule:
    """The relay for other modules listens with TLS (ADR 0127)."""

    def rule(env: Mapping[str, str]) -> str | None:
        if not env.get("FLOW_RELAY_UPSTREAM", "").strip():
            return None  # not the relay
        return None if env.get(name, "").strip() else "the relay to other modules needs TLS"

    return rule


def _hook_relay_tls(env: Mapping[str, str]) -> str | None:
    """The way in for senders' webhooks in the add-on listens with TLS of the
    suite PKI under kritis (ADR 0207), like the way in of flow-api."""
    if not env.get("FLOW_HOOK_RELAY_UPSTREAM", "").strip():
        return None  # not the hook relay
    if env.get("FLOW_HOOK_RELAY_CERT", "").strip() and env.get("FLOW_HOOK_RELAY_KEY", "").strip():
        return None
    return "the way in for webhooks needs TLS of the suite PKI"


def _edge_tls(env: Mapping[str, str]) -> str | None:
    """The way in from the reverse proxy of the core listens with TLS of the
    suite PKI (betrieb K-03, FLO-44-A4)."""
    if not env.get("FLOW_API_EDGE_PORT", "").strip():
        return None  # no way in from the core's proxy
    if env.get("FLOW_API_EDGE_CERT", "").strip() and env.get("FLOW_API_EDGE_KEY", "").strip():
        return None
    return "the way in from the reverse proxy needs TLS of the suite PKI"


def _api_rate(env: Mapping[str, str]) -> str | None:
    if not env.get("FLOW_API_PORT", "").strip():
        return None  # not flow-api
    try:
        limited = float(env.get("FLOW_API_RATE_PER_S", "").strip() or "0") > 0
    except ValueError:
        limited = False
    return None if limited else "the API needs a rate limit"


RULES: tuple[tuple[str, Rule], ...] = (
    ("FLOW_CONNECT_ALLOW_PLAINTEXT", _switch_on("FLOW_CONNECT_ALLOW_PLAINTEXT")),
    ("FLOW_CONNECT_CLIENT_CERT", _registry_part("FLOW_CONNECT_CLIENT_CERT")),
    ("FLOW_CONNECT_CLIENT_KEY", _registry_part("FLOW_CONNECT_CLIENT_KEY")),
    *((name, _https(name)) for name in HTTPS_ONLY),
    ("FLOW_MAIL_ALLOW_PLAINTEXT", _switch_on("FLOW_MAIL_ALLOW_PLAINTEXT")),
    ("FLOW_MQTT_ALLOW_PLAINTEXT", _switch_on("FLOW_MQTT_ALLOW_PLAINTEXT")),
    ("FLOW_CONTEXT_MODE", _context_mode),
    ("FLOW_LLM_ACCEPT_STANDIN", _switch_on("FLOW_LLM_ACCEPT_STANDIN")),
    ("FLOW_WORKER_STANDINS", _standins),
    ("FLOW_PROVIDER", _standin_provider),
    ("FLOW_DSN", _dsn),
    ("FLOW_LINK_BRIDGES", _https_list("FLOW_LINK_BRIDGES")),
    ("FLOW_LINK_SERVERS", _https_list("FLOW_LINK_SERVERS")),
    # One administrator approving a link at an installation (ADR 0122).
    ("FLOW_LINK_APPROVE_AT_INSTALL", _switch_on("FLOW_LINK_APPROVE_AT_INSTALL")),
    ("FLOW_NOTIFY_MAIL_MAX_CLASS", _mail_class),
    ("FLOW_NOTIFY_WEBHOOK_MAX_CLASS", _webhook_class),
    ("FLOW_HTTP_INTERNAL_TARGETS", _internal_targets),
    ("FLOW_EXPORT_KEY", _export_key),
    ("FLOW_API_RATE_PER_S", _api_rate),
    ("FLOW_RELAY_CERT", _relay_tls("FLOW_RELAY_CERT")),
    ("FLOW_RELAY_KEY", _relay_tls("FLOW_RELAY_KEY")),
    ("FLOW_API_EDGE_CERT", _edge_tls),
    ("FLOW_HOOK_RELAY_CERT", _hook_relay_tls),
    # Computed answers to webhook callers: under kritis only the fixed
    # acknowledgement (SE-40, ADR 0121 amended); empty means off there.
    ("FLOW_ANSWER_COMPUTED", _switch_on("FLOW_ANSWER_COMPUTED")),
    ("FLOW_ANSWER_TIMEOUT_MAX_S", _answer_ceiling),
)


def profile_of(env: Mapping[str, str]) -> str:
    value = env.get(ENV, "")
    if value == "":
        return STANDARD
    if value not in PROFILES:
        raise ProfileError(f"{ENV}={value!r} is not one of {', '.join(PROFILES)}")
    return value


def findings(env: Mapping[str, str]) -> list[Finding]:
    """The settings ``kritis`` refuses, whatever the profile in ``env``."""
    found = []
    for variable, rule in RULES:
        reason = rule(env)
        if reason is not None:
            found.append(Finding(variable, reason))
    return found


def enforce(env: Mapping[str, str]) -> str:
    """The profile of ``env``; under ``kritis`` refuse the start on any finding."""
    profile = profile_of(env)
    if profile == KRITIS:
        found = findings(env)
        if found:
            listed = "; ".join(f"{f.variable}: {f.reason}" for f in found)
            raise ProfileError(f"security profile kritis refuses the start: {listed}")
    log.info("security profile %s", profile)
    return profile
