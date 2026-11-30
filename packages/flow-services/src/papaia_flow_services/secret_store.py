"""Secrets of connections (SE-21, SE-22, SE-25; ADR 0051).

Built-in store with envelope encryption:

* every connection has its own data key (AES-256-GCM); every value is
  encrypted with it, bound to connection and name as associated data;
* the data key is stored wrapped by a master key (AES-256-GCM, bound to
  connection and ``kid``); master keys live outside the database, one file
  ``<kid>.key`` of 32 bytes each, several valid at once;
* rotation is online: :meth:`BuiltinSecrets.rotate_master` rewraps one data
  key per transaction while reads go on with whatever ``kid`` a row names;
  a master key is retired only when no row needs it.

Secrets are write-only: there is no read for the API or a worker. Only
``flow-control`` resolves a value (:meth:`SecretProvider.read`) for the
provider a connection is bound to (SE-93). Values never appear in a repr,
log line or error text (:class:`Secret`).

:class:`OpenBaoSecrets` reads from an external store over the OpenBao/Vault
KV v2 API; an unreachable store fails the read, there is no fallback to the
built-in store (T-23).

:class:`RegistrySecrets` (ADR 0108, ADR 0158) reads the values of a connection
linked to an account of the connection registry of the core (papaia ADR 0021)
from there, with the client of the registry (``papaia_connect.client``),
which opens the hand-over sealed to a key made for the one call; every other
connection stays with the wrapped store. A linked connection never falls back.
"""

from __future__ import annotations

import contextlib
import logging
import os
import re
import time
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping
from contextvars import ContextVar
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol

import asyncpg
import httpx
from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from papaia_connect.client import ConnectClient, ConnectError
from papaia_kit.correlation import is_valid_correlation_id

from papaia_flow_engine.migrate import migrate

PACKAGE = "papaia_flow_services.secrets_migrations"
TABLE = "flow_secrets_migrations"
KEY_BYTES = 32
NONCE_BYTES = 12
VALUE_MAX_BYTES = 16 * 1024
KID = re.compile(r"^[a-z0-9][a-z0-9-]{0,31}$")
NAME = re.compile(r"^[a-z][a-z0-9_]{0,62}$")
CONNECTION = re.compile(r"^[a-z][a-z0-9-]{0,62}$")
# Connection registry of the core (papaia ADR 0021, proposed; ADR 0108).
REGISTRY_ACCOUNT = re.compile(r"^[a-f0-9]{32}$")
REGISTRY_PERSON_MAX = 255
REGISTRY_SERVICE = "flow"
REGISTRY_CODE = re.compile(r"^CONNECT-[A-Z0-9-]{1,60}$")
# Refusals of the registry that mean: the account is not (or no longer) shared
# with Flow for this person, or not usable now (FLO-33-A2, A4; ADR 0158). The
# run waits.
REGISTRY_WITHDRAWN = frozenset(
    {
        "CONNECT-NOT-ALLOWED",
        "CONNECT-CONSENT-MISSING",
        "CONNECT-NOT-FOUND",
        "CONNECT-FORBIDDEN",
        "CONNECT-TARGET-NOT-APPROVED",
        "CONNECT-STATE",
    }
)
# Refusals of the call itself: the step fails as an error of the connection.
REGISTRY_REFUSED = frozenset(
    {
        "CONNECT-INVALID",
        "CONNECT-CLOSED",
        "CONNECT-SEALING",
        "CONNECT-TOO-LARGE",
    }
)
# Every other answer, also a code Flow does not know and any server error
# (5xx), says the registry did not answer as a service: unreachable, no keys,
# its audit not delivered (``CONNECT-TLS``), held, busy, or unreadable
# (T-23, PLT-53-A3).
SERVER_ERROR = 500
TOKEN_MARGIN_S = 30.0
DEFAULT_PORT = 443

log = logging.getLogger(__name__)


