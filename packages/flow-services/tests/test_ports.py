"""Ports between the core and its IdP adapters (ADR 0109).

The core works against ``StepTokenSource`` and ``DirectorySource``; the
Keycloak adapters implement them, and any other source does as well.
"""

from __future__ import annotations

import asyncio
from typing import Any

import httpx
from cryptography.hazmat.primitives.asymmetric import ec

from papaia_flow_contract.context import ContextAssertions
from papaia_flow_services.directory import DirectorySource, KeycloakDirectory, Person
from papaia_flow_services.exchange import (
    ExchangeError,
    KeycloakExchange,
    StepAuth,
    StepToken,
    StepTokenSource,
)

KEY = ec.generate_private_key(ec.SECP256R1())


class OtherTokens:
    """A token source that is not Keycloak (for example a standalone IdP)."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, ...]] = []

    async def for_caller(self, subject_token: str, audience: str, *, subject: str) -> StepToken:
        self.calls.append(("caller", audience, subject))
        return StepToken("t-caller", subject, 4e9)

    async def for_service(self, identity: str, audience: str) -> StepToken:
        self.calls.append(("service", identity, audience))
        if identity == "refused":
            raise ExchangeError("refused", "test")
        return StepToken("t-service", identity, 4e9)


def _auth(source: StepTokenSource) -> StepAuth:
    return StepAuth(
        resources={"sql": "provider-sql"},
        exchange=source,
        assertions=ContextAssertions(KEY, "c1", "urn:flow", "default"),
        vault=None,
    )


def _step(auth: StepAuth, identity: str) -> Any:
    return asyncio.run(
        auth.for_step(
            provider="sql",
            trust="platform",
            run_as={"mode": "service", "identity": identity},
            run_id=1,
            workflow="w",
            digest="sha256:" + "a" * 64,
            scope="s",
            until=4e9,
        )
    )


def test_keycloak_exchange_is_a_step_token_source() -> None:
    exchange = KeycloakExchange(
        token_url="https://idp/token",
        issuer="https://idp",
        client_id="flow",
        client_key=KEY,
        kid="k",
        keys=lambda _kid: asyncio.sleep(0, None),
        http=httpx.AsyncClient(),
    )
    assert isinstance(exchange, StepTokenSource)


def test_step_auth_works_with_any_step_token_source() -> None:
    source = OtherTokens()
    credentials = _step(_auth(source), "svc-flow-demo")
    assert credentials.token == "t-service"
    assert credentials.context
    assert source.calls == [("service", "svc-flow-demo", "provider-sql")]
    assert _step(_auth(source), "refused").refused == "token"


class OtherDirectory:
    async def listing(self) -> list[Person]:
        return [Person("p-1", "p-1", "ulla", True, ("/ops",))]


def test_keycloak_directory_is_a_directory_source() -> None:
    async def token() -> str:
        return "t"

    reader = KeycloakDirectory(httpx.AsyncClient(), "https://idp/admin/realms/x", token)
    assert isinstance(reader, DirectorySource)
    assert isinstance(OtherDirectory(), DirectorySource)
