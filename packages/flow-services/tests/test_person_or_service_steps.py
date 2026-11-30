"""Steps read and write as the person or as the declared service account,
against stand-ins of two target systems (P19, P20; FL-14, FL-15;
FLO-27-A1/A2/A3/A6; ADR 0152).

K1 stands in for a document store (Paperless MCP), K2 for a vector store
(Qdrant MCP). Each checks the presented token itself: exactly its own
audience, no administration role, the person or the service account the
token names. Flow gets every token from the IdP stand-in per step; nothing
is passed through. No database and no network.
"""

from __future__ import annotations

import asyncio
import time
import urllib.parse
from dataclasses import dataclass, field
from typing import Any

import httpx
import pytest
from cryptography.hazmat.primitives.asymmetric import ec
from test_exchange import TOKEN_URL, _claims, _lookup
from test_oidc import ISSUER, token

from papaia_flow_contract.context import ContextAssertions
from papaia_flow_engine.retry import Action, decide
from papaia_flow_sdk import ActionFailure
from papaia_flow_services.exchange import (
    TOKEN_EXCHANGE,
    IdentityKey,
    KeycloakExchange,
    StepAuth,
    StepCredentials,
)
from papaia_flow_services.oidc import ADMIN_ROLES, OidcVerifier, TokenError
from papaia_flow_services.worker import TARGET_FORBIDDEN, answer_result

ANNA, CEM = "sub-anna", "sub-cem"
D1 = "svc-flow-d1"
K1, K2 = "paperless-mcp", "qdrant-mcp"
RESOURCES = {"paperless": K1, "qdrant": K2}
ENGINE = "flow-engine"


class Idp:
    """Token endpoint of the stand-in IdP: a token exchange gives a token of
    the subject's person for exactly the asked audience, client credentials
    one of the client. ``extra`` adds claims to model a faulty IdP."""

    def __init__(self) -> None:
        self.requests: list[dict[str, str]] = []
        self.extra: dict[str, Any] = {}

    def handler(self, request: httpx.Request) -> httpx.Response:
        form = dict(urllib.parse.parse_qsl(request.content.decode()))
        self.requests.append(form)
        now = int(time.time())
        claims: dict[str, Any] = {"exp": now + 240, "iat": now, "realm_access": {"roles": []}}
        if form["grant_type"] == TOKEN_EXCHANGE:
            claims |= {"aud": form["audience"], "sub": _claims(form["subject_token"])["sub"]}
            claims |= {"azp": ENGINE}
        else:
            client = form["client_id"]
            claims |= {"aud": form["scope"], "sub": f"service-account-{client}"}
            claims |= {"azp": client, "client_id": client}
        claims |= self.extra
        return httpx.Response(200, json={"access_token": token(**claims), "token_type": "Bearer"})


class Delegations:
    """Redemption of the delegation flow.run: a fresh own token of
    flow-engine for the person of the run (FL-15)."""

    def __init__(self, persons: dict[int, str]) -> None:
        self.persons = persons

    async def subject(self, run_id: int, audience: str) -> str:
        del audience
        return token(azp=ENGINE, aud=None, sub=self.persons[run_id])


@dataclass
class Target:
    """A target system with its own rights: ``readers``/``writers`` per
    subject. It verifies every token and records what was presented."""

    audience: str
    documents: dict[str, str]
    readers: dict[str, set[str]]
    writers: set[str]
    presented: list[dict[str, Any]] = field(default_factory=list)
    entries: list[dict[str, str]] = field(default_factory=list)

    async def _who(self, bearer: str) -> str:
        try:
            principal = await OidcVerifier(ISSUER, self.audience, _lookup).verify(bearer)
        except TokenError as exc:
            raise ActionFailure("auth", str(exc)) from exc
        claims = _claims(bearer)
        self.presented.append(claims)
        if claims["aud"] not in (self.audience, [self.audience]):
            raise ActionFailure("auth", "more than one audience")
        if set(claims.get("realm_access", {}).get("roles", [])) & ADMIN_ROLES:
            raise ActionFailure("forbidden", "administration role")
        return principal.subject

    async def read(self, bearer: str, doc: str) -> str:
        who = await self._who(bearer)
        if doc not in self.readers.get(who, set()):
            # A document the caller may not read does not exist for them.
            raise ActionFailure("not_found", "no such document")
        return self.documents[doc]

    async def write(self, bearer: str, text: str) -> dict[str, str]:
        who = await self._who(bearer)
        if who not in self.writers:
            raise ActionFailure("forbidden", "no write right")
        entry = {"text": text, "author": who}
        self.entries.append(entry)
        return entry

    async def direct(self, subject: str, doc: str) -> str | ActionFailure:
        """What ``subject`` gets when asking the target itself."""
        if doc not in self.readers.get(subject, set()):
            return ActionFailure("not_found", "no such document")
        return self.documents[doc]


def _k1() -> Target:
    return Target(
        K1,
        documents={"X": "contract X"},
        readers={ANNA: {"X"}, CEM: set(), f"service-account-{D1}": {"X"}},
        writers={f"service-account-{D1}"},
    )