class SecretError(Exception):
    """A secret could not be stored or resolved. The text never contains a value."""


class SecretUnavailableError(SecretError):
    """The secret store did not answer; the step fails, no fallback (T-23)."""


class ConnectionWithdrawnError(SecretError):
    """The account of a linked connection is not shared with Flow for the
    person of the link (any more): the registry refused it, or the person
    never agreed to the link. The run waits before the step (ADR 0158)."""


async def migrate_secrets(con: asyncpg.Connection) -> list[int]:
    return await migrate(con, package=PACKAGE, table=TABLE)


@dataclass(frozen=True)
class Secret:
    """A resolved value. ``repr`` and ``str`` never show it."""

    value: str = field(repr=False)

    def __str__(self) -> str:
        return "Secret(***)"

    def __repr__(self) -> str:
        return "Secret(***)"


def _check(pattern: re.Pattern[str], text: str, what: str) -> str:
    if not pattern.fullmatch(text):
        raise SecretError(f"invalid {what}")
    return text


@dataclass(frozen=True)
class Keyring:
    """Master keys by ``kid``; ``active`` wraps new data keys."""

    keys: Mapping[str, bytes]
    active: str

    def __post_init__(self) -> None:
        for kid, key in self.keys.items():
            _check(KID, kid, "key id")
            if len(key) != KEY_BYTES:
                raise SecretError(f"master key {kid} must have {KEY_BYTES} bytes")
        if self.active not in self.keys:
            raise SecretError(f"active master key {self.active} is not in the keyring")

    def __repr__(self) -> str:
        return f"Keyring(kids={sorted(self.keys)}, active={self.active!r})"

    @classmethod
    def load(cls, directory: Path, active: str) -> Keyring:
        """Every ``<kid>.key`` in ``directory``; group and others must not read them."""
        keys: dict[str, bytes] = {}
        for path in sorted(directory.glob("*.key")):
            if path.stat().st_mode & 0o077:
                raise SecretError(f"master key file {path.name} is readable by others")
            keys[path.stem] = path.read_bytes()
        return cls(keys, active)

    def key(self, kid: str) -> bytes:
        try:
            return self.keys[kid]
        except KeyError:
            raise SecretError(f"master key {kid} is not in the keyring") from None


def _wrap_aad(connection: str, kid: str) -> bytes:
    return f"flow-dek\x00{connection}\x00{kid}".encode()


def _value_aad(connection: str, name: str) -> bytes:
    return f"flow-secret\x00{connection}\x00{name}".encode()


_KEY = "SELECT kid, nonce, wrapped FROM flow_secrets.data_keys WHERE connection = $1"
_KEY_FOR_UPDATE = _KEY + " FOR UPDATE"


class SecretProvider(Protocol):
    """Where ``flow-control`` resolves a secret of a connection (SE-25)."""

    async def read(self, connection: str, name: str) -> Secret: ...


