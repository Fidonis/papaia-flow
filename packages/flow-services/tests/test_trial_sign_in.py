"""Silent sign-in of a test run at ``flow-engine`` (FL-05, FL-15 exception,
modul-flow 3.3, EF-01; ADR 0179).

flow-control redeems the code of the silent sign-in with the key of
``flow-engine``: scope ``openid`` only, the ID token of the console's person
with the nonce of the start, an access token with at most one audience and
without ``offline_access``. The token lives in memory only, bound to the trial
id and the person, until the test run ends or the token expires; a step of
the test run exchanges it for its audience (:meth:`StepAuth.for_trial`).
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Awaitable, Callable
from typing import Any

import pytest
from cryptography.hazmat.primitives.asymmetric import ec
from test_exchange import FakeIdp, _exchange, sync
from test_oidc import ISSUER, OTHER, token

from papaia_flow_contract.context import ContextAssertions
from papaia_flow_services.exchange import (
    ASSERTION_TYPE,
    ExchangeError,
    StepAuth,
    StepToken,
    TrialToken,
)
from papaia_flow_services.trial_sign_in import (
    CALLBACK_PATH,
    SCOPE,
    TrialCommands,
    TrialCustody,
)

ANNA = "5f0c1e2a-1111-4222-8333-944455556666"
BEN = "7a1d2e3f-2222-4333-8444-a55566667777"
REDIRECT = "https://flow.example.org" + CALLBACK_PATH
VERIFIER = "v" * 64
NONCE = "n-0123456789abcdef"


def _id_token(**claims: Any) -> str:
    now = int(time.time())
    base: dict[str, Any] = {
        "iss": ISSUER,
        "aud": "flow-engine",
        "azp": "flow-engine",
        "sub": ANNA,
        "typ": "ID",
        "nonce": NONCE,
        "auth_time": now - 600,
        "iat": now,
        "exp": now + 240,
        "preferred_username": None,
        "realm_access": None,
    }
    key = claims.pop("key", None)
    base.update(claims)
    return token(key, **base) if key is not None else token(**base)


def _access(**claims: Any) -> str:
    now = int(time.time())
    base: dict[str, Any] = {
        "azp": "flow-engine",
        "aud": None,
        "sub": ANNA,
        "scope": "openid profile",
        "iat": now,
        "exp": now + 240,
        "realm_access": None,
    }
    key = claims.pop("key", None)
    base.update(claims)
    return token(key, **base) if key is not None else token(**base)


REFRESH = token(typ="Refresh", azp="flow-engine", aud=ISSUER, sub=ANNA, realm_access=None)
OFFLINE = token(typ="Offline", azp="flow-engine", aud=ISSUER, sub=ANNA, realm_access=None)


def _answer(
    idp: FakeIdp,
    *,
    scope: str = "openid profile",
    access: str | None = None,
    refresh: str | None = REFRESH,
    **id_claims: Any,
) -> str:
    access = access or _access()
    body: dict[str, Any] = {
        "access_token": access,
        "id_token": _id_token(**id_claims),
        "token_type": "Bearer",
        "expires_in": 240,
        "scope": scope,
    }
    if refresh is not None:
        body["refresh_token"] = refresh
    idp.answer = (200, body)
    return access


def _redeem(idp: FakeIdp, subject: str = ANNA) -> TrialToken:
    return asyncio.run(
        _exchange(idp).redeem_trial_code(
            "code-1", verifier=VERIFIER, redirect_uri=REDIRECT, nonce=NONCE, subject=subject
        )
    )


# -- the redemption at flow-engine --------------------------------------------------------


def test_a_token_without_offline_access_is_accepted_and_the_refresh_token_dropped() -> None:
    idp = FakeIdp()
    access = _answer(idp)
    held = _redeem(idp)
    assert held.token == access
    assert held.subject == ANNA
    assert held.expires - time.time() <= 240 + 5  # noqa: PLR2004
    (form,) = idp.requests
    assert form["grant_type"] == "authorization_code"
    assert (form["code"], form["code_verifier"], form["redirect_uri"]) == (
        "code-1",
        VERIFIER,
        REDIRECT,
    )
    # Only flow-engine redeems, with its own key (private_key_jwt).
    assert (form["client_id"], form["client_assertion_type"]) == ("flow-engine", ASSERTION_TYPE)
    assert "client_secret" not in form
    # The refresh token of the silent sign-in is never handed on.
    assert REFRESH not in repr(held)
    assert access not in repr(held)
    assert REFRESH not in vars(held).values()


def test_the_silent_sign_in_asks_for_exactly_the_scope_openid() -> None:
    assert SCOPE == "openid"


def _refused(idp: FakeIdp, subject: str = ANNA) -> ExchangeError:
    with pytest.raises(ExchangeError) as caught:
        _redeem(idp, subject)
    assert caught.value.reason == "refused"
    return caught.value


def _revoked(idp: FakeIdp) -> list[str]:
    return [form["token"] for form in idp.requests if "token" in form]


def test_a_granted_offline_access_is_refused_and_its_refresh_token_revoked() -> None:
    idp = FakeIdp()
    _answer(idp, scope="openid offline_access", refresh=OFFLINE)
    _refused(idp)
    assert _revoked(idp) == [OFFLINE]
    revocation = idp.requests[-1]
    assert revocation["client_id"] == "flow-engine"
    assert revocation["token_type_hint"] == "refresh_token"


def test_an_offline_refresh_token_is_refused_and_revoked_whatever_the_scope_says() -> None:
    idp = FakeIdp()
    _answer(idp, scope="openid", refresh=OFFLINE)
    _refused(idp)
    assert _revoked(idp) == [OFFLINE]


def test_an_access_token_with_offline_access_in_its_scope_is_refused() -> None:
    idp = FakeIdp()
    _answer(idp, access=_access(scope="openid offline_access"))
    _refused(idp)
    assert _revoked(idp) == [REFRESH]


@pytest.mark.parametrize(
    "claims",
    [
        {"nonce": "another-nonce"},
        {"nonce": None},
        {"sub": BEN},
        {"aud": "flow-console", "azp": "flow-console"},
        {"iss": "https://elsewhere.example.org/realms/x"},
        {"exp": int(time.time()) - 120},
        {"key": OTHER},
    ],
)
def test_an_id_token_that_does_not_fit_is_refused(claims: dict[str, Any]) -> None:
    idp = FakeIdp()
    _answer(idp, **claims)
    _refused(idp)


@pytest.mark.parametrize(
    "claims",
    [
        {"sub": BEN},
        {"aud": ["flow", "account"]},
        {"azp": "flow-console"},
        {"key": OTHER},
        {"iss": "https://elsewhere.example.org/realms/x"},
        {"exp": int(time.time()) - 120},
        {"exp": int(time.time()) + 3600},
        {"typ": "Refresh"},
    ],
)
def test_an_access_token_that_does_not_fit_is_refused(claims: dict[str, Any]) -> None:
    idp = FakeIdp()
    _answer(idp, access=_access(**claims))
    _refused(idp)


def test_the_person_of_the_console_session_must_be_the_one_signed_in() -> None:
    idp = FakeIdp()
    _answer(idp)
    _refused(idp, subject=BEN)


def test_a_refused_code_and_a_failing_idp_are_told_apart() -> None:
    idp = FakeIdp()
    idp.answer = (400, {"error": "invalid_grant", "error_description": "Code not valid"})
    error = _refused(idp)
    assert error.detail == "invalid_grant"
    idp.answer = (502, {})
    with pytest.raises(ExchangeError) as caught:
        _redeem(idp)
    assert caught.value.reason == "unavailable"


# -- custody in the memory of flow-control ------------------------------------------------


class Clock:
    def __init__(self) -> None:
        self.now = 1_800_000_000.0

    def __call__(self) -> float:
        return self.now


class Redeemer:
    """The IdP side: hands out one token per code, records the redemptions."""

    def __init__(self, clock: Clock, lifetime: float = 240.0) -> None:
        self.clock = clock
        self.lifetime = lifetime
        self.codes: list[str] = []
        self.issued: list[str] = []

    async def redeem_trial_code(
        self, code: str, *, verifier: str, redirect_uri: str, nonce: str, subject: str
    ) -> TrialToken:
        self.codes.append(code)
        if code == "refused":
            raise ExchangeError("refused", "invalid_grant")
        if code == "down":
            raise ExchangeError("unavailable", "ConnectError")
        raw = f"secret-access-token-{len(self.issued)}-of-{subject}"
        self.issued.append(raw)
        return TrialToken(raw, subject, self.clock() + self.lifetime)


def _open(custody: TrialCustody, subject: str = ANNA, code: str = "code-1") -> tuple[str, float]:
    return asyncio.run(
        custody.open(code=code, verifier=VERIFIER, redirect_uri=REDIRECT, nonce=NONCE,
                     subject=subject)
    )  # fmt: skip


def test_the_token_is_held_for_its_person_until_the_test_run_ends() -> None:
    clock = Clock()
    redeemer = Redeemer(clock)
    custody = TrialCustody(redeemer, clock=clock)
    trial, expires = _open(custody)
    assert expires == clock.now + 240
    assert custody.token(trial, subject=ANNA) == redeemer.issued[0]
    assert custody.holder(trial) == ANNA
    with pytest.raises(ExchangeError) as caught:
        custody.token(trial, subject=BEN)
    assert caught.value.reason == "refused"
    assert custody.end(trial, subject=ANNA) is True
    assert len(custody) == 0
    assert custody.holder(trial) is None
    with pytest.raises(ExchangeError) as caught:
        custody.token(trial, subject=ANNA)
    assert caught.value.reason == "reauth"
    assert redeemer.issued[0] not in repr(custody)


def test_the_token_is_dropped_when_it_expires_test_profile_60_s() -> None:
    clock = Clock()
    custody = TrialCustody(Redeemer(clock, lifetime=60.0), clock=clock)
    trial, _ = _open(custody)
    clock.now += 59
    assert custody.holder(trial) == ANNA
    clock.now += 2
    assert custody.holder(trial) is None
    assert len(custody) == 0
    with pytest.raises(ExchangeError) as caught:
        custody.token(trial, subject=ANNA)
    assert caught.value.reason == "reauth"


def test_only_the_person_of_the_test_run_ends_it() -> None:
    clock = Clock()
    custody = TrialCustody(Redeemer(clock), clock=clock)
    trial, _ = _open(custody)
    assert custody.end(trial, subject=BEN) is False
    assert custody.holder(trial) == ANNA


def test_custody_is_bounded_and_drops_the_oldest() -> None:
    clock = Clock()
    custody = TrialCustody(Redeemer(clock), clock=clock, limit=2)
    first, _ = _open(custody, code="c1")
    _open(custody, code="c2")
    _open(custody, code="c3")
    assert len(custody) == 2  # noqa: PLR2004
    assert custody.holder(first) is None


# -- the commands of flow-control -----------------------------------------------------------


def _commands(clock: Clock) -> tuple[TrialCommands, Redeemer, list[dict[str, Any]]]:
    redeemer = Redeemer(clock)
    rows: list[dict[str, Any]] = []

    async def record(**row: Any) -> None:
        rows.append(row)

    return TrialCommands(TrialCustody(redeemer, clock=clock), record), redeemer, rows


async def _call(handler: Callable[[dict[str, Any]], Awaitable[Any]], args: dict[str, Any]) -> Any:
    return await handler(args)


ARGS = {
    "code": "code-1",
    "verifier": VERIFIER,
    "nonce": NONCE,
    "redirect_uri": REDIRECT,
    "subject": ANNA,
    "workflow": "invoices",
    "actor": "P-anna",
}


def test_redemption_and_end_leave_no_token_in_the_audit_rows_or_the_logs(
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.DEBUG)
    clock = Clock()
    commands, redeemer, rows = _commands(clock)
    handlers = commands.handlers()
    answer = asyncio.run(_call(handlers["redeem_trial_code"], dict(ARGS)))
    assert set(answer) == {"trial", "expires_at"}
    assert commands.custody.holder(answer["trial"]) == ANNA
    ended = asyncio.run(_call(handlers["end_trial"], {"trial": answer["trial"], "subject": ANNA}))
    assert ended == {"ended": True}
    assert len(commands.custody) == 0
    (row,) = rows
    assert row["action"] == "workflow.test_run_sign_in"
    assert (row["object_kind"], row["object_id"], row["actor"]) == (
        "workflow",
        "invoices",
        "P-anna",
    )
    assert row["detail"]["mode"] == "test"
    (raw,) = redeemer.issued
    seen = repr(rows) + repr(answer) + caplog.text
    for secret in (raw, "code-1", VERIFIER):
        assert secret not in seen


def test_a_refused_redemption_is_one_denied_audit_row_and_holds_nothing() -> None:
    clock = Clock()
    commands, _, rows = _commands(clock)
    from papaia_flow_services.problems import ApiError  # noqa: PLC0415 - the class of the answer

    with pytest.raises(ApiError) as caught:
        asyncio.run(_call(commands.handlers()["redeem_trial_code"], ARGS | {"code": "refused"}))
    assert caught.value.code == "FLOW-TRIAL-SIGN-IN-FAILED"
    (row,) = rows
    assert (row["result"], row["error_code"]) == ("denied", "FLOW-TRIAL-SIGN-IN-FAILED")
    assert len(commands.custody) == 0


@pytest.mark.parametrize(
    "args",
    [
        {k: v for k, v in ARGS.items() if k != "nonce"},
        ARGS | {"extra": "x"},
        ARGS | {"code": ""},
        ARGS | {"code": "c" * 5000},
        ARGS | {"verifier": "short"},
        ARGS | {"subject": 7},
        ARGS | {"redirect_uri": "https://flow.example.org/auth/callback"},
        ARGS | {"redirect_uri": "http://flow.example.org" + CALLBACK_PATH},
        ARGS | {"workflow": "Not A Name"},
    ],
)
def test_the_redemption_checks_its_arguments_at_the_boundary(args: dict[str, Any]) -> None:
    commands, redeemer, rows = _commands(Clock())
    from papaia_flow_services.problems import ApiError  # noqa: PLC0415 - the class of the answer

    with pytest.raises(ApiError) as caught:
        asyncio.run(_call(commands.handlers()["redeem_trial_code"], args))
    assert caught.value.code == "FLOW-API-INVALID-REQUEST"
    assert redeemer.codes == []
    assert rows == []


# -- exchange per step of a test run --------------------------------------------------------


class Source:
    """A token source as the exchange of the IdP: one audience per token."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, str, str]] = []
        self.as_other: str | None = None

    async def for_caller(self, subject_token: str, audience: str, *, subject: str) -> StepToken:
        self.calls.append(("caller", subject_token, audience))
        sub = self.as_other or subject
        return StepToken(token(aud=audience, sub=sub), sub, time.time() + 240)

    async def for_service(self, identity: str, audience: str) -> StepToken:
        self.calls.append(("service", identity, audience))
        return StepToken(
            token(aud=audience, sub="sa-" + identity), "sa-" + identity, time.time() + 240
        )


