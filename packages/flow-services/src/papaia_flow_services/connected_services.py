"""Graded operation without the platform (FLO-24): what Flow shows about the
services it would use in the stack, and whether a model gateway is entered.

Standalone Flow runs without the platform. Nothing that is missing is hidden
or left to fail: the page "connected services" names each service with its
state in fixed words, the check refuses a language-model step while no model
gateway is entered (``FLOW-REL-MODEL-NOT-CONFIGURED``), and the catalogue of
types lists that block as locked with the same reason.

A line names a service; it never links to it. The states of the platform's
services in the stack are not decided here. The one line of the stack is the
notification preference (FL-25, ADR 0153): whether it comes from the core
service ``prefs`` or, without its address, the defaults of a person who never
saved apply.

A service with an address (the model gateway, the core service ``prefs``) is
"Gestört" with its reason when the address does not answer (FLO-12-A3,
FLO-24-A5). :func:`diagnose` decides it, and both the page "Angebundene
Dienste" (``GET /services``, ``GET /admin/settings``) and the diagnosis
command ``flow-doctor --services`` show its result, so the two never differ.
A reason names what failed in fixed words, never an address or an answer.

Standalone, the operator enters the gateway (``flowctl model-gateway``):
its address, the file with its key and the models it offers
(``FLOW_LLM_GATEWAY_MODELS``, the routes of the installation). An outside
gateway is reached through the channel of flow-egress only
(``FLOW_LLM_GATEWAY_PROXY``); the page asks through the same channel.
"""

from __future__ import annotations

import asyncio
import contextlib
import dataclasses
import json
import os
import re
from collections.abc import Awaitable, Callable, Mapping
from typing import Any
from urllib.parse import urlsplit

from papaia_flow_definition.schema import DATA_CLASSES
from papaia_flow_release.environment import Environment
from papaia_flow_release.routes import LOCATIONS, RoutePolicyError, policy_from
from papaia_flow_services import model_catalog
from papaia_flow_services.platform_audit import stack_mode

GATEWAY_URL = "FLOW_LLM_GATEWAY_URL"
PREFS_URL = "FLOW_PREFS_URL"
GATEWAY_KEY_FILE = "FLOW_LLM_GATEWAY_KEY_FILE"
# Standalone: the models the gateway offers, ``alias:location:max_class``
# separated by commas, and the channel of flow-egress towards an outside
# gateway (``http://host:port``; empty for a gateway inside the delivery).
GATEWAY_MODELS = "FLOW_LLM_GATEWAY_MODELS"
GATEWAY_PROXY = "FLOW_LLM_GATEWAY_PROXY"
MAX_MODELS = 32
_ALIAS = re.compile(r"[A-Za-z0-9][A-Za-z0-9._/-]{0,63}")
# Development only: answers of the stand-in count as a gateway (ADR 0083).
ACCEPT_STANDIN = "FLOW_LLM_ACCEPT_STANDIN"

NOT_CONFIGURED_CODE = "FLOW-REL-MODEL-NOT-CONFIGURED"

# State -> German and English wording.
STATES: dict[str, tuple[str, str]] = {
    "connected": ("Angebunden", "Connected"),
    "not_connected": ("Nicht angebunden", "Not connected"),
    "not_configured": ("Nicht eingerichtet", "Not set up"),
    "absent": ("Nicht vorhanden", "Not present"),
    "disturbed": ("Gestört", "Disturbed"),
}

# Reason of a disturbed service -> German and English wording.
REASONS: dict[str, tuple[str, str]] = {
    "unreachable": ("Die Adresse antwortet nicht", "The address does not answer"),
    "invalid_address": ("Die Adresse ist ungültig", "The address is not valid"),
}
PROBE_TIMEOUT_S = 2.0
DEFAULT_PORTS = {"http": 80, "https": 443}

# Asks whether an address answers: None, else the key of a reason of REASONS.
Reach = Callable[[str], Awaitable[str | None]]

# Id, German and English name, state standalone, German and English addition
# after the state (with its separator). The order is the order of the page.
_STANDALONE: tuple[tuple[str, tuple[str, str], str, tuple[str, str]], ...] = (
    (
        "catalog",
        ("Katalog der Plattform", "Platform catalog"),
        "not_connected",
        (
            ". Es stehen nur eingebaute Bausteine zur Verfügung.",
            ". Only built-in blocks are available.",
        ),
    ),
    ("model_gateway", ("Modell-Gateway", "Model gateway"), "not_configured", ("", "")),
    ("assistant", ("Assistant", "Assistant"), "absent", ("", "")),
    ("studio", ("Studio", "Studio"), "absent", ("", "")),
    ("connect", ("Verbindungsregister", "Connection register"), "absent", ("", "")),
    ("knowledge_map", ("KI-Landkarte", "Knowledge map"), "absent", ("", "")),
    ("data", ("Data", "Data"), "absent", ("", "")),
    (
        "manager",
        ("Manager", "Manager"),
        "absent",
        ("; Ereignisse gehen an den Export", "; events go to the export"),
    ),
)


