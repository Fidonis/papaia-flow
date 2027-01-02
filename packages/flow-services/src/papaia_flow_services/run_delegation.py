"""The delegation ``flow.run`` of a person and the renewal per step (FL-15,
FL-17, D-09; FLO-29, PLT-17, PLT-58; ADR 0137).

A person grants Flow the delegation once, with a fresh sign-in at the IdP
(``auth_time`` at most :data:`FRESH_S` seconds old). Flow keeps the offline
token of its client ``flow-engine`` sealed:

* AES-256-GCM, associated data ``client_id``, ``sub``, ``id`` and
  ``purposes`` (ISB-P13), so a writer of the database can neither move the
  material to another person or row nor widen its purposes;
* the key is a file outside the database (``FLOW_DELEGATION_KEY_FILE``, the
  volume ``flow-delegation-key`` with ``backup: exclude``); ``key_id`` is the
  start of its SHA-256 and names no secret.

Each step of a person run redeems the delegation (:meth:`RunDelegations.redeem`):
under a row lock the offline token is renewed at the IdP, the new one is
sealed and written back, and the access token of ``flow-engine`` goes to the
exchange for the audience of the step. No access token is stored, so after a
wait the step has a token issued after the wait (FLO-29-A1).

A start the person makes is a use as well (:meth:`RunDelegations.started`), also
of a workflow whose steps never ask for a token of the person: it renews the
offline token when the last use is at least :data:`USE_EVERY` old.

A delegation ends by revocation (the person, a lock in the directory, an
emergency stop), by its idle time or its maximum age (``delegations.idle_days``
/ ``delegations.max_days``, default 90 / 180 days, at most 365, under
``kritis`` at most 7 / 30). The material is deleted with the end. A revoked
delegation halts the person's runs with ``identity_revoked``; an expired or
missing one sends them to "re-authentication needed". Nothing ever switches
to another identity.

Every grant, redemption and revocation is one entry of the governance chain
and one ``papaia.audit/1`` row (``delegation_granted``, ``delegation_redeemed``,
``delegation_revoked``) without any token value.
"""

from __future__ import annotations

import asyncio
import datetime as dt
import hashlib
import logging
import os
import re
import uuid
from collections.abc import Awaitable, Callable, Coroutine, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol, TypeVar, runtime_checkable

import asyncpg
from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from papaia_kit.erasure import Kind

from papaia_flow_engine.migrate import migrate
from papaia_flow_services import erasure_journal, governance, names, security_profile

log = logging.getLogger("papaia.flow.delegation")

_T = TypeVar("_T")

PACKAGE = "papaia_flow_services.delegation_migrations"
TABLE = "flow_delegation_migrations"

PURPOSE = "flow.run"
PURPOSES = (PURPOSE,)
CLIENT_ID = names.ENGINE
MODULE = "flow"
FRESH_S = 300  # D-09: a grant needs a sign-in at most 5 minutes old
CLOCK_SKEW_S = 5
REVOKE_WAIT_S = 5.0  # RFC 7009 call per token at the end of a delegation
# A start renews at most this often. Well below the shortest idle time of one day,
# so that no day of use is lost.
USE_EVERY = dt.timedelta(hours=12)
# So that starts go on while the IdP hangs: so many of them renew at a time, the
# others go on without, and after no answer none tries for a while.
START_RENEWALS = 2
START_PAUSE = dt.timedelta(seconds=60)
KEY_BYTES = 32
NONCE_BYTES = 12
TOKEN_MAX = 16 * 1024
DAYS_CEILING = 365
DEFAULT_IDLE_DAYS = 90
DEFAULT_MAX_DAYS = 180
KRITIS_IDLE_DAYS = 7
KRITIS_MAX_DAYS = 30
IDLE_ENV = "FLOW_DELEGATION_IDLE_DAYS"
MAX_ENV = "FLOW_DELEGATION_MAX_DAYS"
KEY_ENV = "FLOW_DELEGATION_KEY_FILE"
KEY_DEFAULT = "/run/secrets/delegation.key"
ACTOR = "service/flow-control"
OBJECT_KIND = "delegation"

