"""The token of a test run: silent sign-in at ``flow-engine`` and its custody
in flow-control (FL-05, FL-15 exception, modul-flow 3.3, EF-01; ADR 0179).

A test run needs no delegation. While the person is signed in at the
console, the console (flow-api, :mod:`papaia_flow_services.console`) sends the
browser once to the authorization endpoint for ``flow-engine`` with
``prompt=none``, scope exactly :data:`SCOPE`, PKCE ``S256``, ``state`` and
``nonce``; the identity provider answers at :data:`CALLBACK_PATH` on the
console's host without a sign-in page. flow-api checks state and session and
hands the code with the PKCE verifier to flow-control (command
``redeem_trial_code``). flow-control, holder of the ``flow-engine`` key,
redeems it (:meth:`~papaia_flow_services.exchange.KeycloakExchange.
redeem_trial_code`); the console's client never holds a token of
``flow-engine``.

:class:`TrialCustody` keeps the access token in the memory of flow-control
only, keyed by a random trial id and bound to the person's ``sub``, until the
test run ends (command ``end_trial``) or the token expires (240 s, test
profile 60 s, the lifetime the identity provider gives). It is never written
to the database, a log, the audit row or a cookie. A step of the test run
exchanges it for its audience with
:meth:`~papaia_flow_services.exchange.StepAuth.for_trial`.

The redemption is one ``papaia.audit/1`` row ``workflow.test_run_sign_in``
(object: the workflow, actor: the person, ``mode: test``; ``denied`` with
``FLOW-TRIAL-SIGN-IN-FAILED`` when refused), never with a value of the
sign-in.
"""

from __future__ import annotations

import datetime as dt
import logging
import re
import secrets
import time
from collections import OrderedDict
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any, Protocol
from urllib.parse import urlsplit

from papaia_flow_services.exchange import ExchangeError, TrialRedeemer
from papaia_flow_services.problems import ApiError

__all__ = [
    "CALLBACK_PATH",
    "FAILED",
    "SCOPE",
    "SIGN_IN_REQUIRED",
    "TrialCommands",
    "TrialCustody",
]

log = logging.getLogger("papaia.flow.trial")

# The callback of the silent sign-in on the console's host (served by flow-api).
CALLBACK_PATH = "/auth/test-run/callback"
# Exactly ``openid``: no offline session, no audience of another module.
SCOPE = "openid"
# The person must sign in again; the test run started nothing.
SIGN_IN_REQUIRED = "FLOW-TRIAL-SIGN-IN-REQUIRED"
# The silent sign-in failed for another reason; the answer names its class only.
FAILED = "FLOW-TRIAL-SIGN-IN-FAILED"
ACTION = "workflow.test_run_sign_in"
# Never longer than any access token of the platform may live (P-01).
HOLD_MAX_S = 300.0
HOLD_LIMIT = 1000
TRIAL_ID = re.compile(r"[A-Za-z0-9_-]{32,64}")
_CODE = re.compile(r"[\x21-\x7e]{1,4096}")
# RFC 7636: 43 to 128 characters of the unreserved set.
_VERIFIER = re.compile(r"[A-Za-z0-9._~-]{43,128}")
_NONCE = re.compile(r"[A-Za-z0-9._~-]{16,128}")
_SUBJECT = re.compile(r"[A-Za-z0-9._@:-]{1,255}")
_WORKFLOW = re.compile(r"[a-z][a-z0-9-]{0,62}")
_ACTOR = re.compile(r"[\x21-\x7e]{1,255}")
_LOOPBACK = frozenset({"localhost", "127.0.0.1", "::1"})
REDEEM_FIELDS = frozenset(
    {"code", "verifier", "nonce", "redirect_uri", "subject", "workflow", "actor"}
)
END_FIELDS = frozenset({"trial", "subject"})


@dataclass
class _Held:
    token: str = field(repr=False)
    subject: str
    expires: float


