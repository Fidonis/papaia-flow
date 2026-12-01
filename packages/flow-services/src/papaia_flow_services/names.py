"""Flow's names in the platform naming register (PLT-12, FLO-35; RE-01, RE-57).

Four clients, three audiences:

* ``flow``: the Flow API as resource server, bearer-only, no token exchange.
  Its one scope is ``aud-flow``. It is the audience of the module relay
  (catalog entry ``flow.runs``), of the console and of the standalone
  edition; flow-api accepts it on every route.
* ``papaia-flow-use`` and ``papaia-flow-me``: the audiences of flow-api's
  catalog entries ``flow.use`` (the MCP surface ``use`` of the chat) and
  ``flow.me`` (the module API of the personal area), scopes
  ``aud-papaia-flow-use`` and ``aud-papaia-flow-me``. The core allows one
  server per audience (PLT-54) and the relay keeps ``flow``, so flow-api's
  own entries carry audiences of their own (ADR 0183); flow-api accepts each
  only on its own surface. Both are bearer-only resource servers that the
  core's realm sync creates; Flow's own setup never does.
* ``flow-engine``: exchanges tokens for the steps of a run and holds the
  delegation of a person (offline access); its key lives only in the worker
  side of Flow. Never an audience.
* ``flow-console``: signs persons in to the console; exchanges its own tokens
  only. Never an audience.
* ``flow-cli``: public client of the command line, device flow, no token
  exchange. Never an audience.

Because no client with token exchange is an audience, a token another module
exchanged for one of Flow's audiences cannot be exchanged again by Flow
(ISB-P01, MN-07).
``make check-names`` checks these names against the register of the kit.
Scopes are written out here, never built: building ``aud-<audience>`` is the
kit's ``exchange_scope`` alone (PLT-12); the services use the kit for the
audit writer (ADR 0132) and to read the platform catalog (ADR 0136).
"""

from __future__ import annotations

API = "flow"
# The audiences of flow-api's catalog entries flow.use and flow.me (ADR 0183).
USE = "papaia-flow-use"
ME = "papaia-flow-me"
SURFACE_AUDIENCES = frozenset({USE, ME})
AUDIENCES = (API, USE, ME)
ENGINE = "flow-engine"
CONSOLE = "flow-console"
CLI = "flow-cli"
CLIENTS = (API, ENGINE, CONSOLE, CLI)
NEVER_AUDIENCE = frozenset({ENGINE, CONSOLE, CLI})

API_SCOPE = "aud-flow"
USE_SCOPE = "aud-papaia-flow-use"
ME_SCOPE = "aud-papaia-flow-me"
SCOPES = (API_SCOPE, USE_SCOPE, ME_SCOPE)

# The realm roles Flow declares for the platform catalog (FL-21, FL-31): the
# realm sync of the core creates them from the manifest, and the module list
# shows Flow to persons holding one of them. Registered in the kit's naming
# register for the module flow.
CATALOG_ROLES = ("flow-member", "flow-author", "flow-reviewer", "flow-admin")
# The role of the first administrator. Where Flow owns the realm (standalone,
# bundled identity provider) ``flow-idp setup`` creates the catalog roles and
# gives this one to the administrator named at the installation; an operator
# gives persons exactly one of the catalog roles (``flow-idp persons``).
ADMIN_ROLE = "flow-admin"
# Scopes that would make a client of Flow an audience; none may exist.
NEVER_AUDIENCE_SCOPES = {
    "aud-flow-engine": ENGINE,
    "aud-flow-console": CONSOLE,
    "aud-flow-cli": CLI,
}

# Clients Flow owns by name: its four clients, its dev and service clients.
# The naming register of the kit reserves these forms for the module flow:
# clients ``papaia-<module>[-<surface>]`` and service accounts
# ``svc-<module>-<purpose>`` name their module, and ``flow-*`` holds only the
# registered existing names of Flow (``flow-engine``, ``flow-console``,
# ``flow-cli``, ``flow-directory``, ``flow-control``); no new client of another
# module can take that form. A client of this form that another module owns
# (``papaia.owner`` other than ``flow``) is still not Flow's; the setup checks
# that against the realm.
_FLOW_PREFIXES = ("flow-", "svc-flow-", "papaia-flow-")


def check_audience(audience: str) -> str:
    """``audience`` if a client of Flow may be asked for it; a client of Flow
    that exchanges or signs in is never an audience (ISB-P01, RE-57)."""
    if not isinstance(audience, str):
        raise TypeError("exactly one audience")
    if audience in NEVER_AUDIENCE:
        raise ValueError(f"{audience} is never an audience (ISB-P01, RE-57)")
    return audience


def is_flow_client(client_id: str) -> bool:
    """Whether a client belongs to Flow, so Flow's setup may change it."""
    return client_id == API or client_id.startswith(_FLOW_PREFIXES)