_SUBJECT = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:@|+-]{0,254}")
_TOKEN = re.compile(r"[\x21-\x7e]{1,16384}")
REASONS = frozenset(
    {"person", "replaced", "inactive", "emergency_stop", "idp_refused", "restore", "expired"}
)


async def migrate_delegations(con: asyncpg.Connection) -> list[int]:
    return await migrate(con, package=PACKAGE, table=TABLE)


class DelegationError(Exception):
    """``reason``:

    * ``invalid``: an input outside its shape;
    * ``fresh_login``: the grant came without a fresh sign-in;
    * ``delegation_required``: the person has no active delegation;
    * ``reauth``: the delegation or session no longer carries the run
      (expired, session ended, refused by the IdP);
    * ``identity_revoked``: the person or the delegation was revoked;
    * ``restore_revoked``: the delegation was ended by a restore (Ä-22) and
      the person has not granted or revoked since; the run halts like
      ``identity_revoked`` until the person grants again;
    * ``not_found``: no such delegation of this person;
    * ``unavailable``: the IdP did not answer.
    """

    def __init__(self, reason: str, detail: str = "") -> None:
        super().__init__(f"{reason}: {detail}" if detail else reason)
        self.reason = reason


def check_subject(value: object, what: str = "sub") -> str:
    if not isinstance(value, str) or not _SUBJECT.fullmatch(value):
        raise DelegationError("invalid", f"{what} is no identifier")
    return value


def check_token(value: object) -> str:
    """An offline token as text: printable, at most 16 KiB; never echoed."""
    if not isinstance(value, str) or not _TOKEN.fullmatch(value):
        raise DelegationError("invalid", "renewal material of the wrong shape")
    return value


# -- the limits of the installation (E-22, Ä-57) ------------------------------------------


@dataclass(frozen=True)
class Limits:
    """Idle time and maximum age of a delegation, in days."""

    idle_days: int = DEFAULT_IDLE_DAYS
    max_days: int = DEFAULT_MAX_DAYS
    profile: str = security_profile.STANDARD

    def __post_init__(self) -> None:
        for name in ("idle_days", "max_days"):
            value = getattr(self, name)
            if isinstance(value, bool) or not isinstance(value, int) or value < 1:
                raise ValueError(f"delegations.{name} must be a whole number of days >= 1")
        if self.max_days > DAYS_CEILING:
            raise ValueError(f"delegations.max_days above {DAYS_CEILING} days")
        if self.idle_days > self.max_days:
            raise ValueError("delegations.idle_days is greater than delegations.max_days")
        if self.profile == security_profile.KRITIS and (
            self.idle_days > KRITIS_IDLE_DAYS or self.max_days > KRITIS_MAX_DAYS
        ):
            raise ValueError(
                f"under kritis at most {KRITIS_IDLE_DAYS} / {KRITIS_MAX_DAYS} days"
                " (delegations.idle_days / delegations.max_days)"
            )

    @classmethod
    def of(cls, env: Mapping[str, str]) -> Limits:
        """From ``FLOW_DELEGATION_IDLE_DAYS`` / ``FLOW_DELEGATION_MAX_DAYS``;
        unset, the default of the security profile."""
        profile = security_profile.profile_of(env)
        kritis = profile == security_profile.KRITIS
        idle = _days(env, IDLE_ENV, KRITIS_IDLE_DAYS if kritis else DEFAULT_IDLE_DAYS)
        most = _days(env, MAX_ENV, KRITIS_MAX_DAYS if kritis else DEFAULT_MAX_DAYS)
        return cls(idle, most, profile)

    def report(self) -> dict[str, Any]:
        """The values in force, for the permission report (PLT-58-A6/A9)."""
        return {
            "idle_days": self.idle_days,
            "max_days": self.max_days,
            "profile": self.profile,
            "ceiling_days": (
                [KRITIS_IDLE_DAYS, KRITIS_MAX_DAYS]
                if self.profile == security_profile.KRITIS
                else [DAYS_CEILING, DAYS_CEILING]
            ),
        }


