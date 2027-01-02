"""The delegation flow.run: limits, sealing, renewal at the IdP and the step
credentials of a person run (FL-15, FL-17, D-09; FLO-29, PLT-17, PLT-58;
ADR 0137). No database; see ``test_run_delegation_db.py`` for the store."""

from __future__ import annotations

import asyncio
import time
import types
import uuid
from typing import Any

import httpx
import pytest
from test_exchange import TOKEN_URL, FakeIdp, _claims, _exchange, from_now
from test_oidc import token

from papaia_flow_services import commands, run_delegation
from papaia_flow_services.exchange import ExchangeError, StepAuth, StepToken
from papaia_flow_services.problems import ApiError
from papaia_flow_services.run_delegation import (
    CLIENT_ID,
    PURPOSES,
    DelegationError,
    DelegationVault,
    Limits,
    Renewed,
    Sealer,
    associated_data,
)

ANNA = "5f0c1e2a-1111-4222-8333-944455556666"
OFFLINE = "offline-material-of-anna.0123456789"


# -- limits (E-22, Ä-57: PLT-58-A6, PLT-58-A9) ----------------------------------------------


def test_defaults_are_90_and_180_days_and_365_is_the_ceiling() -> None:
    assert Limits.of({}) == Limits(90, 180)
    assert Limits.of({"FLOW_DELEGATION_IDLE_DAYS": "365", "FLOW_DELEGATION_MAX_DAYS": "365"}) == (
        Limits(365, 365)
    )
    with pytest.raises(ValueError, match="above 365"):
        Limits.of({"FLOW_DELEGATION_IDLE_DAYS": "400", "FLOW_DELEGATION_MAX_DAYS": "400"})
    with pytest.raises(ValueError, match="greater than"):
        Limits(200, 180)
    for bad in ("0", "-1", "7.5", "x", "99999"):
        with pytest.raises(ValueError):
            Limits.of({"FLOW_DELEGATION_IDLE_DAYS": bad})
    assert Limits().report() == {
        "idle_days": 90,
        "max_days": 180,
        "profile": "standard",
        "ceiling_days": [365, 365],
    }


def test_kritis_defaults_to_7_and_30_days_and_refuses_more() -> None:
    kritis = {"FLOW_SECURITY_PROFILE": "kritis"}
    assert Limits.of(kritis) == Limits(7, 30, "kritis")
    assert Limits.of({**kritis, "FLOW_DELEGATION_IDLE_DAYS": "3"}).idle_days == 3  # noqa: PLR2004
    with pytest.raises(ValueError, match="kritis"):
        Limits.of({**kritis, "FLOW_DELEGATION_MAX_DAYS": "31"})
    with pytest.raises(ValueError, match="kritis"):
        Limits.of({**kritis, "FLOW_DELEGATION_IDLE_DAYS": "8"})
    assert Limits.of(kritis).report()["ceiling_days"] == [7, 30]


# -- sealing (ISB-P13; FLO-29-A6, PLT-58-A2/A3) -------------------------------------------


def test_sealed_material_opens_only_for_its_client_person_row_and_purposes() -> None:
    sealer = Sealer(b"k" * 32)
    row = uuid.uuid4()
    aad = associated_data(CLIENT_ID, ANNA, row, PURPOSES)
    sealed = sealer.seal(OFFLINE, aad)
    assert OFFLINE.encode() not in sealed
    assert sealer.open(sealed, aad) == OFFLINE
    for other in (
        associated_data("assist-gate", ANNA, row, PURPOSES),
        associated_data(CLIENT_ID, "someone-else", row, PURPOSES),
        associated_data(CLIENT_ID, ANNA, uuid.uuid4(), PURPOSES),
        associated_data(CLIENT_ID, ANNA, row, ("flow.run", "assist.event")),
    ):
        with pytest.raises(DelegationError) as caught:
            sealer.open(sealed, other)
        assert caught.value.reason == "reauth"
    # Another key, as after a restore: nothing opens.
    with pytest.raises(DelegationError):
        Sealer(b"j" * 32).open(sealed, aad)


