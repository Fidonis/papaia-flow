"""Tokens of the identity provider that nobody can check at the moment are
``unavailable`` for flow-engine: the step comes back, nothing is refused."""

from __future__ import annotations

import asyncio
from collections.abc import Callable

import pytest
import test_delegation_code as grant
import test_trial_sign_in as trial
from test_exchange import OWN, FakeIdp, _exchange
from test_oidc import KEY

from papaia_flow_contract_core.key_set import KeysUnavailableError
from papaia_flow_services.exchange import ExchangeError
from papaia_flow_services.run_delegation import DelegationError


def _nobody(answers: int = 0) -> Callable[[str], object]:
    """A key lookup that ends after ``answers`` answers."""
    given = 0

    async def lookup(kid: str) -> object:
        nonlocal given
        given += 1
        if given > answers:
            raise KeysUnavailableError("the signing keys of the issuer are not available")
        return KEY.public_key()

    return lookup


def test_the_token_of_a_step_is_unavailable() -> None:
    async def body(service: bool) -> None:
        idp = FakeIdp()
        idp.issue()
        exchange = _exchange(idp)
        exchange.keys = _nobody()  # type: ignore[assignment]
        with pytest.raises(ExchangeError) as caught:
            if service:
                await exchange.for_service("svc-flow-demo", "provider-sql")
            else:
                await exchange.for_caller(OWN, "provider-sql", subject="u-1")
        assert caught.value.reason == "unavailable"

    asyncio.run(body(False))
    asyncio.run(body(True))


@pytest.mark.parametrize("answers", [0, 1], ids=["ID token", "access token"])
def test_the_token_of_a_test_run_is_unavailable(answers: int) -> None:
    idp = FakeIdp()
    trial._answer(idp)
    exchange = _exchange(idp)
    exchange.keys = _nobody(answers)  # type: ignore[assignment]
    with pytest.raises(ExchangeError) as caught:
        asyncio.run(
            exchange.redeem_trial_code(
                "code-1",
                verifier=trial.VERIFIER,
                redirect_uri=trial.REDIRECT,
                nonce=trial.NONCE,
                subject=trial.ANNA,
            )
        )
    assert caught.value.reason == "unavailable"


def test_the_grant_of_a_delegation_is_unavailable() -> None:
    idp = FakeIdp()
    grant._answer(idp)
    exchange = _exchange(idp)
    exchange.keys = _nobody()  # type: ignore[assignment]
    with pytest.raises(DelegationError) as caught:
        asyncio.run(
            exchange.redeem_code(
                "code-1",
                verifier=grant.VERIFIER,
                redirect_uri=grant.REDIRECT,
                nonce=grant.NONCE,
            )
        )
    assert caught.value.reason == "unavailable"