@dataclass
class BuiltinSecrets:
    """The built-in store on PostgreSQL (schema ``flow_secrets``, owner only)."""

    pool: asyncpg.Pool
    keyring: Keyring

    # -- data keys ------------------------------------------------------------------

    async def _data_key(self, con: asyncpg.Connection, connection: str, create: bool) -> bytes:
        query = _KEY_FOR_UPDATE if create else _KEY
        row = await con.fetchrow(query, connection)
        if row is None:
            if not create:
                raise SecretError(f"no secrets for connection {connection}")
            dek = AESGCM.generate_key(bit_length=256)
            await self._store_key(con, connection, dek, insert=True)
            return dek
        try:
            return AESGCM(self.keyring.key(row["kid"])).decrypt(
                row["nonce"], row["wrapped"], _wrap_aad(connection, row["kid"])
            )
        except InvalidTag:
            raise SecretError(f"data key of {connection} does not open") from None

    async def _store_key(
        self, con: asyncpg.Connection, connection: str, dek: bytes, insert: bool
    ) -> None:
        kid = self.keyring.active
        nonce = os.urandom(NONCE_BYTES)
        wrapped = AESGCM(self.keyring.key(kid)).encrypt(nonce, dek, _wrap_aad(connection, kid))
        if insert:
            await con.execute(
                "INSERT INTO flow_secrets.data_keys (connection, kid, nonce, wrapped)"
                " VALUES ($1, $2, $3, $4)",
                connection,
                kid,
                nonce,
                wrapped,
            )
        else:
            await con.execute(
                "UPDATE flow_secrets.data_keys SET kid = $2, nonce = $3, wrapped = $4,"
                " wrapped_at = clock_timestamp() WHERE connection = $1",
                connection,
                kid,
                nonce,
                wrapped,
            )

    # -- values ---------------------------------------------------------------------

    async def put(self, connection: str, name: str, value: str, *, actor: str) -> dict[str, Any]:
        """Store or replace a value. Returns metadata only (SE-22)."""
        _check(CONNECTION, connection, "connection name")
        _check(NAME, name, "secret name")
        data = value.encode()
        if not data or len(data) > VALUE_MAX_BYTES:
            raise SecretError(f"a secret has 1 to {VALUE_MAX_BYTES} bytes")
        async with self.pool.acquire() as con, con.transaction():
            dek = await self._data_key(con, connection, create=True)
            nonce = os.urandom(NONCE_BYTES)
            sealed = AESGCM(dek).encrypt(nonce, data, _value_aad(connection, name))
            row = await con.fetchrow(
                "INSERT INTO flow_secrets.secret_values (connection, name, nonce, sealed, set_by)"
                " VALUES ($1, $2, $3, $4, $5) ON CONFLICT (connection, name) DO UPDATE"
                " SET nonce = $3, sealed = $4, set_by = $5, set_at = clock_timestamp(),"
                " version = flow_secrets.secret_values.version + 1"
                " RETURNING version, set_at",
                connection,
                name,
                nonce,
                sealed,
                actor,
            )
        return {
            "connection": connection,
            "name": name,
            "version": row["version"],
            "set_at": row["set_at"].isoformat(),
            "set_by": actor,
        }

    async def names(self, connection: str) -> list[dict[str, Any]]:
        """Names and metadata of the secrets of a connection, never values."""
        rows = await self.pool.fetch(
            "SELECT name, version, set_at, set_by FROM flow_secrets.secret_values"
            " WHERE connection = $1 ORDER BY name",
            connection,
        )
        return [
            {
                "name": r["name"],
                "version": r["version"],
                "set_at": r["set_at"].isoformat(),
                "set_by": r["set_by"],
            }
            for r in rows
        ]

    async def delete(self, connection: str, name: str) -> bool:
        status: str = await self.pool.execute(
            "DELETE FROM flow_secrets.secret_values WHERE connection = $1 AND name = $2",
            connection,
            name,
        )
        return status.endswith(" 1")

    async def read(self, connection: str, name: str) -> Secret:
        async with self.pool.acquire() as con:
            row = await con.fetchrow(
                "SELECT nonce, sealed FROM flow_secrets.secret_values"
                " WHERE connection = $1 AND name = $2",
                connection,
                name,
            )
            if row is None:
                raise SecretError(f"no secret {name} for connection {connection}")
            dek = await self._data_key(con, connection, create=False)
        try:
            data = AESGCM(dek).decrypt(row["nonce"], row["sealed"], _value_aad(connection, name))
        except InvalidTag:
            raise SecretError(f"secret {name} of {connection} does not open") from None
        return Secret(data.decode())

    # -- rotation (T-12) ------------------------------------------------------------

    async def rotate_master(self) -> int:
        """Rewrap every data key not wrapped with the active master key, one
        transaction per connection; reads go on during the rotation."""
        done = 0
        connections = await self.pool.fetch(
            "SELECT connection FROM flow_secrets.data_keys WHERE kid <> $1", self.keyring.active
        )
        for row in connections:
            async with self.pool.acquire() as con, con.transaction():
                dek = await self._data_key(con, row["connection"], create=True)
                await self._store_key(con, row["connection"], dek, insert=False)
                done += 1
        return done

    async def rotate_data_key(self, connection: str) -> int:
        """A new data key for one connection; every value is sealed again."""
        async with self.pool.acquire() as con, con.transaction():
            old = await self._data_key(con, connection, create=False)
            rows = await con.fetch(
                "SELECT name, nonce, sealed FROM flow_secrets.secret_values"
                " WHERE connection = $1 FOR UPDATE",
                connection,
            )
            new = AESGCM.generate_key(bit_length=256)
            for r in rows:
                aad = _value_aad(connection, r["name"])
                plain = AESGCM(old).decrypt(r["nonce"], r["sealed"], aad)
                nonce = os.urandom(NONCE_BYTES)
                await con.execute(
                    "UPDATE flow_secrets.secret_values SET nonce = $3, sealed = $4"
                    " WHERE connection = $1 AND name = $2",
                    connection,
                    r["name"],
                    nonce,
                    AESGCM(new).encrypt(nonce, plain, aad),
                )
            await self._store_key(con, connection, new, insert=False)
            return len(rows)

    async def kids_in_use(self) -> set[str]:
        rows = await self.pool.fetch("SELECT DISTINCT kid FROM flow_secrets.data_keys")
        return {r["kid"] for r in rows}