class NoRuns:
    """Run custody and delegations a test run must never touch."""

    async def subject(self, *_args: Any, **_kwargs: Any) -> str:
        raise AssertionError("a test run reads no run record")


STEP: dict[str, Any] = {
    "workflow": "invoices",
    "digest": "sha256:abc",
    "scope": "tool:sql/query:read",
    "until": time.time() + 120,
}


def _trial_auth(source: Source, clock: Clock | None = None) -> tuple[StepAuth, TrialCustody]:
    clock = clock or Clock()
    custody = TrialCustody(Redeemer(clock), clock=clock)
    runs = NoRuns()
    auth = StepAuth(
        resources={"sql": "provider-sql", "ext": "provider-ext"},
        exchange=source,
        assertions=ContextAssertions(
            ec.generate_private_key(ec.SECP256R1()), "ctx-1", "urn:flow:test", "dev"
        ),
        vault=runs,
        delegations=runs,  # type: ignore[arg-type]
        trials=custody,
    )
    return auth, custody


@sync
async def test_a_step_of_the_test_run_gets_a_token_of_the_trials_person_for_its_audience() -> None:
    source = Source()
    auth, custody = _trial_auth(source)
    trial, _ = await custody.open(
        code="c", verifier=VERIFIER, redirect_uri=REDIRECT, nonce=NONCE, subject=ANNA
    )
    got = await auth.for_trial(
        trial, provider="sql", trust="platform", identity=("person", ANNA), **STEP
    )
    assert got.refused is None
    assert got.token is not None and got.context is not None
    (call,) = source.calls
    assert call[0] == "caller"
    assert call[2] == "provider-sql"
    assert call[1] == custody.token(trial, subject=ANNA)