def _days(env: Mapping[str, str], name: str, default: int) -> int:
    raw = env.get(name, "").strip()
    if not raw:
        return default
    if not raw.isdigit() or len(raw) > 4:  # noqa: PLR2004 - more digits are no days
        raise ValueError(f"{name}={raw!r} is no whole number of days")
    return int(raw)


# -- sealing (ISB-P13) -----------------------------------------------------------------------


def associated_data(
    client_id: str, sub: str, delegation_id: uuid.UUID, purposes: tuple[str, ...]
) -> bytes:
    """``client_id‖sub‖id‖purposes``, with separators that occur in none."""
    return "\x00".join((client_id, sub, str(delegation_id), ",".join(sorted(purposes)))).encode()


@dataclass(frozen=True)
class Sealer:
    key: bytes = field(repr=False)

    def __post_init__(self) -> None:
        if len(self.key) != KEY_BYTES:
            raise ValueError(f"the delegation key must be {KEY_BYTES} bytes")

    @property
    def key_id(self) -> str:
        return hashlib.sha256(b"flow-delegation-key\x00" + self.key).hexdigest()[:16]

    @classmethod
    def from_file(cls, path: Path) -> Sealer:
        """32 bytes, raw or as 64 hex digits; the file is read, never logged."""
        raw = path.read_bytes()
        text = raw.strip()
        if len(text) == 2 * KEY_BYTES and re.fullmatch(rb"[0-9a-fA-F]+", text):
            return cls(bytes.fromhex(text.decode("ascii")))
        return cls(raw)

    def seal(self, plain: str, aad: bytes) -> bytes:
        nonce = os.urandom(NONCE_BYTES)
        return nonce + AESGCM(self.key).encrypt(nonce, plain.encode(), aad)

    def open(self, sealed: bytes, aad: bytes) -> str:
        try:
            plain = AESGCM(self.key).decrypt(sealed[:NONCE_BYTES], sealed[NONCE_BYTES:], aad)
        except (InvalidTag, ValueError) as exc:
            # Another key (after a restore), another row, other purposes.
            raise DelegationError("reauth", "sealed material does not open") from exc
        return plain.decode()


# -- the IdP -----------------------------------------------------------------------------------


@dataclass(frozen=True)
class Renewed:
    access_token: str = field(repr=False)
    refresh_token: str = field(repr=False)


@dataclass(frozen=True)
class SignedIn:
    """The fresh sign-in of a grant: the person, when they signed in, and the
    offline token of ``flow-engine`` (ADR 0139); the token is never shown."""

    subject: str
    auth_time: float
    refresh_token: str = field(repr=False)


@runtime_checkable
class CodeRedeemer(Protocol):
    """The IdP side of a grant (:meth:`KeycloakExchange.redeem_code`).

    Raises :class:`DelegationError` ``invalid`` when the IdP refuses the code
    or its answer does not fit, ``unavailable`` when it does not answer."""

    async def redeem_code(
        self, code: str, *, verifier: str, redirect_uri: str, nonce: str
    ) -> SignedIn: ...


@runtime_checkable
class Renewer(Protocol):
    """The IdP side of a delegation (:class:`~papaia_flow_services.exchange.KeycloakExchange`).

    ``renew`` raises :class:`DelegationError` ``reauth`` when the IdP refuses
    the offline token and ``unavailable`` when it does not answer."""

    async def renew(self, refresh_token: str, *, subject: str) -> Renewed: ...

    async def revoke(self, refresh_token: str) -> None: ...


# -- the store -------------------------------------------------------------------------------


@dataclass(frozen=True)
class Delegation:
    """A delegation as persons and operators see it: no material."""

    delegation_id: uuid.UUID
    sub: str
    purposes: tuple[str, ...]
    granted_at: dt.datetime
    idle_expires_at: dt.datetime
    max_expires_at: dt.datetime
    last_redeemed_at: dt.datetime | None
    redemptions: int
    state: str
    revoked_at: dt.datetime | None
    reason: str | None

    def to_json(self) -> dict[str, Any]:
        def at(value: dt.datetime | None) -> str | None:
            return None if value is None else value.isoformat()

        return {
            "id": str(self.delegation_id),
            "module": MODULE,
            "client_id": CLIENT_ID,
            "purposes": list(self.purposes),
            "granted_at": at(self.granted_at),
            # The earlier of both ends: "expires on <date> when unused" (FL-15).
            "expires_at": at(min(self.idle_expires_at, self.max_expires_at)),
            "idle_expires_at": at(self.idle_expires_at),
            "max_expires_at": at(self.max_expires_at),
            "last_redeemed_at": at(self.last_redeemed_at),
            "redemptions": self.redemptions,
            "state": self.state,
            "revoked_at": at(self.revoked_at),
            "reason": self.reason,
        }