@dataclass
class OpenBaoSecrets:
    """External store over the OpenBao/Vault KV v2 API (SE-25).

    Login with the workload identity: the JWT of the service account (file
    ``jwt_path``) at the JWT auth method under ``role``. The client token is
    kept in memory only and renewed by a new login when it expires. Secret
    ``<connection>/<name>`` is field ``name`` of the KV v2 entry
    ``<mount>/data/<prefix>/<connection>``.
    """

    http: httpx.AsyncClient
    jwt_path: Path
    role: str
    mount: str = "secret"
    prefix: str = "flow"
    auth_path: str = "jwt"
    _token: str = field(default="", repr=False)

    async def _login(self) -> str:
        try:
            jwt = self.jwt_path.read_text().strip()
        except OSError as exc:
            raise SecretUnavailableError("workload identity token not readable") from exc
        try:
            answer = await self.http.post(
                f"/v1/auth/{self.auth_path}/login", json={"role": self.role, "jwt": jwt}
            )
        except httpx.HTTPError as exc:
            raise SecretUnavailableError("secret store not reachable") from exc
        if answer.status_code != 200:  # noqa: PLR2004
            raise SecretUnavailableError(f"secret store login refused ({answer.status_code})")
        token = str(answer.json().get("auth", {}).get("client_token", ""))
        if not token:
            raise SecretUnavailableError("secret store login without a token")
        self._token = token
        return token

    async def read(self, connection: str, name: str) -> Secret:
        _check(CONNECTION, connection, "connection name")
        _check(NAME, name, "secret name")
        path = f"/v1/{self.mount}/data/{self.prefix}/{connection}"
        for attempt in (0, 1):
            token = self._token or await self._login()
            try:
                answer = await self.http.get(path, headers={"X-Vault-Token": token})
            except httpx.HTTPError as exc:
                raise SecretUnavailableError("secret store not reachable") from exc
            if answer.status_code == 403 and attempt == 0:  # noqa: PLR2004 - token expired
                self._token = ""
                continue
            if answer.status_code == 404:  # noqa: PLR2004
                raise SecretError(f"no secret {name} for connection {connection}")
            if answer.status_code != 200:  # noqa: PLR2004
                raise SecretUnavailableError(f"secret store answered {answer.status_code}")
            data = answer.json().get("data", {}).get("data", {})
            if not isinstance(data, dict) or not isinstance(data.get(name), str):
                raise SecretError(f"no secret {name} for connection {connection}")
            return Secret(data[name])
        raise SecretUnavailableError("secret store refused the renewed token")


