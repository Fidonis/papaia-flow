"""The installation says whether its identity provider exchanges tokens (FLO-18-A3)."""

from __future__ import annotations

import pytest

from papaia_flow_release.environment import Environment
from papaia_flow_services import wiring

RESOURCES = "tickets=tickets-api, wiki=wiki-api"


def test_by_default_the_identity_provider_exchanges_tokens() -> None:
    base = Environment("prod")
    assert wiring.with_identity_limits({"FLOW_OIDC_RESOURCES": RESOURCES}, base) is base
    assert wiring.with_identity_limits({"FLOW_OIDC_TOKEN_EXCHANGE": "on"}, base) is base


def test_without_token_exchange_every_oidc_resource_is_closed_for_persons() -> None:
    env = {"FLOW_OIDC_TOKEN_EXCHANGE": "off", "FLOW_OIDC_RESOURCES": RESOURCES}
    limited = wiring.with_identity_limits(env, Environment("prod"))
    assert limited.person_token_closed == frozenset({"tickets", "wiki"})
    assert limited.name == "prod"


def test_an_unknown_value_refuses_the_start() -> None:
    with pytest.raises(ValueError, match="FLOW_OIDC_TOKEN_EXCHANGE"):
        wiring.with_identity_limits({"FLOW_OIDC_TOKEN_EXCHANGE": "maybe"}, Environment("prod"))
