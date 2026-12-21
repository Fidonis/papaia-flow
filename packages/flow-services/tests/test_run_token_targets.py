"""Run tokens for catalog entries follow the confirmed pairings (SE-93,
OP-108; ADR 0196): an entry that serves persons and names Flow's exchanging
client among its approved callers (``azp``) is a target of run tokens with
its audience; ``FLOW_OIDC_RESOURCES`` stays as explicit override; whatever
is not paired gets no target (fail closed)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import catalog_support as cs
from cryptography.hazmat.primitives.asymmetric import ec
from papaia_kit.catalog import parse_services
from test_exchange import REQ, FakeIdp, Vault, _exchange, sync
from test_oidc import token

from papaia_flow_contract import link
from papaia_flow_contract.context import ContextAssertions
from papaia_flow_services import names, platform_catalog, wiring
from papaia_flow_services.exchange import StepAuth

ENGINE = names.ENGINE


def _targets(*entries: dict[str, Any], client: str = ENGINE) -> dict[str, str]:
    return platform_catalog.run_token_targets(parse_services(cs.services(*entries)), client)


def _paired(entry_id: str, **extra: Any) -> dict[str, Any]:
    return cs.entry(entry_id, azp=[ENGINE], **extra)


# -- derivation from the catalog ---------------------------------------------------


def test_a_confirmed_pairing_of_flow_engine_makes_the_entry_a_target() -> None:
    """FLO-67-A1: the link of the entry with the entry's audience."""
    targets = _targets(
        _paired("qdrant.search", audience="mcp-qdrant"),
        cs.entry("probe.items", azp=["papaia-studio-gateway"]),
    )
    assert targets == {"qdrant_search": "mcp-qdrant"}


def test_an_entry_without_a_pairing_of_flow_engine_is_no_target() -> None:
    """Fail closed: no ``azp``, an empty one, or one without Flow's client."""
    assert _targets(cs.entry("probe.items")) == {}
    assert _targets(cs.entry("probe.items", azp=[])) == {}
    assert _targets(cs.entry("probe.items", azp=["assist-gate", "flow-console"])) == {}


def test_an_add_on_cannot_make_itself_a_target_by_serving_persons() -> None:
    """ADR 0056: ``identity: person`` alone is the add-on's own declaration."""
    assert _targets(cs.entry("probe.items", identity=["person", "service"])) == {}


def test_only_entries_with_actions_for_persons_are_targets() -> None:
    services_only = _paired("probe.service", identity=["service"])
    no_actions = _paired("probe.events", operations=[])
    assert _targets(services_only, no_actions) == {}


def test_the_own_audiences_of_flow_are_never_a_target() -> None:
    own = [
        _paired("flow.runs", provider="papaia-flow", kind="rest", audience=names.API),
        _paired("flow.use", provider="papaia-flow", audience=names.USE),
    ]
    assert _targets(*own) == {}


def test_entries_that_share_a_link_name_give_no_target() -> None:
    """ADR 0136 rule 2: such ids are refused, never merged."""
    a = _paired("probe.items", audience="mcp-probe")
    b = _paired("probe_items", audience="mcp-other")
    assert _targets(a, b) == {}
    # Also when only one of them is paired: the link has no declaration.
    assert _targets(a, cs.entry("probe_items", audience="mcp-other")) == {}


def test_the_exchanging_client_of_the_installation_is_looked_for() -> None:
    entry = cs.entry("probe.items", azp=["flow-engine-test"])
    assert _targets(entry) == {}
    assert _targets(entry, client="flow-engine-test") == {"probe_items": "mcp-probe"}


# -- the live set of flow-control --------------------------------------------------


def _env(path: Path, **extra: str) -> dict[str, str]:
    return {"FLOW_PLATFORM_CATALOG": str(path), **extra}


def test_the_targets_follow_the_catalog_without_a_restart(tmp_path: Path) -> None:
    """FLO-67-A2: a new pairing reaches Flow with the next render, a revoked
    one leaves it the same way; a file that is not valid changes nothing."""
    path = tmp_path / "platform" / "services.json"
    auth = wiring.step_auth(_env(path), None)
    # Not rendered yet: nothing is known, nothing is a target.
    assert dict(auth.resources) == {}
    assert "probe_items" not in auth.resources
    cs.write(path, cs.entry("probe.items"))
    assert dict(auth.resources) == {}
    cs.write(path, _paired("probe.items"))
    assert auth.resources.get("probe_items") == "mcp-probe"
    assert "probe_items" in auth.resources
    path.write_bytes(b"not json")
    assert dict(auth.resources) == {"probe_items": "mcp-probe"}
    cs.write(path, cs.entry("probe.items"))
    assert auth.resources.get("probe_items") is None
    assert len(auth.resources) == 0