def test_the_key_is_32_bytes_and_its_id_names_no_secret(tmp_path: Any) -> None:
    with pytest.raises(ValueError, match="32 bytes"):
        Sealer(b"short")
    raw = tmp_path / "raw.key"
    raw.write_bytes(b"\x01" * 32)
    hexed = tmp_path / "hex.key"
    hexed.write_text("01" * 32 + "\n")
    assert Sealer.from_file(raw).key_id == Sealer.from_file(hexed).key_id
    assert len(Sealer.from_file(raw).key_id) == 16  # noqa: PLR2004
    assert "01" * 8 not in Sealer.from_file(raw).key_id
    assert "key" not in repr(Sealer(b"\x01" * 32)).split("(")[1]


@pytest.mark.parametrize("value", ["", "a b", "x" * 16385, "zeile\n", 7, None])
def test_renewal_material_of_the_wrong_shape_is_refused(value: object) -> None:
    with pytest.raises(DelegationError) as caught:
        run_delegation.check_token(value)
    assert caught.value.reason == "invalid"
    # The message never repeats the material.
    assert str(caught.value) == "invalid: renewal material of the wrong shape"


# -- renewal at the IdP (FLO-29-A1, PLT-17-A1) --------------------------------------------


def _renewal_answer(idp: FakeIdp, **claims: Any) -> None:
    now = int(time.time())
    base: dict[str, Any] = {"azp": "flow-engine", "sub": ANNA, "exp": now + 240, "iat": now}
    base.update(claims)
    idp.answer = (200, {"access_token": token(aud=None, **base), "refresh_token": "next-offline"})


def test_renewal_uses_the_refresh_grant_of_flow_engine_and_checks_the_token() -> None:
    idp = FakeIdp()
    _renewal_answer(idp)
    renewed = asyncio.run(_exchange(idp).renew(OFFLINE, subject=ANNA))
    assert renewed.refresh_token == "next-offline"
    assert _claims(renewed.access_token)["azp"] == "flow-engine"
    form = idp.requests[-1]
    assert (form["grant_type"], form["refresh_token"], form["client_id"]) == (
        "refresh_token",
        OFFLINE,
        "flow-engine",
    )
    assert "client_assertion" in form
    assert "next-offline" not in repr(renewed)


@pytest.mark.parametrize(
    "claims",
    [{"azp": "flow-console"}, {"sub": "someone-else"}, {"exp_in": 3600}],
)
def test_a_renewal_for_another_client_person_or_lifetime_is_refused(claims: dict[str, Any]) -> None:
    idp = FakeIdp()
    _renewal_answer(idp, **from_now(claims))
    with pytest.raises(DelegationError) as caught:
        asyncio.run(_exchange(idp).renew(OFFLINE, subject=ANNA))
    assert caught.value.reason == "reauth"


def test_an_ended_offline_session_needs_a_new_sign_in_and_a_failing_idp_is_unavailable() -> None:
    idp = FakeIdp()
    idp.answer = (
        400,
        {"error": "invalid_grant", "error_description": "Offline session not active"},
    )
    with pytest.raises(DelegationError) as caught:
        asyncio.run(_exchange(idp).renew(OFFLINE, subject=ANNA))
    assert caught.value.reason == "reauth"
    idp.answer = (503, {})
    with pytest.raises(DelegationError) as caught:
        asyncio.run(_exchange(idp).renew(OFFLINE, subject=ANNA))
    assert caught.value.reason == "unavailable"


_NO_CONSENT = {
    "error": "invalid_scope",
    "error_description": "Client no longer has requested consent from user",
}


@pytest.mark.parametrize(
    ("status", "body", "reason"),
    [
        (400, {"error": "invalid_grant"}, "reauth"),
        (400, _NO_CONSENT, "reauth"),
        (400, {"error": "invalid_scope", "error_description": "Invalid scopes: x"}, "unavailable"),
        (401, {"error": "invalid_client"}, "unavailable"),
        (400, {"error": "unauthorized_client"}, "unavailable"),
        (429, {"error": "slow_down"}, "unavailable"),
        (404, {"message": "no route"}, "unavailable"),
        (403, ["invalid_grant"], "unavailable"),
    ],
)
def test_only_an_ended_session_ends_the_delegation(status: int, body: Any, reason: str) -> None:
    """Any other refusal is an error of the moment at the identity provider."""
    idp = FakeIdp()
    idp.answer = (status, body)
    with pytest.raises(DelegationError) as caught:
        asyncio.run(_exchange(idp).renew(OFFLINE, subject=ANNA))
    assert caught.value.reason == reason