# -- connection registry of the core (ADR 0108) ---------------------------------------


class ListedSecrets(SecretProvider, Protocol):
    """A store that also names the secrets of a connection (the built-in one)."""

    async def names(self, connection: str) -> list[dict[str, Any]]: ...


def registry_link_of(config: Mapping[str, Any]) -> tuple[str, str] | None:
    """``(account, person)`` of ``config["registry"]``; None without a link."""
    if "registry" not in config:
        return None
    link = config["registry"]
    if not isinstance(link, dict) or set(link) != {"account", "person"}:
        raise SecretError("a registry link names exactly account and person")
    account, person = link["account"], link["person"]
    if not isinstance(account, str) or not REGISTRY_ACCOUNT.fullmatch(account):
        raise SecretError("the account of a registry link is 32 lower-case hex digits")
    if not isinstance(person, str) or not 1 <= len(person) <= REGISTRY_PERSON_MAX:
        raise SecretError(
            f"the person of a registry link has 1 to {REGISTRY_PERSON_MAX} characters"
        )
    return account, person


@dataclass(frozen=True)
class RegistryLink:
    """The link of the connection version in force, with the persons who agreed to it.

    ``created_by`` and ``data_owner`` are ``person_id`` values (the Keycloak
    user id, ADR 0069), the same identifier the registry takes as person.
    """

    account: str
    person: str
    created_by: str
    data_owner: str | None
    version: int
    hosts: tuple[str, ...]

    def consented(self) -> bool:
        """The registry trusts the service to name the person truthfully; Flow
        names only a person who created the version in force or approved it as
        its data owner."""
        return self.person in {self.created_by, self.data_owner}

    def names_target(self, host: str, port: int) -> bool:
        """Exact host after IDNA normalisation and exact port (443 when the
        connection names the host without one)."""
        name = _host(host)
        if not name:
            return False
        for entry in self.hosts:
            h, sep, p = entry.rpartition(":")
            named, named_port = (h, p) if sep and p.isdigit() else (entry, str(DEFAULT_PORT))
            if _host(named) == name and int(named_port) == port:
                return True
        return False


@dataclass
class ServiceToken:
    """Client-credentials token of ``flow-control`` at the realm, kept in
    memory and reused until shortly before it ends."""

    http: httpx.AsyncClient
    url: str
    client_id: str
    client_secret: str = field(repr=False)
    clock: Callable[[], float] = time.monotonic
    _token: str = field(default="", repr=False)
    _until: float = 0.0

    async def __call__(self, *, renew: bool = False) -> str:
        if self._token and not renew and self.clock() < self._until - TOKEN_MARGIN_S:
            return self._token
        self._token = ""
        try:
            answer = await self.http.post(
                self.url,
                data={
                    "grant_type": "client_credentials",
                    "client_id": self.client_id,
                    "client_secret": self.client_secret,
                },
            )
        except httpx.HTTPError as exc:
            raise SecretUnavailableError("identity provider not reachable") from exc
        try:
            body = answer.json()
        except ValueError:
            body = None
        if answer.status_code != 200 or not isinstance(body, dict):  # noqa: PLR2004
            raise SecretUnavailableError(f"service token refused ({answer.status_code})")
        token, expires = body.get("access_token"), body.get("expires_in", 60)
        if not isinstance(token, str) or not token or not isinstance(expires, int | float):
            raise SecretUnavailableError("service token answer without a token")
        self._token, self._until = token, self.clock() + float(expires)
        return token


def _host(name: str) -> str:
    """A host name in the form both sides compare: IDNA, lower case, no final dot."""
    try:
        return name.rstrip(".").encode("idna").decode("ascii").lower()
    except UnicodeError:
        return ""


# Values of one redemption: names and values come from one hand-over, and
# nothing is kept beyond it.
_REDEMPTION: ContextVar[dict[tuple[str, int, str, str], dict[str, Secret]] | None] = ContextVar(
    "registry_redemption", default=None
)