class TrialCustody:
    """Tokens of running test runs, in memory only; bounded, oldest first."""

    def __init__(
        self,
        redeemer: TrialRedeemer,
        *,
        clock: Callable[[], float] = time.time,
        limit: int = HOLD_LIMIT,
    ) -> None:
        self._redeemer = redeemer
        self._clock = clock
        self._limit = limit
        self._held: OrderedDict[str, _Held] = OrderedDict()

    def __repr__(self) -> str:
        return f"TrialCustody(held={len(self._held)})"

    def __len__(self) -> int:
        self._purge()
        return len(self._held)

    def _purge(self) -> None:
        now = self._clock()
        for trial in [t for t, held in self._held.items() if held.expires <= now]:
            del self._held[trial]

    async def open(
        self, *, code: str, verifier: str, redirect_uri: str, nonce: str, subject: str
    ) -> tuple[str, float]:
        """Redeem the code for ``subject`` and hold the token; the trial id and
        the end of the custody. Raises :class:`ExchangeError`."""
        found = await self._redeemer.redeem_trial_code(
            code, verifier=verifier, redirect_uri=redirect_uri, nonce=nonce, subject=subject
        )
        if found.subject != subject:
            raise ExchangeError("refused", "token of another person")
        now = self._clock()
        expires = min(found.expires, now + HOLD_MAX_S)
        if expires <= now:
            raise ExchangeError("refused", "the token has expired")
        self._purge()
        while len(self._held) >= self._limit:
            self._held.popitem(last=False)
        trial = secrets.token_urlsafe(32)
        self._held[trial] = _Held(found.token, subject, expires)
        return trial, expires

    def holder(self, trial: str) -> str | None:
        """The person whose token the test run ``trial`` holds, while it does."""
        self._purge()
        held = self._held.get(trial)
        return None if held is None else held.subject

    def token(self, trial: str, *, subject: str) -> str:
        """The held token of ``trial`` for ``subject``: ``reauth`` when the test
        run ended or its token expired, ``refused`` for another person."""
        self._purge()
        held = self._held.get(trial)
        if held is None:
            raise ExchangeError("reauth", "no token of the test run")
        if not secrets.compare_digest(held.subject, subject):
            raise ExchangeError("refused", "the test run of another person")
        return held.token

    def until(self, trial: str) -> float | None:
        """When the held token of ``trial`` expires, while it is held."""
        self._purge()
        held = self._held.get(trial)
        return None if held is None else held.expires

    def end(self, trial: str, *, subject: str) -> bool:
        """Drop the token of ``trial``; only its person ends it."""
        held = self._held.get(trial)
        if held is None or not secrets.compare_digest(held.subject, subject):
            return False
        del self._held[trial]
        return True


class Record(Protocol):
    """Writes the one audit row (``governance.append`` with its pool)."""

    def __call__(self, **row: Any) -> Awaitable[Any]: ...


def _text(args: dict[str, Any], name: str, pattern: re.Pattern[str]) -> str:
    value = args.get(name)
    if not isinstance(value, str) or not pattern.fullmatch(value):
        raise ApiError("FLOW-API-INVALID-REQUEST", f"{name} of the test run sign-in")
    return value


def _callback(value: str) -> str:
    """The callback of the silent sign-in: https (http only on loopback),
    exactly :data:`CALLBACK_PATH`, no query or fragment."""
    parts = urlsplit(value)
    secure = parts.scheme == "https" or (parts.scheme == "http" and parts.hostname in _LOOPBACK)
    if (
        not secure
        or not parts.hostname
        or parts.path != CALLBACK_PATH
        or parts.query
        or parts.fragment
        or len(value) > 512  # noqa: PLR2004
    ):
        raise ApiError("FLOW-API-INVALID-REQUEST", "redirect_uri of the test run sign-in")
    return value


@dataclass
class TrialCommands:
    """The commands of flow-control for the token of a test run."""

    custody: TrialCustody
    record: Record

    def handlers(self) -> dict[str, Callable[[dict[str, Any]], Awaitable[Any]]]:
        return {"redeem_trial_code": self.redeem, "end_trial": self.end}

    async def redeem(self, args: dict[str, Any]) -> dict[str, Any]:
        """``redeem_trial_code``: the trial id and the end of its custody."""
        if set(args) != REDEEM_FIELDS:
            raise ApiError("FLOW-API-INVALID-REQUEST", "fields of the test run sign-in")
        code = _text(args, "code", _CODE)
        verifier = _text(args, "verifier", _VERIFIER)
        nonce = _text(args, "nonce", _NONCE)
        subject = _text(args, "subject", _SUBJECT)
        workflow = _text(args, "workflow", _WORKFLOW)
        actor = _text(args, "actor", _ACTOR)
        redirect_uri = _callback(str(args["redirect_uri"]))
        row = {"action": ACTION, "object_kind": "workflow", "object_id": workflow, "actor": actor}
        try:
            trial, expires = await self.custody.open(
                code=code, verifier=verifier, redirect_uri=redirect_uri, nonce=nonce,
                subject=subject,
            )  # fmt: skip
        except ExchangeError as exc:
            # The reason only: an answer of the IdP never reaches the row or the log.
            reason = exc.reason if exc.reason in ("refused", "unavailable") else "refused"
            log.info("test run sign-in refused: %s", reason)
            await self.record(
                **row,
                detail={"mode": "test", "reason": reason},
                result="denied",
                error_code=FAILED,
            )
            raise ApiError(FAILED, reason) from exc
        until = dt.datetime.fromtimestamp(expires, dt.UTC).isoformat(timespec="seconds")
        await self.record(**row, detail={"mode": "test", "until": until})
        log.info("test run sign-in held (%d test runs)", len(self.custody))
        return {"trial": trial, "expires_at": until}

    async def end(self, args: dict[str, Any]) -> dict[str, Any]:
        """``end_trial``: the test run is over, its token is dropped."""
        if set(args) != END_FIELDS:
            raise ApiError("FLOW-API-INVALID-REQUEST", "fields of the end of a test run")
        trial = _text(args, "trial", TRIAL_ID)
        subject = _text(args, "subject", _SUBJECT)
        return {"ended": self.custody.end(trial, subject=subject)}
