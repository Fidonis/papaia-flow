"""The clients that decide approvals in Flow (FL-16, FLO-30-A6; ADR 0147).

A decision of an approval or form step is accepted from two kinds of
clients only, checked by flow-api on every decision before any store is
asked:

* the decision clients of the bundle: ``decision_clients`` of the add-on
  manifest and of the realm setups, given to flow-api as
  ``FLOW_DECISION_CLIENTS`` (comma separated; default ``flow-console``).
  Only these clients get the scope ``flow:approval.decide`` from the
  identity provider;
* the module clients that ``contract/relay-routes.yaml`` names for the
  decision routes (Studio's gateway, through ``flow-module-relay``).

Every other client is refused with ``FLOW-APPROVAL-CLIENT-REFUSED``, whatever
scope its token carries: a client of a chat or of the assistant never
decides (KE-28), and neither do the MCP surfaces, which refuse a token with
the decision scope outright. A decision client is one of Flow's own clients
that signs a person in; the setting cannot name a client of another module
or one of Flow's clients that never acts for a person in a browser or
terminal.
"""

from __future__ import annotations

import re
from collections.abc import Mapping

from papaia_flow_services import names

SETTING = "FLOW_DECISION_CLIENTS"
DEFAULT = frozenset({names.CONSOLE})
# A short list: the console and, in development, the command line.
MOST = 4
_CLIENT = re.compile(r"[a-z][a-z0-9-]{1,63}")
# Flow's clients that are never a decision client: the audience itself and
# the engine, which acts for runs and never for a person deciding.
_NEVER = frozenset({names.API, names.ENGINE})


def from_env(env: Mapping[str, str]) -> frozenset[str]:
    """The decision clients of ``env``; a value that does not fit stops the
    start (ValueError), it is never narrowed or widened silently."""
    if SETTING not in env:
        return DEFAULT
    clients = [part.strip() for part in env[SETTING].split(",")]
    if not any(clients):
        raise ValueError(f"{SETTING} names at least one client")
    if len(clients) > MOST:
        raise ValueError(f"{SETTING} names at most {MOST} clients")
    for client in clients:
        if not _CLIENT.fullmatch(client):
            raise ValueError(f"{SETTING}: {client!r} is not a client id")
        if not names.is_flow_client(client) or client in _NEVER:
            raise ValueError(f"{SETTING}: {client} is not a Flow client that decides (FL-16)")
    return frozenset(clients)