def _k2() -> Target:
    return Target(K2, documents={}, readers={}, writers={ANNA})


RUNS = {1: ANNA, 2: CEM}


def _auth(idp: Idp, identities: dict[str, IdentityKey] | None = None) -> StepAuth:
    exchange = KeycloakExchange(
        token_url=TOKEN_URL,
        issuer=ISSUER,
        client_id=ENGINE,
        client_key=ec.generate_private_key(ec.SECP256R1()),
        kid="flow-engine-1",
        keys=_lookup,
        http=httpx.AsyncClient(transport=httpx.MockTransport(idp.handler)),
        identity_keys=identities
        if identities is not None
        else {D1: IdentityKey(ec.generate_private_key(ec.SECP256R1()), "d1-1")},
    )
    auth = StepAuth(
        RESOURCES,
        exchange,
        ContextAssertions(ec.generate_private_key(ec.SECP256R1()), "ctx-1", "urn:flow:t", "dev"),
        None,
    )
    auth.delegations = Delegations(RUNS)  # type: ignore[assignment]
    return auth


def _run_as(run_id: int) -> tuple[dict[str, Any], tuple[str, str]]:
    if run_id in RUNS:
        return {"mode": "caller"}, ("person", RUNS[run_id])
    return {"mode": "service", "identity": D1}, ("service", D1)


async def _step(auth: StepAuth, run_id: int, provider: str, effect: str) -> StepCredentials:
    run_as, identity = _run_as(run_id)
    return await auth.for_step(
        provider=provider,
        trust="platform",
        run_as=run_as,
        run_id=run_id,
        workflow="read-and-file",
        digest="sha256:" + "a" * 64,
        scope=f"tool:{provider}/{effect}:{effect}",
        until=time.time() + 60,
        identity=identity,
    )


def _failed(exc: ActionFailure) -> dict[str, Any]:
    """The answer of a provider that raised ``exc`` (AR-57)."""
    return {"status": "failed", "error": {"class": exc.error_class, "message": str(exc)}}


# -- P19: as the person ---------------------------------------------------------------------


def test_annas_run_reads_x_and_cems_run_gets_what_cem_gets_directly() -> None:
    """FLO-27-A1: the same step once as Anna, once as Cem."""

    async def body() -> None:
        idp, k1 = Idp(), _k1()
        auth = _auth(idp)
        anna = await _step(auth, 1, "paperless", "read")
        assert anna.token is not None
        assert await k1.read(anna.token, "X") == "contract X"
        cem = await _step(auth, 2, "paperless", "read")
        assert cem.token is not None
        with pytest.raises(ActionFailure) as seen:
            await k1.read(cem.token, "X")
        direct = await k1.direct(CEM, "X")
        assert isinstance(direct, ActionFailure)
        assert seen.value.error_class == direct.error_class == "not_found"
        # Cem's run never held a token that could see X.
        assert [c["sub"] for c in k1.presented] == [ANNA, CEM]

    asyncio.run(body())


def test_annas_write_names_her_and_her_token_carries_only_k2() -> None:
    """FLO-27-A2: the entry names Anna; the token at K2 has the audience of
    K2 alone and Anna's person id."""

    async def body() -> None:
        idp, k2 = Idp(), _k2()
        auth = _auth(idp)
        step = await _step(auth, 1, "qdrant", "write")
        assert step.token is not None and step.context is not None
        entry = await k2.write(step.token, "note")
        assert entry["author"] == ANNA
        (claims,) = k2.presented
        assert claims["aud"] == K2
        assert claims["sub"] == ANNA
        assert claims["azp"] == ENGINE
        # One exchange of an own token of flow-engine, asked for K2 only.
        (form,) = idp.requests
        assert form["grant_type"] == TOKEN_EXCHANGE
        assert form["audience"] == form["scope"] == K2
        assert _claims(form["subject_token"])["azp"] == ENGINE

    asyncio.run(body())


def test_cems_refused_write_ends_in_plain_words_without_another_identity() -> None:
    """FLO-27-A3: K2 refuses Cem; the run ends with FLOW-TARGET-FORBIDDEN
    ("keine Berechtigung im Zielsystem") and nothing is tried as anyone else."""

    async def body() -> None:
        idp, k2 = Idp(), _k2()
        auth = _auth(idp)
        step = await _step(auth, 2, "qdrant", "write")
        assert step.token is not None
        with pytest.raises(ActionFailure) as refused:
            await k2.write(step.token, "note")
        result = answer_result(_failed(refused.value))
        # Forbidden is final: the engine fails the step and never repeats it.
        assert decide(result.outcome, "idempotent", 1, 5) is Action.FAIL
        assert result.output["class"] == "forbidden"
        assert result.output["code"] == TARGET_FORBIDDEN == "FLOW-TARGET-FORBIDDEN"
        assert k2.entries == []
        # Exactly one token was asked for, for Cem; no service account, no other person.
        assert len(idp.requests) == 1
        assert idp.requests[0]["grant_type"] == TOKEN_EXCHANGE
        assert {c["sub"] for c in k2.presented} == {CEM}

    asyncio.run(body())