_VIEW = (
    "delegation_id, sub, purposes, granted_at, idle_expires_at, max_expires_at,"
    " last_redeemed_at, redemptions, state, revoked_at, reason"
)


def _view(row: asyncpg.Record) -> Delegation:
    return Delegation(
        delegation_id=row["delegation_id"],
        sub=row["sub"],
        purposes=tuple(row["purposes"]),
        granted_at=row["granted_at"],
        idle_expires_at=row["idle_expires_at"],
        max_expires_at=row["max_expires_at"],
        last_redeemed_at=row["last_redeemed_at"],
        redemptions=int(row["redemptions"]),
        state=row["state"],
        revoked_at=row["revoked_at"],
        reason=row["reason"],
    )


# The active rows a revocation ends, locked: one of a person, or all of them.
_ACTIVE_ROWS = {
    "one": "SELECT delegation_id, sub, sealed_refresh FROM flow_delegation.delegations"
    " WHERE delegation_id = $1 AND sub = $2 AND state = 'active' FOR UPDATE",
    "person": "SELECT delegation_id, sub, sealed_refresh FROM flow_delegation.delegations"
    " WHERE sub = $1 AND state = 'active' FOR UPDATE",
}


_TO_RENEW = (
    "SELECT delegation_id, sealed_refresh, idle_expires_at, max_expires_at,"
    " coalesce(last_redeemed_at, granted_at) AS used_at"
    " FROM flow_delegation.delegations WHERE sub = $1 AND state = 'active' FOR UPDATE"
)
_TO_RENEW_IF_FREE = _TO_RENEW + " SKIP LOCKED"


def _now() -> dt.datetime:
    return dt.datetime.now(dt.UTC)