def test_the_setting_is_an_explicit_override(tmp_path: Path) -> None:
    """FLO-67-A3: ``FLOW_OIDC_RESOURCES`` wins for every provider it names and
    keeps providers that are no link."""
    path = cs.write(
        tmp_path / "services.json",
        _paired("probe.items"),
        _paired("probe.more", audience="mcp-more"),
    )
    env = _env(path, FLOW_OIDC_RESOURCES="probe_items=mcp-override, sql=provider-sql")
    auth = wiring.step_auth(env, None)
    assert dict(auth.resources) == {
        "probe_items": "mcp-override",
        "probe_more": "mcp-more",
        "sql": "provider-sql",
    }


def test_without_a_catalog_only_the_setting_counts() -> None:
    auth = wiring.step_auth({"FLOW_OIDC_RESOURCES": "sql=provider-sql"}, None)
    assert dict(auth.resources) == {"sql": "provider-sql"}


def test_the_exchanging_client_comes_from_its_setting(tmp_path: Path) -> None:
    path = cs.write(tmp_path / "services.json", cs.entry("probe.items", azp=["flow-engine-b"]))
    assert dict(wiring.step_auth(_env(path), None).resources) == {}
    auth = wiring.step_auth(_env(path, FLOW_IDP_CLIENT_ID="flow-engine-b"), None)
    assert dict(auth.resources) == {"probe_items": "mcp-probe"}


def test_without_token_exchange_no_target_is_derived(tmp_path: Path) -> None:
    """ADR 0140: an identity provider that exchanges no token gives no
    person a token, whatever the catalog says."""
    path = cs.write(tmp_path / "services.json", _paired("probe.items"))
    env = _env(path, FLOW_OIDC_TOKEN_EXCHANGE="off", FLOW_OIDC_RESOURCES="sql=provider-sql")
    assert dict(wiring.step_auth(env, None).resources) == {"sql": "provider-sql"}


# -- what a step receives ----------------------------------------------------------


def _auth(path: Path, idp: FakeIdp, vault: Vault) -> StepAuth:
    auth = wiring.step_auth(_env(path), None)
    auth.exchange = _exchange(idp)
    auth.assertions = ContextAssertions(
        ec.generate_private_key(ec.SECP256R1()), "ctx-1", "urn:flow:test", "dev"
    )
    auth.vault = vault
    return auth


@sync
async def test_a_person_step_on_a_paired_entry_gets_a_token_for_its_audience(
    tmp_path: Path,
) -> None:
    """FLO-67-A1: the step searches as the delegating person; the token is
    exchanged for exactly the entry's audience."""
    path = cs.write(tmp_path / "services.json", _paired("qdrant.search", audience="mcp-qdrant"))
    # The provider as a step of the link carries it: the registry name of the
    # link manifest, not the link name.
    (name, found), *_ = platform_catalog.offered(
        parse_services(cs.services(_paired("qdrant.search", audience="mcp-qdrant")))
    )
    assert found[1] is not None
    provider = link.manifest_of(name, found[0], found[1])["metadata"]["name"]
    idp = FakeIdp()
    idp.issue(sub="u-1", aud="mcp-qdrant")
    subject = token(sub="u-1", azp=ENGINE)
    got = await _auth(path, idp, Vault(subject)).for_step(
        provider=provider, trust="addon", run_as={"mode": "caller"}, **REQ
    )
    assert got.refused is None and got.token is not None and got.context is not None
    assert idp.requests[0]["audience"] == "mcp-qdrant"
    assert idp.requests[0]["subject_token"] == subject


@sync
async def test_a_step_on_an_unpaired_entry_asks_for_no_token(tmp_path: Path) -> None:
    path = cs.write(tmp_path / "services.json", cs.entry("qdrant.search", audience="mcp-qdrant"))
    idp = FakeIdp()
    got = await _auth(path, idp, Vault(token(sub="u-1", azp=ENGINE))).for_step(
        provider="qdrant_search", trust="addon", run_as={"mode": "caller"}, **REQ
    )
    assert (got.token, got.context, got.refused) == (None, None, None)
    assert idp.requests == []