def test_a_page_of_a_proxy_ends_no_delegation() -> None:
    exchange = _exchange(FakeIdp())
    page = "<h1>Zugriff verweigert, bitte später</h1>".encode("latin-1")
    exchange.http = httpx.AsyncClient(
        transport=httpx.MockTransport(lambda _request: httpx.Response(403, content=page))
    )
    with pytest.raises(DelegationError) as caught:
        asyncio.run(exchange.renew(OFFLINE, subject=ANNA))
    assert caught.value.reason == "unavailable"


def test_revocation_goes_to_the_revocation_endpoint_rfc_7009() -> None:
    idp = FakeIdp()
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(str(request.url))
        return idp.handler(request)

    exchange = _exchange(idp)
    exchange.http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    asyncio.run(exchange.revoke(OFFLINE))
    assert seen == [TOKEN_URL.removesuffix("token") + "revoke"]
    assert idp.requests[-1]["token"] == OFFLINE
    assert idp.requests[-1]["token_type_hint"] == "refresh_token"


# -- credentials of a person step ----------------------------------------------------------


class _Runs:
    def __init__(self, revoked: bool = False) -> None:
        self.revoked = revoked

    async def run_identity(self, run_id: int) -> tuple[str | None, str | None, bool]:
        return "person", ANNA, self.revoked


class _Delegations:
    """The store as the vault sees it, in memory."""

    def __init__(self, error: DelegationError | None = None, ended: bool = False) -> None:
        self.error = error
        self.ended = ended
        self.audiences: list[str] = []
        self.issued = 0

    async def session_ended(self, run_id: int) -> bool:
        return self.ended

    async def redeem(self, sub: str, *, renewer: Any, audience: str) -> str:
        if self.error is not None:
            raise self.error
        self.audiences.append(audience)
        self.issued += 1
        now = int(time.time())
        return token(azp="flow-engine", aud=None, sub=sub, iat=now + self.issued, exp=now + 240)


class _Exchange:
    def __init__(self) -> None:
        self.subjects: list[str] = []

    async def for_caller(self, subject_token: str, audience: str, *, subject: str) -> StepToken:
        self.subjects.append(subject_token)
        return StepToken(token(aud=audience, sub=subject), subject, time.time() + 240)

    async def for_service(self, identity: str, audience: str) -> StepToken:
        raise AssertionError("a person step never uses a service account")


class _Assertions:
    def issue(self, **kw: Any) -> str:
        return "context"


def _auth(delegations: Any, runs: Any = None) -> tuple[StepAuth, _Exchange]:
    exchange = _Exchange()
    vault = DelegationVault(delegations, renewer=object(), runs=runs or _Runs())  # type: ignore[arg-type]
    auth = StepAuth({"paperless": "paperless-mcp"}, exchange, _Assertions(), None)  # type: ignore[arg-type]
    auth.delegations = vault
    return auth, exchange


async def _step(auth: StepAuth, run_id: int = 1) -> Any:
    return await auth.for_step(
        provider="paperless",
        trust="internal",
        run_as={"mode": "caller"},
        run_id=run_id,
        workflow="w",
        digest="sha256:" + "a" * 64,
        scope="tool:paperless/read:read",
        until=time.time() + 60,
    )


def test_every_step_redeems_the_delegation_and_gets_a_fresh_subject_token() -> None:
    delegations = _Delegations()
    auth, exchange = _auth(delegations)
    first = asyncio.run(_step(auth))
    second = asyncio.run(_step(auth))
    assert first.refused is None and second.refused is None
    assert delegations.audiences == ["paperless-mcp", "paperless-mcp"]
    # Two redemptions, two different subject tokens: nothing was kept.
    assert len(set(exchange.subjects)) == 2  # noqa: PLR2004
    assert _claims(exchange.subjects[1])["iat"] > _claims(exchange.subjects[0])["iat"]