# HTTP status of the last answer of the registry in this task; the client
# tells only the code of a refusal (ADR 0158).
_STATUS: ContextVar[int | None] = ContextVar("registry_status", default=None)


async def _seen(response: httpx.Response) -> None:
    _STATUS.set(response.status_code)


# Correlation id of the run a redemption serves (PLT-19, FLO-33; ADR 0132):
# the registry writes it into its journal row of the use, so the use appears
# under the same id as the run in the audit and in "my uses".
_CORRELATION: ContextVar[str | None] = ContextVar("registry_correlation", default=None)


@contextlib.asynccontextmanager
async def one_redemption(correlation_id: str | None = None) -> AsyncIterator[None]:
    """Within this scope a linked connection asks the registry once, with
    ``correlation_id`` (an id the platform rule accepts; else none)."""
    token = _REDEMPTION.set({})
    marked = _CORRELATION.set(correlation_id if is_valid_correlation_id(correlation_id) else None)
    try:
        yield
    finally:
        _CORRELATION.reset(marked)
        _REDEMPTION.reset(token)


@dataclass
class RegistrySecrets:
    """Values of linked connections from the connection registry of the core
    (SE-25, ADR 0108); every other connection reads from ``fallback``.

    A connection is linked when the configuration of its version in force has
    ``{"registry": {"account": ..., "person": ...}}``. Its values come from
    ``POST /api/v1/use`` with the service token of ``flow-control``, through
    the client of the registry (ADR 0158), which seals them to a hybrid
    post-quantum key made for that one call together with the destination,
    the nonce of the call and an expiry, and opens them again. The destination is taken
    from the sealed claims only and must be a host the connection names, with
    its port, over TLS (plain text only with ``allow_plaintext``, for
    development). An unreachable registry or a refused service token fails the
    read (T-23), never with the values of the built-in store; a refusal that
    ends the sharing is :class:`ConnectionWithdrawnError`. Within
    ``one_redemption()`` the values of one hand-over serve names and reads;
    outside it every read asks the registry.
    """

    fallback: ListedSecrets
    links: Callable[[str], Awaitable[RegistryLink | None]]
    http: httpx.AsyncClient
    token: Callable[..., Awaitable[str]]
    service: str = REGISTRY_SERVICE
    allow_plaintext: bool = False
    client: ConnectClient = field(init=False, repr=False)
    # The same client with a renewed service token: each call decides on its
    # own whether it renews, so calls at the same time do not take each
    # other's renewal.
    renewing: ConnectClient = field(init=False, repr=False)

    def __post_init__(self) -> None:
        self.client = ConnectClient(self.http, self._token, service=self.service)
        self.renewing = ConnectClient(self.http, self._renewed, service=self.service)
        if _seen not in self.http.event_hooks["response"]:
            self.http.event_hooks["response"].append(_seen)

    async def _link(self, connection: str) -> RegistryLink | None:
        link = await self.links(connection)
        if link is not None and not link.consented():
            log.warning("registry link of connection %s without consent of its owner", connection)
            raise ConnectionWithdrawnError(
                f"registry link of {connection} without consent of its owner"
            )
        return link

    async def read(self, connection: str, name: str) -> Secret:
        link = await self._link(connection)
        if link is None:
            return await self.fallback.read(connection, name)
        values = await self._values(connection, link)
        if name not in values:
            raise SecretError(f"no secret {name} for connection {connection}")
        return values[name]

    async def names(self, connection: str) -> list[dict[str, Any]]:
        link = await self._link(connection)
        if link is None:
            return await self.fallback.names(connection)
        values = await self._values(connection, link)
        return [{"name": n, "source": "registry"} for n in sorted(values)]

    async def usable(self, connection: str) -> None:
        """Whether the registry lets Flow use the account of a linked
        connection now, asked without a hand-over: the list of the accounts
        the person lets Flow use carries no value and is no use of the
        account (ADR 0158). Raises :class:`ConnectionWithdrawnError` when the
        account is not among them; nothing for a connection that is not
        linked."""
        link = await self._link(connection)
        if link is None:
            return
        correlation = _CORRELATION.get()
        found = await self._ask(
            connection, lambda c: c.accounts(link.person, correlation_id=correlation)
        )
        if link.account not in {a.id for a in found}:
            raise ConnectionWithdrawnError(
                f"registry account of {connection} is not usable by Flow for its person"
            )

    async def _ask[T](self, connection: str, call: Callable[[ConnectClient], Awaitable[T]]) -> T:
        """One call of the registry; a refused service token is renewed once."""
        for client in (self.client, self.renewing):
            _STATUS.set(None)
            try:
                return await call(client)
            except ConnectError as exc:
                if exc.code == "CONNECT-UNAUTHENTICATED" and client is self.client:
                    continue
                raise _registry_error(connection, exc.code, _STATUS.get()) from None
            except (KeyError, TypeError, ValueError):
                raise SecretUnavailableError(
                    "connection registry answered in a form Flow cannot read"
                ) from None
        raise AssertionError("unreachable")  # pragma: no cover

    async def _values(self, connection: str, link: RegistryLink) -> dict[str, Secret]:
        key = (connection, link.version, link.account, link.person)
        scope = _REDEMPTION.get()
        if scope is not None and key in scope:
            return scope[key]
        values = await self._use(connection, link)
        if scope is not None:
            scope[key] = values
        return values

    async def _use(self, connection: str, link: RegistryLink) -> dict[str, Secret]:
        """One hand-over through the client of the registry. A refused service
        token is renewed once; the destination comes from the sealed claims
        only (the client puts them over the clear part)."""
        # One use of the account for its person, reported with the
        # correlation id of the run (PLT-53-A2: journal and "my uses").
        correlation = _CORRELATION.get()
        credentials = await self._ask(
            connection,
            lambda c: c.credentials(link.person, link.account, correlation_id=correlation),
        )
        try:
            info = credentials.account
            if not link.names_target(info.host, info.port):
                raise SecretError(
                    f"registry account of {connection} targets a host the connection does not name"
                )
            if not info.tls and not self.allow_plaintext:
                raise SecretError(f"registry account of {connection} targets a host without TLS")
            return {
                name: Secret(credentials.secret(name))
                for name in _value_names(credentials)
                if NAME.fullmatch(name)
            }
        finally:
            credentials.close()

    async def _token(self) -> str:
        return await self.token(renew=False)

    async def _renewed(self) -> str:
        return await self.token(renew=True)


def _value_names(credentials: Any) -> list[str]:
    """Names of the opened values. The client keeps them private and hands one
    out per name; the names are not secret."""
    return sorted(credentials._values or {})  # noqa: SLF001 - names only, never values


def _registry_error(connection: str, code: str, status: int | None = None) -> SecretError:
    """The refusal of the registry as Flow tells it apart, never with a value:
    withdrawn, refused, and everything else (a server error, an unknown code,
    no readable answer) as not answering."""
    code = code if REGISTRY_CODE.fullmatch(code) else "CONNECT-ERROR"
    server_error = status is not None and status >= SERVER_ERROR
    if code == "CONNECT-UNREACHABLE":
        return SecretUnavailableError("connection registry not reachable")
    if code in REGISTRY_WITHDRAWN and not server_error:
        return ConnectionWithdrawnError(
            f"connection registry refused the account of {connection} ({code})"
        )
    if code in REGISTRY_REFUSED and not server_error:
        if code == "CONNECT-SEALING":
            return SecretError("sealed values of the registry do not open (CONNECT-SEALING)")
        return SecretError(f"connection registry refused the account of {connection} ({code})")
    return SecretUnavailableError(f"connection registry unavailable ({code})")
