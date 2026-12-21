"""What an environment binds for a deployment (part 1.8): connections,
variables (some of them governed), subflow channels and form schemas."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from papaia_flow_release.routes import RoutePolicy


@dataclass(frozen=True)
class ConnectionBinding:
    """A connection of an environment. Only ``name``, ``contract`` and the
    effect class enter the lock file; endpoint and hosts stay with the
    connection (AR-42: not the host; SE-23: a host change is a new version of
    the connection, not of the workflow).

    ``provider`` and ``effect`` are set for connections approved as objects
    (ADR 0052); a step must call that provider and may not exceed that effect
    class (SE-58). Empty for connections of the installation file."""

    name: str
    contract: str
    endpoint: str = ""
    provider: str = ""
    effect: str = ""
    # Data class of a connection approved as an object (ADR 0052); empty
    # when unknown. Not in the lock file; read by the check of answers.
    data_class: str = ""

    def provider_name(self) -> str:
        """The provider the connection is bound to (from the contract when
        the installation file names none)."""
        return self.provider or self.contract.split("@", 1)[0]


# Which step effects a connection of an effect class serves (SE-58: one
# account per class; a writing or sending account may also read).
SERVES: dict[str, frozenset[str]] = {
    "read": frozenset({"read"}),
    "write": frozenset({"read", "write"}),
    "send": frozenset({"read", "send"}),
}


@dataclass(frozen=True)
class Environment:
    name: str
    values: dict[str, Any] = field(default_factory=dict)
    governed: frozenset[str] = frozenset()
    connections: dict[str, ConnectionBinding] = field(default_factory=dict)
    # (workflow name, channel) -> definition digest of the released child.
    subflows: dict[tuple[str, str], str] = field(default_factory=dict)
    # definition digest -> text of a released child definition, read by the
    # check of the sources of an answer (ADR 0121); not in the lock file.
    definitions: dict[str, str] = field(default_factory=dict)
    # form name -> JSON Schema
    forms: dict[str, dict[str, Any]] = field(default_factory=dict)
    # Model routes of the suite (ADR 0083); local only by default (SE-70).
    model_routes: RoutePolicy = field(default_factory=RoutePolicy)
    # Language-model budget of the installation: default and upper bound of
    # every workflow's ``llm_budget`` (ADR 0084).
    llm_budget: dict[str, Any] = field(default_factory=dict)
    # False: this installation has no model gateway, so the check refuses a
    # language-model step instead of a run failing later (FLO-24-A2). Decided
    # by the service from its settings; not part of the lock file.
    model_gateway: bool = True
    # False: this installation has no Studio (standalone), so the check
    # refuses an approval served by a Studio app (FL-24, FLO-37-A6). Decided
    # by the service from its mode; not part of the lock file.
    studio_apps: bool = True
    # Providers that are OIDC targets while the identity provider of the
    # installation exchanges no token (RFC 8693): no step as the person
    # reaches them (FLO-18-A3). Not in the lock file.
    person_token_closed: frozenset[str] = frozenset()
    # True where the delegation key is configured: a person run redeems the
    # delegation flow.run per step and may wait (addendum to ADR 0137).
    # Decided by the service from its settings; not in the lock file.
    delegated_person_runs: bool = False
    # False: a model with tools may only read; the check refuses a tool that
    # writes, sends or deletes (ADR 0192). Decided by the service from
    # FLOW_MODEL_TOOLS_WRITE; not in the lock file.
    model_tools_write: bool = True
    # True: a release is refused when an evaluation case of the new version
    # fails that passed on the active one (ADR 0191). Decided by the service
    # from FLOW_EVALUATION_GATE; not in the lock file.
    evaluation_gate: bool = False
