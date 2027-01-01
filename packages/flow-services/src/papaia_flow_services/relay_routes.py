"""The routes of ``flow-module-relay`` and who may call them (FL-22, ADR 0162).

The contract is ``contract/relay-routes.yaml`` in the repository, the list of
clients ``security/azp-allowlist.json``. This module is their code form; the
tests keep the three the same, so the published list and the behaviour of the
relay cannot drift apart (FLO-36-A3).

Every module follows the same rule (FLO-36-A6): a route names the clients
(``azp``) that may call it, nothing else differs between Studio, the
assistant, the personal area and any other module. flow-api still verifies every token and
applies the person's own rights; the relay only refuses earlier.

One route is no route of the REST API and names no clients: ``POST /mcp/use``,
the tools of the catalog entry ``flow.use`` (ADR 0221). There the audience of
the token decides. A client gets a token for ``papaia-flow-use`` only by the
pairing an operator confirmed (or, the chat, by the mapper of the platform), so
a client paired later needs no change here.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from papaia_flow_services import names

PREFIX = "/api/v1"
STUDIO = "papaia-studio-gateway"
ASSISTANT = "assist-gate"
ME = "papaia-me"
MESSENGER = "papaia-messenger-gate"

# "Studio / <App>" (FL-22): the origin of a run or a decision, sent by a
# registered module client. One line, no control characters.
ORIGIN_HEADER = "x-papaia-origin-label"
ORIGIN_MAX = 120
_ORIGIN = re.compile(r"[^\x00-\x1f\x7f]{1,%d}" % ORIGIN_MAX)  # noqa: UP031 - regex braces


@dataclass(frozen=True)
class RelayRoute:
    """One forwarded route. ``path`` is a template below ``prefix``
    (``/api/v1``); ``queries`` lists the query strings that pass, each as
    sorted pairs (an empty tuple: no query at all). ``audience``, set on the
    route without ``callers``: the audience the token has to carry."""

    method: str
    path: str
    callers: frozenset[str]
    queries: tuple[tuple[tuple[str, str], ...], ...] = ()
    prefix: str = PREFIX
    audience: str = ""

    @property
    def full_path(self) -> str:
        return self.prefix + self.path


_ALL = frozenset({STUDIO, ASSISTANT, ME})
_STARTERS = frozenset({STUDIO, ASSISTANT})
# A client that starts runs without a person present (ADR 0232).
_RUN_STARTERS = _STARTERS | {MESSENGER}
_STUDIO = frozenset({STUDIO})


def _query(**pairs: str) -> tuple[tuple[str, str], ...]:
    return tuple(sorted(pairs.items()))


# The MCP surface "use": JSON-RPC by POST with plain JSON answers.
MCP_USE = RelayRoute("POST", "/mcp/use", frozenset(), prefix="", audience=names.USE)

ROUTES: tuple[RelayRoute, ...] = (
    RelayRoute("GET", "/me/tasks", _ALL),
    RelayRoute("GET", "/me/tasks/summary", _ALL),
    RelayRoute("GET", "/tasks/{task}", _STUDIO),
    RelayRoute("POST", "/tasks/{task}/decision", _STUDIO),
    RelayRoute("POST", "/tasks/{task}/form", _STUDIO),
    RelayRoute(
        "GET",
        "/workflows",
        _STARTERS,
        # Startable workflows for a conversation (ADR 0150) and for Studio
        # (FL-22): the same rule as a start by name, one query each.
        queries=(
            _query(startable="true", channel="conversation"),
            _query(startable="true", channel="studio"),
        ),
    ),
    RelayRoute("GET", "/workflows/{name}/input-schema", _STARTERS),
    RelayRoute("POST", "/runs", _RUN_STARTERS),
    RelayRoute("POST", "/workflows/{name}/signals", _STUDIO | {MESSENGER}),
    RelayRoute("GET", "/runs/{run_id}", _STARTERS),
    # Which workflows use an app or an operation of the catalog (ADR 0234).
    RelayRoute("GET", "/studio-apps/{app}/workflows", _STUDIO),
    RelayRoute("GET", "/catalog-operations/{entry}/{operation}/workflows", _STUDIO),
    # Requests for workflows of the person (ADR 0235).
    RelayRoute("POST", "/workflow-requests", _STUDIO),
    RelayRoute("GET", "/me/workflow-requests", _STUDIO),
    RelayRoute("GET", "/workflow-requests/{request}", _STUDIO),
    MCP_USE,
)


@dataclass(frozen=True)
class SignalRule:
    """What a client may send on the signals route (ADR 0238). flow-api
    checks it, whichever way the call came; the relay reads no body. The
    defaults are the rule of every client without an entry of its own."""

    names: frozenset[str] | None = None  # None: every signal name
    run_id_required: bool = False
    payload: bool = True

    def refusal(self, signal: str, body: Mapping[str, Any]) -> str | None:
        """Why the client may not send ``signal`` with ``body``, or None.
        Names the rule and never what was sent."""
        if self.names is not None and signal not in self.names:
            return "this client sends only: " + ", ".join(sorted(self.names))
        if self.run_id_required and "run_id" not in body:
            return "this client has to name the run (run_id)"
        # An empty list, a zero or null would reach the run as its output.
        if not self.payload and body.get("payload", {}) != {}:
            return "this client sends no payload"
        return None


SIGNAL_RULES: Mapping[str, SignalRule] = {
    MESSENGER: SignalRule(
        names=frozenset({"messenger_answer"}), run_id_required=True, payload=False
    ),
}


def signal_rule(client: str) -> SignalRule:
    """The rule of the client ``azp`` on the signals route."""
    return SIGNAL_RULES.get(client, SignalRule())


# Path parameters: what each may look like; anything else is not forwarded.
PARAMETERS: Mapping[str, re.Pattern[str]] = {
    "task": re.compile(r"[0-9]{1,18}"),
    "run_id": re.compile(r"[0-9]{1,19}"),
    "name": re.compile(r"[A-Za-z0-9._-]{1,128}"),
    # A Studio app as the definition keeps it, a catalog entry and one of
    # its operations as the catalog spells them (ADR 0234).
    "app": re.compile(r"[A-Za-z0-9._:-]{1,128}"),
    "entry": re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}"),
    "operation": re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}"),
    "request": re.compile(r"[0-9]{1,18}"),
}


def clients() -> frozenset[str]:
    """Every module client a route of the relay names."""
    return frozenset().union(*(r.callers for r in ROUTES))


def callers_of(method: str, path: str) -> frozenset[str]:
    """The clients of one route (``path`` as a template below ``/api/v1``)."""
    for route in ROUTES:
        if (route.method, route.path) == (method, path):
            return route.callers
    return frozenset()


def origin_label(value: str | None) -> str | None:
    """The accepted origin label, or None when absent or not one plain line."""
    if value is None:
        return None
    text = value.strip()
    return text if _ORIGIN.fullmatch(text) else None