# The line of the stack: id, German and English name, and the addition when
# the defaults apply.
_PREFS = (
    "prefs",
    ("Benachrichtigungsvorliebe", "Notification preference"),
    ("; es gelten die Voreinstellungen", "; the defaults apply"),
)


def _line(
    ident: str,
    names: tuple[str, str],
    state: str,
    more: tuple[str, str],
    reason: str | None = None,
) -> dict[str, Any]:
    (name_de, name_en), (state_de, state_en) = names, STATES[state]
    line: dict[str, Any] = {
        "id": ident,
        "name": {"de": name_de, "en": name_en},
        "state": state,
        "text": {
            "de": f"{name_de}: {state_de}{more[0]}",
            "en": f"{name_en}: {state_en}{more[1]}",
        },
    }
    if more[0]:
        # What the state means, apart from the name and the state, for the
        # settings page that shows the state as a badge.
        line["note"] = {"de": more[0].lstrip(".; "), "en": more[1].lstrip(".; ")}
    if reason is not None:
        why_de, why_en = REASONS[reason]
        line["state"] = "disturbed"
        line["reason"] = {"code": reason, "de": why_de, "en": why_en}
        gone_de, gone_en = STATES["disturbed"]
        line["text"] = {
            "de": f"{name_de}: {gone_de}. {why_de}.",
            "en": f"{name_en}: {gone_en}. {why_en}.",
        }
    return line


# The directory of persons (SE-26, ADR 0061): id, names, and what is missing
# while no person was ever recorded.
_DIRECTORY = (
    "directory",
    ("Personenverzeichnis", "Person directory"),
    (
        ". Benachrichtigungen erreichen niemanden, und statt Namen stehen Kennungen da.",
        ". Notifications reach nobody, and ids stand in place of names.",
    ),
)


def directory_line(filled: bool) -> dict[str, Any]:
    """The line of the person directory for the administration: without a
    person ever recorded flow-control notifies nobody and says so in its log
    only. Not a part of :func:`report`: the diagnosis command holds no
    database and could not say the same."""
    ident, names, more = _DIRECTORY
    if filled:
        return _line(ident, names, "connected", ("", ""))
    return _line(ident, names, "not_configured", more)


def gateway_configured(env: Mapping[str, str]) -> bool:
    """A model gateway is entered: its address and the file with its key.
    The file is not opened here; only the worker reads the key."""
    if env.get(ACCEPT_STANDIN, "") == "1":
        return True
    return all(env.get(name, "").strip() for name in (GATEWAY_URL, GATEWAY_KEY_FILE))


def operator_models(text: str) -> list[dict[str, str]]:
    """The models of ``FLOW_LLM_GATEWAY_MODELS`` as entries of the
    environment file; a malformed or repeated entry refuses the whole list
    and names the setting, never more of its value than the alias."""
    entries: list[dict[str, str]] = []
    parts = [p.strip() for p in text.split(",")] if text.strip() else []
    if len(parts) > MAX_MODELS:
        raise ValueError(f"{GATEWAY_MODELS} names at most {MAX_MODELS} models")
    for part in parts:
        fields = part.split(":")
        if len(fields) != 3 or not _ALIAS.fullmatch(fields[0]):  # noqa: PLR2004
            raise ValueError(f"{GATEWAY_MODELS}: an entry is alias:location:max_class")
        alias, location, max_class = fields
        if location not in LOCATIONS or max_class not in DATA_CLASSES:
            raise ValueError(f"{GATEWAY_MODELS}: model {alias} has an unknown location or class")
        entries.append({"alias": alias, "location": location, "max_class": max_class})
    try:
        policy_from({"models": entries})
    except RoutePolicyError as exc:
        raise ValueError(f"{GATEWAY_MODELS}: {exc}") from None
    return entries


def environment_for(
    environment: Environment, env: Mapping[str, str], *, stack: bool
) -> Environment:
    """``environment`` with the answer whether a model gateway is entered
    and, standalone, without Studio apps.
    In the stack the gateway belongs to the platform, and the model routes
    are the aliases of its catalog (FL-32, :mod:`model_catalog`). Standalone
    the models the operator entered with the gateway are the routes; the
    preset of the environment file stays."""
    if stack:
        return model_catalog.with_platform_models(environment, env)
    # Standalone there is no Studio: the block 'Studio-App' is locked (FLO-37-A6).
    if not gateway_configured(env):
        return dataclasses.replace(environment, model_gateway=False, studio_apps=False)
    models = operator_models(env.get(GATEWAY_MODELS, ""))
    routes = policy_from({"models": models}).routes
    policy = dataclasses.replace(environment.model_routes, routes=routes)
    return dataclasses.replace(
        environment, model_gateway=True, model_routes=policy, studio_apps=False
    )