def test_a_delegation_that_yields_another_person_is_refused() -> None:
    """The token of a person step names the person of the run, or no call
    is made: a mixed-up redemption never acts as someone else."""

    async def body() -> None:
        idp = Idp()
        auth = _auth(idp)
        auth.delegations = Delegations({1: CEM, 2: CEM})  # type: ignore[assignment]
        step = await _step(auth, 1, "paperless", "read")
        assert step.token is None
        assert step.refused == "token"

    asyncio.run(body())


class Custody:
    """The custody of the start token (no delegation configured)."""

    def __init__(self, persons: dict[int, str]) -> None:
        self.persons = persons

    async def subject(self, run_id: int) -> str | None:
        return token(azp=ENGINE, aud=None, sub=self.persons[run_id])


def test_without_the_delegation_a_token_of_another_person_is_refused_too() -> None:
    """Defence in depth: the start token of the run's custody names another
    person (a mixed-up record): no call is made as that person."""

    async def body() -> None:
        auth = _auth(Idp())
        auth.delegations = None
        auth.vault = Custody({1: CEM})
        refused = await _step(auth, 1, "paperless", "read")
        assert (refused.token, refused.refused) == (None, "token")
        auth.vault = Custody({1: ANNA})
        ok = await _step(auth, 1, "paperless", "read")
        assert ok.token is not None and ok.refused is None

    asyncio.run(body())


# -- P20: as the declared service account ---------------------------------------------------


def test_d1_writes_in_k1_as_d1_with_its_own_client() -> None:
    """FLO-27-A4 (step part): the run writes in K1 as D1."""

    async def body() -> None:
        idp = Idp()
        k1 = _k1()
        auth = _auth(idp)
        step = await _step(auth, 3, "paperless", "write")
        assert step.token is not None
        entry = await k1.write(step.token, "filed")
        assert entry["author"] == f"service-account-{D1}"
        (form,) = idp.requests
        assert form["grant_type"] == "client_credentials"
        assert form["client_id"] == D1
        assert form["scope"] == K1
        assert "subject_token" not in form  # no person token goes along
        (claims,) = k1.presented
        assert claims["azp"] == D1 and claims["aud"] == K1

    asyncio.run(body())


def test_a_service_token_of_another_client_is_refused() -> None:
    """A token for D1 must be issued to D1; any other client gets no call."""

    async def body() -> None:
        idp = Idp()
        idp.extra = {"azp": "svc-flow-other", "client_id": "svc-flow-other"}
        step = await _step(_auth(idp), 3, "paperless", "write")
        assert step.token is None and step.refused == "token"

    asyncio.run(body())


def test_a_run_identity_that_differs_from_run_as_gets_no_token() -> None:
    """The run record decides: a step whose ``run_as`` names another
    service account than the run gets no token."""

    async def body() -> None:
        idp = Idp()
        auth = _auth(idp)
        step = await auth.for_step(
            provider="paperless",
            trust="platform",
            run_as={"mode": "service", "identity": D1},
            run_id=3,
            workflow="w",
            digest="sha256:" + "a" * 64,
            scope="tool:paperless/write:write",
            until=time.time() + 60,
            identity=("service", "svc-flow-other"),
        )
        assert step.refused == "identity"
        assert idp.requests == []
        person = await auth.for_step(
            provider="paperless",
            trust="platform",
            run_as={"mode": "caller"},
            run_id=1,
            workflow="w",
            digest="sha256:" + "a" * 64,
            scope="tool:paperless/read:read",
            until=time.time() + 60,
            identity=("service", D1),
        )
        assert person.refused == "identity"
        assert idp.requests == []

    asyncio.run(body())


# -- FLO-27-A6: every call of a run ---------------------------------------------------------


@pytest.mark.parametrize(
    "extra",
    [
        {"aud": [K1, K2]},
        {"realm_access": {"roles": ["flow-admin"]}},
        {"realm_access": {"roles": ["papaia-admin"]}},
    ],
)
@pytest.mark.parametrize("run_id", [1, 3])
def test_no_call_carries_two_audiences_or_an_administration_role(
    extra: dict[str, Any], run_id: int
) -> None:
    async def body() -> None:
        idp = Idp()
        idp.extra = extra
        step = await _step(_auth(idp), run_id, "paperless", "read")
        assert step.token is None and step.refused == "token"

    asyncio.run(body())


def test_all_calls_of_a_run_carry_one_audience_and_no_administration_role() -> None:
    async def body() -> None:
        idp = Idp()
        auth = _auth(idp)
        k1, k2 = _k1(), _k2()
        await k1.read((await _step(auth, 1, "paperless", "read")).token or "", "X")
        await k2.write((await _step(auth, 1, "qdrant", "write")).token or "", "a")
        await k1.write((await _step(auth, 3, "paperless", "write")).token or "", "b")
        for claims in k1.presented + k2.presented:
            assert isinstance(claims["aud"], str)
            assert not set(claims["realm_access"]["roles"]) & ADMIN_ROLES

    asyncio.run(body())
