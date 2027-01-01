"""REST operations of an entry that offers service identities only (ADR
0239): the derived action names the audience, the entry's callers decide
which service account gets a token and may call, and every other run, a
person's or a test run's, stays refused. Unit tests first, then the registry
against a database (``FLOW_TEST_DSN``)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import catalog_support as cs
import pytest
from api_support import api_rig
from cryptography.hazmat.primitives.asymmetric import ec
from engine_support import dsn, run  # noqa: F401 - fixture
from link_support import write_addon
from papaia_kit import catalog as kit
from papaia_kit.catalog import parse_services
from test_catalog_rest_links import _approve, _links, _paths
from test_exchange import REQ, FakeIdp, _exchange, sync

from papaia_flow_contract import link
from papaia_flow_contract.context import ContextAssertions
from papaia_flow_services import links, names, platform_catalog, wiring
from papaia_flow_services.exchange import StepAuth

ACCOUNT = "svc-flow-demo"  # the account the test exchange holds a key for
ENTRY = "mail.api"
PROVIDER = "mail_api"
AUDIENCE = "papaia-mail"


def _entry(entry_id: str = ENTRY, **extra: Any) -> dict[str, Any]:
    """An entry of kind ``rest`` that offers service identities only."""
    given: dict[str, Any] = {"identity": ["service"], "audience": AUDIENCE, "azp": [ACCOUNT]}
    return cs.rest_entry(entry_id, **(given | extra))


def _catalog(*entries: dict[str, Any]) -> kit.Catalog:
    return parse_services(cs.services(*entries))


# -- the catalog ------------------------------------------------------------------------


def _audience_of(entry: dict[str, Any], capability: str = "list_tasks") -> str | None:
    found, reason = platform_catalog.declaration("mail-api", _catalog(entry).entries[entry["id"]])
    assert reason == "" and found is not None
    (action,) = [a for a in found["actions"] if a["name"] == capability]
    audience = action.get("audience")
    return audience if isinstance(audience, str) else None


def test_a_service_only_entry_of_rest_operations_carries_its_audience() -> None:
    assert _audience_of(_entry()) == AUDIENCE
    assert _audience_of(_entry(), "assign_entry") == AUDIENCE


def test_the_audience_is_no_part_of_the_declaration_of_an_entry_with_tool_calls() -> None:
    """One call of a bridge is checked against one audience: an entry that
    also declares tool calls keeps its secret and gets no run token."""
    mixed = _entry(operations=[*_entry()["operations"], cs.operation("read_item", "read")])
    assert _audience_of(mixed) is None


def test_the_declaration_of_a_person_entry_is_what_it_was() -> None:
    assert _audience_of(cs.rest_entry(ENTRY)) == "papaia-apps"
    # An entry that offers persons too stays a person's entry.
    both = cs.rest_entry(ENTRY, identity=["person", "service"])
    declared, _ = platform_catalog.declaration("mail-api", _catalog(both).entries[ENTRY])
    assert declared is not None
    assert {a["identity"] for a in declared["actions"]} == {"person"}


def _targets(*entries: dict[str, Any]) -> dict[str, tuple[str, frozenset[str]]]:
    return platform_catalog.service_targets(_catalog(*entries))


def test_a_service_only_entry_names_its_audience_and_its_callers() -> None:
    assert _targets(_entry(azp=[ACCOUNT, "svc-flow-other"])) == {
        PROVIDER: (AUDIENCE, frozenset({ACCOUNT, "svc-flow-other"}))
    }
    # No pairing rendered: the entry admits nobody.
    assert _targets(_entry(azp=[])) == {PROVIDER: (AUDIENCE, frozenset())}


@pytest.mark.parametrize(
    "extra",
    [
        {"identity": ["person", "service"]},
        {"identity": ["person"]},
        {"identity": ["service", "person"]},
        {"audience": names.API},
        {"operations": [cs.operation("read_item", "read")]},
    ],
)
def test_every_other_entry_is_no_service_target(extra: dict[str, Any]) -> None:
    assert _targets(_entry(**extra)) == {}


def test_ids_that_share_a_link_name_give_no_service_target() -> None:
    assert _targets(_entry("mail.api"), _entry("mail_api", audience="papaia-other")) == {}


def test_the_service_targets_are_no_run_token_targets() -> None:
    """The shared map of providers and audiences stays as it was: it has no
    account, so an entry in it would give every account a token."""
    assert platform_catalog.run_token_targets(_catalog(_entry()), names.ENGINE) == {}


# -- the run token -----------------------------------------------------------------------


def _auth(path: Path, idp: FakeIdp, **env: str) -> StepAuth:
    auth = wiring.step_auth({"FLOW_PLATFORM_CATALOG": str(path), **env}, None)
    auth.exchange = _exchange(idp)
    auth.assertions = ContextAssertions(
        ec.generate_private_key(ec.SECP256R1()), "ctx-1", "urn:flow:test", "dev"
    )
    return auth


def _issue(idp: FakeIdp) -> None:
    idp.issue(sub="sa-1", aud=AUDIENCE, client_id=ACCOUNT)


@sync
async def test_an_admitted_account_gets_its_own_token_for_the_audience(tmp_path: Path) -> None:
    path = cs.write(tmp_path / "services.json", _entry())
    idp = FakeIdp()
    _issue(idp)
    got = await _auth(path, idp).for_step(
        provider=PROVIDER,
        trust="addon",
        run_as={"mode": "service", "identity": ACCOUNT},
        service_entries=True,
        **REQ,
    )
    assert got.refused is None and got.token is not None and got.context is not None
    (request,) = idp.requests
    assert request["grant_type"] == "client_credentials"
    assert AUDIENCE in request["scope"]


@sync
async def test_an_account_the_entry_does_not_admit_gets_no_token(tmp_path: Path) -> None:
    path = cs.write(tmp_path / "services.json", _entry(azp=["svc-flow-other"]))
    idp = FakeIdp()
    _issue(idp)
    got = await _auth(path, idp).for_step(
        provider=PROVIDER,
        trust="addon",
        run_as={"mode": "service", "identity": ACCOUNT},
        service_entries=True,
        **REQ,
    )
    assert (got.token, got.context, got.refused) == (None, None, None)
    assert idp.requests == []


@sync
async def test_a_person_run_gets_no_token_for_such_an_entry(tmp_path: Path) -> None:
    path = cs.write(tmp_path / "services.json", _entry(azp=[ACCOUNT, names.ENGINE]))
    idp = FakeIdp()
    _issue(idp)
    for run_as in ({"mode": "caller"}, {"mode": "owner"}, {"mode": "caller", "identity": ACCOUNT}):
        got = await _auth(path, idp).for_step(
            provider=PROVIDER, trust="addon", run_as=run_as, service_entries=True, **REQ
        )
        assert (got.token, got.context, got.refused) == (None, None, None)
    assert idp.requests == []


@sync
async def test_a_person_entry_keeps_its_token_rules(tmp_path: Path) -> None:
    """An entry that offers persons is a target of the pairing with
    flow-engine only; the account named among its callers changes nothing."""
    entry = cs.rest_entry(ENTRY, identity=["person", "service"], azp=[ACCOUNT])
    path = cs.write(tmp_path / "services.json", entry)
    idp = FakeIdp()
    _issue(idp)
    got = await _auth(path, idp).for_step(
        provider=PROVIDER,
        trust="addon",
        run_as={"mode": "service", "identity": ACCOUNT},
        service_entries=True,
        **REQ,
    )
    assert (got.token, got.refused) == (None, None)
    assert idp.requests == []


@sync
async def test_a_call_that_forgets_the_parameter_gets_no_such_token(tmp_path: Path) -> None:
    """ADR 0239: the entries that offer service identities only are included
    by the claim of a step, after the link gate, and by nobody else: a
    delivery, a compensation or a caller added later gets no token."""
    path = cs.write(tmp_path / "services.json", _entry())
    idp = FakeIdp()
    _issue(idp)
    run_as = {"mode": "service", "identity": ACCOUNT}
    auth = _auth(path, idp)
    forgot = await auth.for_step(provider=PROVIDER, trust="addon", run_as=run_as, **REQ)
    denied = await auth.for_step(
        provider=PROVIDER, trust="addon", run_as=run_as, service_entries=False, **REQ
    )
    for got in (forgot, denied):
        assert (got.token, got.context, got.refused) == (None, None, None)
    assert idp.requests == []


@sync
async def test_a_test_run_never_gets_such_a_token(tmp_path: Path) -> None:
    path = cs.write(tmp_path / "services.json", _entry())
    idp = FakeIdp()
    _issue(idp)
    auth = _auth(path, idp)
    got = await auth.for_trial(
        "t-1",
        provider=PROVIDER,
        trust="addon",
        identity=("service", ACCOUNT),
        workflow="w",
        digest="sha256:abc",
        scope="tool:mail_api/list_tasks:read",
        until=REQ["until"],
    )
    assert (got.token, got.context) == (None, None)
    assert idp.requests == []


@sync
async def test_the_setting_for_resources_does_not_admit_an_account(tmp_path: Path) -> None:
    """``FLOW_OIDC_RESOURCES`` names providers and audiences, no accounts."""
    path = cs.write(tmp_path / "services.json", _entry(azp=["svc-flow-other"]))
    auth = _auth(path, FakeIdp(), FLOW_OIDC_RESOURCES=f"{PROVIDER}={AUDIENCE}")
    assert auth.service_targets is not None
    assert not auth.service_targets.admits(PROVIDER, ACCOUNT)


def test_without_token_exchange_no_service_target_is_read(tmp_path: Path) -> None:
    path = cs.write(tmp_path / "services.json", _entry())
    env = {"FLOW_PLATFORM_CATALOG": str(path), "FLOW_OIDC_TOKEN_EXCHANGE": "off"}
    assert wiring.service_targets(env) is None
    assert wiring.service_targets({}) is None


def test_the_targets_follow_the_catalog_without_a_restart(tmp_path: Path) -> None:
    path = tmp_path / "platform" / "services.json"
    targets = wiring.service_targets({"FLOW_PLATFORM_CATALOG": str(path)})
    assert targets is not None
    assert not targets.admits(PROVIDER, ACCOUNT)
    cs.write(path, _entry())
    assert targets.admits(PROVIDER, ACCOUNT)
    assert not targets.admits(PROVIDER, "svc-flow-other")
    assert not targets.admits(PROVIDER, "")
    cs.write(path, _entry(azp=[]))
    assert not targets.admits(PROVIDER, ACCOUNT)


def test_a_catalog_that_went_bad_or_away_admits_nobody(tmp_path: Path) -> None:
    """ADR 0239: unlike the other readings, this one keeps no last valid
    state; a caller the core withdrew never keeps a token."""
    path = tmp_path / "platform" / "services.json"
    cs.write(path, _entry())
    targets = wiring.service_targets({"FLOW_PLATFORM_CATALOG": str(path)})
    assert targets is not None and targets.admits(PROVIDER, ACCOUNT)
    path.write_bytes(b"not json")
    assert not targets.admits(PROVIDER, ACCOUNT)
    assert targets.get(PROVIDER) is None
    cs.write(path, _entry())
    assert targets.admits(PROVIDER, ACCOUNT)
    path.unlink()
    assert not targets.admits(PROVIDER, ACCOUNT)


# -- the audience belongs to the entry ---------------------------------------------------


def test_an_audience_another_entry_names_is_no_service_target() -> None:
    other = cs.entry("probe.items", audience=AUDIENCE)
    assert _targets(_entry(), other) == {}


def test_an_audience_the_register_lists_for_another_module_is_no_service_target() -> None:
    """``mcp-qdrant`` is registered for the search server's repository: an
    entry of another module cannot take it."""
    taken = _entry("mail.api", audience="mcp-qdrant", provider="mail")
    assert _targets(taken) == {}
    own = _entry("qdrant.api", audience="mcp-qdrant", provider="qdrant-mcp-rbac")
    assert _targets(own) == {"qdrant_api": ("mcp-qdrant", frozenset({ACCOUNT}))}


# -- the gate: one test for each condition ------------------------------------------------


def _gate(**overrides: Any) -> bool:
    """``Links._service_call`` with every condition met, less what the test
    takes away; the catalog lookup is a stand-in that admits every account."""
    given: dict[str, Any] = {
        "action": {"identity": "service", "audience": AUDIENCE, "via": "rest"},
        "mode": "service",
        "identity": ACCOUNT,
        "admits": True,
    }
    given |= overrides
    registry = links.Links(None, None)  # type: ignore[arg-type]
    registry.admits = lambda _provider, _account: given["admits"]
    return registry._service_call(  # noqa: SLF001
        PROVIDER, given["action"], given["mode"], given["identity"]
    )


def test_the_gate_opens_when_every_condition_holds() -> None:
    assert _gate() is True


def test_the_gate_wants_an_action_of_service_identities_only() -> None:
    assert _gate(action={"identity": "person", "audience": AUDIENCE, "via": "rest"}) is False


def test_the_gate_wants_an_audience() -> None:
    assert _gate(action={"identity": "service", "via": "rest"}) is False


def test_the_gate_wants_a_step_that_runs_as_service() -> None:
    assert _gate(mode="caller") is False
    assert _gate(mode="owner") is False


def test_the_gate_wants_the_account_of_the_run() -> None:
    assert _gate(identity="") is False


def test_the_gate_wants_the_entry_to_admit_the_account() -> None:
    assert _gate(admits=False) is False


def test_the_gate_is_closed_until_the_catalog_is_wired() -> None:
    registry = links.Links(None, None)  # type: ignore[arg-type]
    action = {"identity": "service", "audience": AUDIENCE, "via": "rest"}
    assert registry._service_call(PROVIDER, action, "service", ACCOUNT) is False  # noqa: SLF001


def _admit(r: Any, catalog: Path) -> None:
    targets = platform_catalog.ServiceTargets(platform_catalog.PlatformCatalog(catalog))
    _links(r).admits = targets.admits


def test_the_registry_lets_an_admitted_account_call_and_nobody_else(  # noqa: PLR0915
    dsn: str,  # noqa: F811
    tmp_path: Path,
) -> None:
    async def body() -> None:
        async with api_rig(dsn) as r:
            catalog = cs.write(tmp_path / "platform" / "services.json", _entry())
            assert await _paths(r, catalog).scan() == {"link.proposed": 1}
            await _approve(r, "mail-api")
            _admit(r, catalog)
            refusal = _links(r).refusal
            for capability in ("list_tasks", "assign_entry"):
                assert (
                    await refusal(PROVIDER, capability, "internal", "service", identity=ACCOUNT)
                    == ""
                )
            other = "svc-flow-other"
            # The entry admits the account of another run no more than a run as a person.
            assert (
                await refusal(PROVIDER, "list_tasks", "internal", "service", identity=other)
                == "link_person"
            )
            assert (
                await refusal(PROVIDER, "list_tasks", "internal", "caller", identity=ACCOUNT)
                == "link_person"
            )
            assert (
                await refusal(PROVIDER, "list_tasks", "internal", "owner", identity=ACCOUNT)
                == "link_person"
            )
            # Without the account the call is refused as it was: this is also the
            # call of a test run's read, which names none.
            assert await refusal(PROVIDER, "list_tasks", "internal", "service") == "link_person"
            # The data class limit holds as for every action.
            assert (
                await refusal(PROVIDER, "assign_entry", "confidential", "service", identity=ACCOUNT)
                == "link_data_class"
            )
            # Pairings withdrawn: the next call is refused without a new approval.
            cs.write(catalog, _entry(azp=[]))
            assert (
                await refusal(PROVIDER, "list_tasks", "internal", "service", identity=ACCOUNT)
                == "link_person"
            )

    run(body())


def test_an_entry_that_offers_persons_stays_person_only_whoever_it_admits(
    dsn: str,  # noqa: F811
    tmp_path: Path,
) -> None:
    async def body() -> None:
        async with api_rig(dsn) as r:
            entry = cs.rest_entry(
                identity=["person", "service"], azp=[names.ENGINE, ACCOUNT], audience=AUDIENCE
            )
            catalog = cs.write(tmp_path / "platform" / "services.json", entry)
            await _paths(r, catalog).scan()
            await _approve(r, "apps-api")
            _admit(r, catalog)
            refusal = _links(r).refusal
            assert (
                await refusal("apps_api", "list_tasks", "internal", "service", identity=ACCOUNT)
                == "link_person"
            )
            assert await refusal("apps_api", "list_tasks", "internal", "caller") == ""
            assert await refusal("apps_api", "assign_entry", "personal", "owner") == ""
            assert link.REFUSAL_CODES["link_person"] == "FLOW-LINK-PERSON-ONLY"

    run(body())


# -- one path only -----------------------------------------------------------------------


def test_an_add_on_declaration_with_a_service_audience_is_no_link(tmp_path: Path) -> None:
    """ADR 0239: the schema admits the field, but the run token of a service
    account is for actions derived from the platform catalog only."""
    action = {
        "name": "list_items",
        "version": 1,
        "title": {"de": "Einträge", "en": "Items"},
        "via": "rest",
        "server": "mail-api",
        "method": "GET",
        "path": "/api/v1/items",
        "identity": "service",
        "audience": AUDIENCE,
        "effect": "read",
        "retry": "safe",
        "input_schema": {"type": "object", "additionalProperties": False},
        "output_schema": {"type": "object"},
        "data_class_max": "internal",
    }
    directory = write_addon(
        tmp_path, "mail-api", {"api": 1, "source": "urn:papaia:addon:mail-api", "actions": [action]}
    )
    found = links.read_addon(directory)
    assert found is not None
    assert (found[1], found[2]) == (None, "run_token")
    plain = {k: v for k, v in action.items() if k not in ("audience", "server")}
    plain["base_url"] = "https://mail-gateway:8443"
    plain["secret"] = "api_key"
    directory = write_addon(
        tmp_path, "mail-own", {"api": 1, "source": "urn:papaia:addon:mail-own", "actions": [plain]}
    )
    found = links.read_addon(directory)
    assert found is not None and found[2] == ""


def test_a_stored_declaration_of_another_source_gets_no_call_either(
    dsn: str,  # noqa: F811
    tmp_path: Path,
) -> None:
    async def body() -> None:
        async with api_rig(dsn) as r:
            catalog = cs.write(tmp_path / "platform" / "services.json", _entry())
            await _paths(r, catalog).scan()
            await _approve(r, "mail-api")
            _admit(r, catalog)
            refusal = _links(r).refusal
            assert (
                await refusal(PROVIDER, "list_tasks", "internal", "service", identity=ACCOUNT) == ""
            )
            # The same approved declaration, proposed by anything but the catalog.
            await r.env.pool.execute(
                "UPDATE flow_api.links SET proposed_by = 'P-author' WHERE provider = $1", PROVIDER
            )
            assert (
                await refusal(PROVIDER, "list_tasks", "internal", "service", identity=ACCOUNT)
                == "link_person"
            )

    run(body())