@sync
async def test_a_token_of_another_person_is_refused() -> None:
    source = Source()
    auth, custody = _trial_auth(source)
    trial, _ = await custody.open(
        code="c", verifier=VERIFIER, redirect_uri=REDIRECT, nonce=NONCE, subject=ANNA
    )
    # The step names Ben: Anna's test run never acts as him.
    got = await auth.for_trial(
        trial, provider="sql", trust="platform", identity=("person", BEN), **STEP
    )
    assert got.refused == "identity"
    assert source.calls == []
    # The IdP hands back a token of someone else: refused as well.
    source.as_other = BEN
    got = await auth.for_trial(
        trial, provider="sql", trust="platform", identity=("person", ANNA), **STEP
    )
    assert (got.token, got.refused) == (None, "token")


@sync
async def test_an_external_provider_gets_no_token_of_the_person() -> None:
    source = Source()
    auth, custody = _trial_auth(source)
    trial, _ = await custody.open(
        code="c", verifier=VERIFIER, redirect_uri=REDIRECT, nonce=NONCE, subject=ANNA
    )
    got = await auth.for_trial(
        trial, provider="ext", trust="external", identity=("person", ANNA), **STEP
    )
    assert got.refused == "identity"
    assert source.calls == []


@sync
async def test_an_expired_or_ended_trial_token_is_refused() -> None:
    clock = Clock()
    source = Source()
    auth, custody = _trial_auth(source, clock)
    trial, _ = await custody.open(
        code="c", verifier=VERIFIER, redirect_uri=REDIRECT, nonce=NONCE, subject=ANNA
    )
    clock.now += 241
    got = await auth.for_trial(
        trial, provider="sql", trust="platform", identity=("person", ANNA), **STEP
    )
    assert got.refused == "reauth"
    other, _ = await custody.open(
        code="c", verifier=VERIFIER, redirect_uri=REDIRECT, nonce=NONCE, subject=ANNA
    )
    custody.end(other, subject=ANNA)
    got = await auth.for_trial(
        other, provider="sql", trust="platform", identity=("person", ANNA), **STEP
    )
    assert got.refused == "reauth"
    assert source.calls == []