def report(
    *,
    stack: bool,
    model_gateway: bool,
    prefs: bool = False,
    failing: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """The page "connected services": one entry per service with its state
    and the fixed line in German and English. In the stack only the source
    of the notification preference: ``prefs`` is true when flow-control has
    the address of the core service (``FLOW_PREFS_URL``). ``failing``: id of
    a connected service to the key of the reason it is disturbed."""
    failing = failing or {}
    if stack:
        ident, names, more = _PREFS
        line = (
            _line(ident, names, "connected", ("", ""), failing.get(ident))
            if prefs
            else _line(ident, names, "absent", more)
        )
        return {"mode": "suite", "services": [line]}
    services = []
    for ident, names, fixed, more in _STANDALONE:
        connected = ident == "model_gateway" and model_gateway
        services.append(
            _line(
                ident,
                names,
                "connected" if connected else fixed,
                more,
                failing.get(ident) if connected else None,
            )
        )
    return {"mode": "standalone", "services": services}


def addresses(env: Mapping[str, str], *, stack: bool) -> dict[str, str]:
    """The addresses of the services this installation would ask: id to URL."""
    names = {"prefs": PREFS_URL} if stack else {"model_gateway": GATEWAY_URL}
    return {k: env[v].strip() for k, v in names.items() if env.get(v, "").strip()}


def _host_port(url: str) -> tuple[str, int] | None:
    try:
        parts = urlsplit(url)
        host, port = parts.hostname, parts.port or DEFAULT_PORTS.get(parts.scheme)
    except ValueError:
        return None
    if not host or port is None:
        return None
    return host, port


async def _tunnel(reader: asyncio.StreamReader, writer: asyncio.StreamWriter, target: str) -> bool:
    """Asks the exit for a tunnel to ``target``; True when it opened one."""
    writer.write(f"CONNECT {target} HTTP/1.1\r\nHost: {target}\r\n\r\n".encode())
    await writer.drain()
    head = await reader.readuntil(b"\r\n\r\n")
    status = head.split(b"\r\n", 1)[0].split()
    return len(status) >= 2 and status[1] == b"200"  # noqa: PLR2004


async def reachable(url: str, proxy: str | None = None) -> str | None:
    """Whether ``url`` takes a connection within :data:`PROBE_TIMEOUT_S`: None,
    else the key of the reason. Only the connection is opened; nothing is sent.
    With ``proxy`` (an exit such as the channel of flow-egress) the exit is
    asked for a tunnel to the address, as the caller of the service reaches it."""
    target = _host_port(url)
    if target is None:
        return "invalid_address"
    via = _host_port(proxy) if proxy else target
    if via is None:
        return "invalid_address"
    host, port = target
    try:
        async with asyncio.timeout(PROBE_TIMEOUT_S):
            reader, writer = await asyncio.open_connection(*via)
            try:
                if proxy and not await _tunnel(reader, writer, f"{host}:{port}"):
                    return "unreachable"
            finally:
                writer.close()
                with contextlib.suppress(OSError):
                    await writer.wait_closed()
    except (OSError, TimeoutError, asyncio.IncompleteReadError, asyncio.LimitOverrunError):
        return "unreachable"
    return None


def reach_for(env: Mapping[str, str]) -> Reach:
    """How the services of these settings are asked: through the channel of
    the model gateway when one is set, else directly."""
    proxy = env.get(GATEWAY_PROXY, "").strip()
    if not proxy:
        return reachable

    async def through(url: str) -> str | None:
        return await reachable(url, proxy)

    return through


async def diagnose(
    *,
    stack: bool,
    model_gateway: bool,
    prefs: bool,
    urls: Mapping[str, str],
    reach: Reach = reachable,
) -> dict[str, Any]:
    """:func:`report` with each service of ``urls`` asked whether it answers."""
    failing: dict[str, str] = {}
    for ident, url in sorted(urls.items()):
        why = await reach(url)
        if why is not None:
            failing[ident] = why
    return report(stack=stack, model_gateway=model_gateway, prefs=prefs, failing=failing)


async def diagnose_env(
    env: Mapping[str, str], *, stack: bool, reach: Reach | None = None
) -> dict[str, Any]:
    """The diagnosis from the settings of a Flow service, as flow-api makes it."""
    return await diagnose(
        stack=stack,
        model_gateway=not stack and gateway_configured(env),
        prefs=bool(env.get(PREFS_URL, "").strip()),
        urls=addresses(env, stack=stack),
        reach=reach or reach_for(env),
    )


def print_report(found: Mapping[str, Any], lang: str = "de") -> None:
    """The lines of ``flow-doctor --services``: the page's text per service,
    then the whole report as one JSON line for a script."""
    for line in found["services"]:
        print(f"{line['state']:<14} {line['text'][lang]}")  # noqa: T201
    print(json.dumps(found, ensure_ascii=False, sort_keys=True))  # noqa: T201


def services_main(env: Mapping[str, str] | None = None) -> int:
    """``flow-doctor --services``: exit 1 when a service is disturbed."""
    env = os.environ if env is None else env
    found = asyncio.run(diagnose_env(env, stack=stack_mode(env)))
    print_report(found, "en" if env.get("FLOWCTL_LANG") == "en" else "de")
    return 1 if any(s["state"] == "disturbed" for s in found["services"]) else 0