@pytest.mark.parametrize(
    ("delegations", "runs", "refused"),
    [
        (_Delegations(), _Runs(revoked=True), "identity_revoked"),
        (_Delegations(DelegationError("identity_revoked")), None, "identity_revoked"),
        (_Delegations(DelegationError("restore_revoked")), None, "restore_revoked"),
        (_Delegations(ended=True), None, "reauth"),
        (_Delegations(DelegationError("reauth")), None, "reauth"),
        (_Delegations(DelegationError("delegation_required")), None, "reauth"),
        (_Delegations(DelegationError("unavailable")), None, "token_unavailable"),
        (_Delegations(DelegationError("invalid")), None, "token"),
    ],
)
def test_a_step_without_a_carrying_delegation_is_not_sent(
    delegations: _Delegations, runs: Any, refused: str
) -> None:
    auth, exchange = _auth(delegations, runs)
    result = asyncio.run(_step(auth))
    assert (result.refused, result.token) == (refused, None)
    assert exchange.subjects == []


def test_the_vault_refuses_a_run_that_acts_as_no_person() -> None:
    class Service:
        async def run_identity(self, run_id: int) -> tuple[str | None, str | None, bool]:
            return "service", "svc-flow-reports", False

    vault = DelegationVault(_Delegations(), object(), Service())  # type: ignore[arg-type]
    with pytest.raises(DelegationError) as caught:
        asyncio.run(vault.subject(1))
    assert caught.value.reason == "invalid"
    assert isinstance(ExchangeError("identity_revoked"), ExchangeError)


# -- the start of a person run (FL-15: 409 delegation_required) -------------------------------


class _Vault:
    async def check(self, token_: str, person: str) -> Any:
        return types.SimpleNamespace(sid="sess-1")


class _Store:
    def __init__(self, active: bool) -> None:
        self.has = active
        self.used: list[str] = []
        self.bound: list[tuple[int, str, str]] = []

    async def started(self, sub: str, *, renewer: Any) -> Any:
        self.used.append(sub)
        return await self.active(sub)

    async def active(self, sub: str) -> Any:
        return object() if self.has else None

    async def bind_session(self, run_id: int, sub: str, sid: str) -> None:
        self.bound.append((run_id, sub, sid))


def _control(store: _Store, renewer: Any = None) -> Any:
    control: Any = object.__new__(commands.LocalControl)
    control.delegations, control.delegation_renewer = store, renewer
    control._vault = _Vault
    return control


def test_a_person_run_without_a_delegation_does_not_start() -> None:
    store = _Store(active=False)
    started: list[int] = []

    async def begin() -> int:
        started.append(1)
        return 1

    with pytest.raises(ApiError) as caught:
        asyncio.run(commands.LocalControl._start_delegated(_control(store), "t", ANNA, begin))
    assert caught.value.code == "FLOW-DELEGATION-REQUIRED"
    assert started == []


def test_a_person_run_records_the_session_it_was_started_from() -> None:
    store = _Store(active=True)

    async def begin() -> int:
        return 42

    run_id = asyncio.run(commands.LocalControl._start_delegated(_control(store), "t", ANNA, begin))
    assert run_id == 42  # noqa: PLR2004
    assert store.bound == [(42, ANNA, "sess-1")]


@pytest.mark.parametrize("active", [True, False])
def test_the_start_of_a_person_run_is_a_use_of_the_delegation(active: bool) -> None:
    """Whatever its steps do (addendum to ADR 0137)."""
    store, started = _Store(active), []

    async def begin() -> int:
        assert store.used == [ANNA]  # an ended delegation is found before the run exists
        started.append(1)
        return 7

    begun = commands.LocalControl._start_delegated(_control(store, object()), "t", ANNA, begin)
    if active:
        assert asyncio.run(begun) == 7  # noqa: PLR2004
    else:
        with pytest.raises(ApiError) as caught:
            asyncio.run(begun)
        assert caught.value.code == "FLOW-DELEGATION-REQUIRED"
    assert (store.used, started) == ([ANNA], [1] if active else [])


def test_renewed_hides_both_tokens() -> None:
    renewed = Renewed("access-value", "offline-value")
    assert "access-value" not in repr(renewed)
    assert "offline-value" not in repr(renewed)