@sync
async def test_a_service_step_of_the_test_run_takes_the_token_of_its_identity() -> None:
    source = Source()
    auth, custody = _trial_auth(source)
    trial, _ = await custody.open(
        code="c", verifier=VERIFIER, redirect_uri=REDIRECT, nonce=NONCE, subject=ANNA
    )
    got = await auth.for_trial(
        trial, provider="sql", trust="platform", identity=("service", "svc-flow-demo"), **STEP
    )
    assert got.refused is None
    assert source.calls == [("service", "svc-flow-demo", "provider-sql")]
    # Not without a test run in force.
    custody.end(trial, subject=ANNA)
    got = await auth.for_trial(
        trial, provider="sql", trust="platform", identity=("service", "svc-flow-demo"), **STEP
    )
    assert got.refused == "reauth"


@sync
async def test_a_provider_that_is_no_oidc_resource_gets_nothing_in_a_test_run() -> None:
    source = Source()
    auth, custody = _trial_auth(source)
    trial, _ = await custody.open(
        code="c", verifier=VERIFIER, redirect_uri=REDIRECT, nonce=NONCE, subject=ANNA
    )
    got = await auth.for_trial(
        trial, provider="files", trust="platform", identity=("person", ANNA), **STEP
    )
    assert (got.token, got.context, got.refused) == (None, None, None)


@sync
async def test_without_custody_a_test_run_step_gets_no_token() -> None:
    source = Source()
    auth, _ = _trial_auth(source)
    auth.trials = None
    got = await auth.for_trial(
        "t" * 32, provider="sql", trust="platform", identity=("person", ANNA), **STEP
    )
    assert got.refused == "reauth"
