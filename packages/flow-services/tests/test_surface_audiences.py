"""Audiences per surface of flow-api (ADR 0183): flow fits every route; the
audience of flow.use fits the MCP surface use only and the audience of
flow.me the routes of the personal area only. The core allows one server per
audience (PLT-54), and the relay of flow.runs keeps flow."""

from __future__ import annotations

import pytest

from papaia_flow_services import api, names
from papaia_flow_services.oidc import Principal


def _who(*audiences: str) -> Principal:
    return Principal(subject="u-1", roles=frozenset(), audiences=frozenset(audiences))


@pytest.mark.parametrize("surface", ["", names.USE, names.ME])
def test_flow_fits_every_route(surface: str) -> None:
    assert api._audience_fits(_who(names.API), surface)
    assert api._audience_fits(_who(names.API, names.USE), surface)


@pytest.mark.parametrize(
    ("audience", "surface", "fits"),
    [
        (names.USE, names.USE, True),
        (names.USE, names.ME, False),
        (names.USE, "", False),
        (names.ME, names.ME, True),
        (names.ME, names.USE, False),
        (names.ME, "", False),
    ],
)
def test_a_surface_audience_fits_its_own_surface_only(
    audience: str, surface: str, fits: bool
) -> None:
    assert api._audience_fits(_who(audience), surface) is fits


def test_a_principal_no_verifier_made_fits_as_before() -> None:
    assert api._audience_fits(_who(), "")


def test_the_surfaces_are_the_audiences_of_the_catalog_entries() -> None:
    assert names.AUDIENCES == ("flow", "papaia-flow-use", "papaia-flow-me")
    assert {names.USE, names.ME} == names.SURFACE_AUDIENCES
    assert names.SCOPES == ("aud-flow", "aud-papaia-flow-use", "aud-papaia-flow-me")