@dataclass
class RunDelegations:
    pool: asyncpg.Pool
    sealer: Sealer | None
    limits: Limits = field(default_factory=Limits)
    clock: Callable[[], dt.datetime] = _now
    # RFC 7009 at the IdP may run inside the lock round of the directory: a
    # slow IdP must not hold that transaction open (the local end is final).
    revoke_wait_s: float = REVOKE_WAIT_S
    # After a grant: the person's runs a restore halted go on (Ä-22, ADR 0160).
    on_granted: Callable[[str], Awaitable[object]] | None = None
    # Renewals under way; those of starts among them, and until when no start tries.
    _running: set[asyncio.Task[Any]] = field(default_factory=set, init=False, repr=False)
    _starting: int = field(default=0, init=False, repr=False)
    _paused_until: dt.datetime | None = field(default=None, init=False, repr=False)

    def _sealer(self) -> Sealer:
        if self.sealer is None:
            # Only the holder of the key grants and redeems (ISB-P13).
            raise DelegationError("unavailable", "no delegation key in this service")
        return self.sealer

    async def _audit(
        self, con: asyncpg.Connection, action: str, row_id: uuid.UUID, actor: str, **detail: Any
    ) -> None:
        await governance.append(
            con,
            f"run_delegation.{action}",
            object_kind=OBJECT_KIND,
            object_id=str(row_id),
            actor=actor,
            detail={"module": MODULE, "purpose": PURPOSE, **detail},
        )

    async def grant(
        self, sub: str, refresh_token: str, *, auth_time: float, actor: str | None = None
    ) -> Delegation:
        """A new delegation from the offline token of a fresh sign-in; an
        active one of the person ends as ``replaced``."""
        check_subject(sub)
        check_token(refresh_token)
        now = self.clock()
        if isinstance(auth_time, bool) or not isinstance(auth_time, int | float):
            raise DelegationError("fresh_login", "the grant needs a sign-in time")
        signed_in = now.timestamp() - auth_time
        if auth_time <= 0 or signed_in > FRESH_S or signed_in < -CLOCK_SKEW_S:
            raise DelegationError("fresh_login", "the grant needs a sign-in of the last 5 min")
        sealer = self._sealer()
        row_id = uuid.uuid4()
        sealed = sealer.seal(refresh_token, associated_data(CLIENT_ID, sub, row_id, PURPOSES))
        most = now + dt.timedelta(days=self.limits.max_days)
        idle = min(now + dt.timedelta(days=self.limits.idle_days), most)
        async with self.pool.acquire() as con, con.transaction():
            replaced = await con.fetch(
                "UPDATE flow_delegation.delegations SET state = 'revoked',"
                " sealed_refresh = NULL, revoked_at = $2, revoked_by = $3, reason = 'replaced'"
                " WHERE sub = $1 AND state = 'active' RETURNING delegation_id",
                sub,
                now,
                actor or sub,
            )
            for old in replaced:
                await self._audit(
                    con, "revoked", old["delegation_id"], actor or sub, reason="replaced"
                )
            row = await con.fetchrow(
                "INSERT INTO flow_delegation.delegations (delegation_id, sub, client_id,"  # noqa: S608 - fixed columns
                " purposes, granted_at, grant_auth_time, sealed_refresh, key_id,"
                " idle_expires_at, max_expires_at, state)"
                " VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, 'active')"
                f" RETURNING {_VIEW}",
                row_id,
                sub,
                CLIENT_ID,
                list(PURPOSES),
                now,
                dt.datetime.fromtimestamp(auth_time, dt.UTC),
                sealed,
                sealer.key_id,
                idle,
                most,
            )
            await self._audit(con, "granted", row_id, actor or sub)
        assert row is not None  # noqa: S101 - INSERT ... RETURNING
        if self.on_granted is not None:
            try:
                await self.on_granted(sub)
            except Exception:  # noqa: BLE001 - the grant stands; the control loop releases
                # The grant has committed: the runs a restore halted are
                # released by the next round of flow-control (ADR 0160).
                log.warning("release after the grant failed; flow-control retries it")
        return _view(row)

    async def active(self, sub: str) -> Delegation | None:
        row = await self.pool.fetchrow(
            f"SELECT {_VIEW} FROM flow_delegation.delegations"  # noqa: S608 - fixed columns
            " WHERE sub = $1 AND state = 'active' AND idle_expires_at > $2"
            " AND max_expires_at > $2",
            check_subject(sub),
            self.clock(),
        )
        return None if row is None else _view(row)

    async def of_person(self, sub: str) -> list[Delegation]:
        """Every delegation of the person, newest first (Me "In my name")."""
        rows = await self.pool.fetch(
            f"SELECT {_VIEW} FROM flow_delegation.delegations WHERE sub = $1"  # noqa: S608 - fixed columns
            " ORDER BY granted_at DESC, revoked_at DESC NULLS FIRST LIMIT 100",
            check_subject(sub),
        )
        return [_view(r) for r in rows]

    async def one(self, sub: str, delegation_id: uuid.UUID) -> Delegation | None:
        """A delegation of the person by its id; None for another person's."""
        row = await self.pool.fetchrow(
            f"SELECT {_VIEW} FROM flow_delegation.delegations"  # noqa: S608 - fixed columns
            " WHERE delegation_id = $1 AND sub = $2",
            delegation_id,
            check_subject(sub),
        )
        return None if row is None else _view(row)

    async def revoke(
        self,
        delegation_id: object,
        *,
        owner: str,
        renewer: Renewer | None = None,
    ) -> Delegation:
        """The person ends their own delegation (Me or Flow). The right is
        checked here: another person's id is ``not_found``."""
        view, _ended_now = await self.revoke_own(delegation_id, owner=owner, renewer=renewer)
        return view

    async def revoke_own(
        self,
        delegation_id: object,
        *,
        owner: str,
        renewer: Renewer | None = None,
    ) -> tuple[Delegation, bool]:
        """As :meth:`revoke`; also tells whether an active delegation ended
        now (``False`` for one that had already ended)."""
        check_subject(owner, "owner")
        try:
            row_id = uuid.UUID(str(delegation_id))
        except ValueError as exc:
            raise DelegationError("not_found", "no such delegation") from exc
        ended = await self._end(
            "one",
            (row_id, owner),
            by=owner,
            reason="person",
            renewer=renewer,
        )
        if not ended:
            row = await self.pool.fetchrow(
                f"SELECT {_VIEW} FROM flow_delegation.delegations"  # noqa: S608 - fixed columns
                " WHERE delegation_id = $1 AND sub = $2",
                row_id,
                owner,
            )
            if row is None:
                raise DelegationError("not_found", "no such delegation")
            return _view(row), False
        return ended[0], True

    async def revoke_person(
        self, sub: str, *, by: str, reason: str, renewer: Renewer | None = None
    ) -> list[Delegation]:
        """Every active delegation of the person ends (lock, emergency stop)."""
        check_subject(sub)
        return await self._end("person", (sub,), by=by, reason=reason, renewer=renewer)

    async def _end(
        self,
        which: str,
        args: tuple[Any, ...],
        *,
        by: str,
        reason: str,
        renewer: Renewer | None,
    ) -> list[Delegation]:
        if reason not in REASONS:
            raise DelegationError("invalid", f"unknown reason {reason!r}")
        material: list[tuple[str, bytes, uuid.UUID]] = []
        out: list[Delegation] = []
        async with self.pool.acquire() as con, con.transaction():
            rows = await con.fetch(_ACTIVE_ROWS[which], *args)
            for row in rows:
                material.append((row["sub"], row["sealed_refresh"], row["delegation_id"]))
                ended = await con.fetchrow(
                    "UPDATE flow_delegation.delegations SET state = 'revoked',"  # noqa: S608 - fixed columns
                    " sealed_refresh = NULL, revoked_at = $1, revoked_by = $2, reason = $3"
                    f" WHERE delegation_id = $4 RETURNING {_VIEW}",
                    self.clock(),
                    by,
                    reason,
                    row["delegation_id"],
                )
                assert ended is not None  # noqa: S101 - the row is locked
                if reason != "restore":
                    # Before the end commits: a restore revokes it again (RE-65).
                    # A journal that cannot be written does not stop the end:
                    # the line waits and flow-control writes it (ADR 0160).
                    await erasure_journal.record_or_park(
                        con,
                        Kind.REVOKE,
                        object_ref=erasure_journal.delegation_ref(row["delegation_id"]),
                        sub=row["sub"],
                        reason=reason,
                    )
                out.append(_view(ended))
                await self._audit(con, "revoked", row["delegation_id"], by, reason=reason)
        if renewer is not None and self.sealer is not None:
            # RFC 7009 after the local end: the IdP ends the offline session
            # too; a failure there leaves nothing usable in Flow.
            for sub, sealed, row_id in material:
                try:
                    token = self.sealer.open(
                        sealed, associated_data(CLIENT_ID, sub, row_id, PURPOSES)
                    )
                    async with asyncio.timeout(self.revoke_wait_s):
                        await renewer.revoke(token)
                except (DelegationError, TimeoutError):
                    continue
        return out

    async def redeem(self, sub: str, *, renewer: Renewer, audience: str) -> str:
        """Renew the delegation of the person for one step and return the
        access token of ``flow-engine``. The offline token is renewed and
        written back under the row lock; the access token is not stored."""
        renewed = await self._to_its_end(self._renew(sub, renewer=renewer, audience=audience))
        assert renewed is not None  # noqa: S101 - only with unused_since
        return renewed.access_token

    async def _to_its_end(self, renewal: Coroutine[Any, Any, _T]) -> _T:
        """A renewal goes on when its caller is broken off: the IdP takes the old
        offline token once, so its answer has to be written down."""
        task = asyncio.ensure_future(renewal)
        self._running.add(task)
        task.add_done_callback(self._running.discard)
        return await asyncio.shield(task)

    async def started(self, sub: str, *, renewer: Renewer) -> Delegation | None:
        """The active delegation of a person who starts a run now, or None.

        The start is a use, whatever the steps of the workflow do. Moving the
        idle end alone would not do: the IdP ends the offline session after an
        idle time of its own. So a start renews it there, at most once per
        :data:`USE_EVERY`; the access token is dropped. An IdP that says the
        session is over ends the delegation, as for a step. One that does not
        answer stops no start: the delegation is as good as before, and a later
        start tries again."""
        found = await self.active(sub)
        if found is None:
            return None
        now = self.clock()
        if (
            (found.last_redeemed_at or found.granted_at) > now - USE_EVERY
            or self._starting >= START_RENEWALS
            or (self._paused_until is not None and now < self._paused_until)
        ):
            return found
        self._starting += 1
        await self._to_its_end(self._renew_for_start(sub, renewer, now - USE_EVERY))
        # As it is now: ended by the IdP, or granted anew meanwhile.
        return await self.active(sub)

    async def _renew_for_start(self, sub: str, renewer: Renewer, before: dt.datetime) -> None:
        try:
            await self._renew(sub, renewer=renewer, audience=CLIENT_ID, unused_since=before)
        except DelegationError as exc:
            if exc.reason == "unavailable":
                self._paused_until = self.clock() + START_PAUSE
                log.warning("a start did not renew its delegation: %s", exc)
        finally:
            self._starting -= 1

    async def _renew(
        self,
        sub: str,
        *,
        renewer: Renewer,
        audience: str,
        unused_since: dt.datetime | None = None,
    ) -> Renewed | None:
        """Renew under the row lock. With ``unused_since``, for a start, only a
        delegation without a later use that nobody else holds; None when another
        start or step is or was faster."""
        check_subject(sub)
        sealer = self._sealer()
        now = self.clock()
        ended: DelegationError | None = None
        renewed: Renewed | None = None
        async with self.pool.acquire() as con, con.transaction():
            row = await con.fetchrow(_TO_RENEW if unused_since is None else _TO_RENEW_IF_FREE, sub)
            if unused_since is not None and (row is None or row["used_at"] > unused_since):
                return None
            if row is None:
                raise await self._missing(con, sub)
            row_id = row["delegation_id"]
            aad = associated_data(CLIENT_ID, sub, row_id, PURPOSES)
            if now >= row["idle_expires_at"] or now >= row["max_expires_at"]:
                ended = DelegationError("reauth", "the delegation expired")
                await self._expire(con, row_id, now, "expired")
            else:
                try:
                    renewed = await renewer.renew(
                        sealer.open(row["sealed_refresh"], aad), subject=sub
                    )
                    check_token(renewed.refresh_token)
                except DelegationError as exc:
                    if exc.reason != "reauth":
                        raise
                    # The IdP ended the offline session (logout, lock,
                    # revocation there): the row ends without material.
                    ended, renewed = exc, None
                    await self._expire(con, row_id, now, "idp_refused")
            if renewed is not None:
                idle = min(now + dt.timedelta(days=self.limits.idle_days), row["max_expires_at"])
                await con.execute(
                    "UPDATE flow_delegation.delegations SET sealed_refresh = $2, key_id = $3,"
                    " last_redeemed_at = $4, redemptions = redemptions + 1,"
                    " idle_expires_at = $5 WHERE delegation_id = $1",
                    row_id,
                    sealer.seal(renewed.refresh_token, aad),
                    sealer.key_id,
                    now,
                    idle,
                )
                await self._audit(con, "redeemed", row_id, ACTOR, audience=audience)
        if renewed is None:
            raise ended or DelegationError("reauth", "the delegation ended")
        return renewed

    async def _expire(
        self, con: asyncpg.Connection, row_id: uuid.UUID, now: dt.datetime, reason: str
    ) -> None:
        await con.execute(
            "UPDATE flow_delegation.delegations SET state = 'expired', sealed_refresh = NULL,"
            " revoked_at = $2, revoked_by = $3, reason = $4 WHERE delegation_id = $1",
            row_id,
            now,
            ACTOR,
            reason,
        )
        await self._audit(con, "expired", row_id, ACTOR, reason=reason)

    async def _missing(self, con: asyncpg.Connection, sub: str) -> DelegationError:
        last = await con.fetchrow(
            "SELECT state, reason FROM flow_delegation.delegations WHERE sub = $1"
            " ORDER BY granted_at DESC, revoked_at DESC NULLS FIRST LIMIT 1",
            sub,
        )
        if last is not None and last["state"] == "revoked" and last["reason"] == "restore":
            return DelegationError("restore_revoked", "the delegation ended with a restore")
        if last is not None and last["state"] == "revoked" and last["reason"] != "replaced":
            return DelegationError("identity_revoked", "the delegation was revoked")
        if last is None:
            return DelegationError("delegation_required", "no delegation flow.run")
        return DelegationError("reauth", "the delegation ended")

    # -- the session a run was started from (RE-15a) ---------------------------------------

    async def bind_session(self, run_id: int, sub: str, sid: str) -> None:
        check_subject(sub)
        check_subject(sid, "sid")
        await self.pool.execute(
            "INSERT INTO flow_delegation.run_sessions (run_id, sub, sid) VALUES ($1, $2, $3)"
            " ON CONFLICT (run_id) DO UPDATE SET sub = EXCLUDED.sub, sid = EXCLUDED.sid,"
            " ended_at = NULL",
            run_id,
            sub,
            sid,
        )

    async def end_session(self, sub: str, sid: str) -> list[int]:
        """``session_ended {sub, sid}`` of ``papaia-lifecycle``: the runs
        started from it halt before their next target call."""
        rows = await self.pool.fetch(
            "UPDATE flow_delegation.run_sessions SET ended_at = $3"
            " WHERE sub = $1 AND sid = $2 AND ended_at IS NULL RETURNING run_id",
            check_subject(sub),
            check_subject(sid, "sid"),
            self.clock(),
        )
        return sorted(int(r["run_id"]) for r in rows)

    async def session_ended(self, run_id: int) -> bool:
        ended: bool | None = await self.pool.fetchval(
            "SELECT ended_at IS NOT NULL FROM flow_delegation.run_sessions WHERE run_id = $1",
            run_id,
        )
        return bool(ended)


# -- the subject source of the exchange ------------------------------------------------------


class RunIdentityLookup(Protocol):
    async def run_identity(self, run_id: int) -> tuple[str | None, str | None, bool]:
        """``identity_kind``, ``subject`` and whether its identity is revoked."""
        ...


@dataclass
class DelegationVault:
    """Subject tokens of person runs from the delegation, one per step.

    Raises :class:`DelegationError`: ``identity_revoked`` (the run halts with
    that class), ``reauth`` or ``delegation_required`` (the run needs a new
    sign-in), ``unavailable``."""

    delegations: RunDelegations
    renewer: Renewer
    runs: RunIdentityLookup

    async def subject(self, run_id: int, audience: str = "") -> str:
        kind, subject, revoked = await self.runs.run_identity(run_id)
        if kind != "person" or subject is None:
            raise DelegationError("invalid", "the run acts as no person")
        if revoked:
            raise DelegationError("identity_revoked", "the person was revoked")
        if await self.delegations.session_ended(run_id):
            raise DelegationError("reauth", "the session of the start ended")
        return await self.delegations.redeem(subject, renewer=self.renewer, audience=audience)


# -- revocation coordinated with the runs (FL-17) ------------------------------------------


HaltRuns = Callable[[str], Awaitable[list[int]]]


@dataclass
class Revocation:
    """Ends the delegations of a person and halts the runs acting as them,
    within the reconciliation round (≤ 300 s, KE-12)."""

    delegations: RunDelegations
    halt_runs: HaltRuns
    renewer: Renewer | None = None

    async def person_inactive(
        self, sub: str, *, by: str = ACTOR, reason: str = "inactive"
    ) -> list[int]:
        await self.delegations.revoke_person(sub, by=by, reason=reason, renewer=self.renewer)
        return await self.halt_runs(sub)

    async def by_person(self, delegation_id: object, *, owner: str) -> Delegation:
        ended, now = await self.delegations.revoke_own(
            delegation_id, owner=owner, renewer=self.renewer
        )
        if now:
            # Only an active delegation that ended now halts the runs: the id
            # of one that ended before must not stop runs under a newer one.
            await self.halt_runs(owner)
        return ended
