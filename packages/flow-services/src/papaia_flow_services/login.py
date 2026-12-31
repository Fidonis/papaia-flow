"""``flow login``: tokens of the command line, kept outside the repository.

On a platform a person signs in with the device grant (RFC 8628) of the public
client ``flow-cli`` (ADR 0129, ADR 0233): the command shows an address and a
code, the person opens the address in a browser and confirms the code there.
No password reaches the command. The password grant of the development client
``flow-dev-cli`` of the dev realm (ADR 0040) stays for the dev stack.

The token endpoint is ``--token-url`` (``FLOW_IDP_TOKEN_URL``) when given,
else the one the discovery document of the issuer names (ADR 0109); it is
stored with the tokens for the renewal. The device endpoint is ``--device-url``
(``FLOW_IDP_DEVICE_URL``), else the one of the discovery document.

Tokens are stored in ``$FLOW_CONFIG_DIR/token.json`` (default
``$XDG_CONFIG_HOME/papaia-flow`` or ``~/.config/papaia-flow``) with mode 0600.
An expired access token is renewed with the refresh token when it is used.
Signing out revokes the refresh token (RFC 7009) before it is deleted.
"""

from __future__ import annotations

import base64
import dataclasses
import hashlib
import json
import os
import secrets
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import httpx

from papaia_flow_services import cli_words, names
from papaia_flow_services.discovery import DiscoveryError, discover

DEV_ISSUER = "http://localhost:58080/realms/flow-dev"
DEV_CLIENT = "flow-dev-cli"
# Renew this many seconds before the access token expires.
MARGIN_S = 30.0
DEVICE_GRANT = "urn:ietf:params:oauth:grant-type:device_code"
# RFC 8628: the pause between two questions, and what ``slow_down`` adds.
DEVICE_PAUSE_S = 5.0
# A code is shown for at most this long, whatever the identity provider says.
DEVICE_MAX_S = 1800.0
_CODE_MAX = 64
# Signing out does not wait longer for the identity provider.
REVOKE_TIMEOUT_S = 10.0


class LoginError(Exception):
    pass


def config_dir(env: dict[str, str] | None = None) -> Path:
    env = dict(os.environ) if env is None else env
    if env.get("FLOW_CONFIG_DIR"):
        return Path(env["FLOW_CONFIG_DIR"])
    base = env.get("XDG_CONFIG_HOME") or str(Path(env.get("HOME", "~")).expanduser() / ".config")
    return Path(base) / "papaia-flow"


@dataclass(frozen=True)
class Tokens:
    issuer: str
    client_id: str
    access_token: str
    refresh_token: str
    expires_at: float
    refresh_expires_at: float
    # Empty in token files written before discovery: found again on renewal.
    token_url: str = ""
    # Where the refresh token is revoked (RFC 7009); empty: found when needed.
    revoke_url: str = ""

    def to_json(self) -> dict[str, Any]:
        return self.__dict__.copy()


def _endpoint(http: httpx.Client, issuer: str, token_url: str | None) -> str:
    if token_url:
        return token_url
    try:
        return discover(http, issuer).token_endpoint
    except DiscoveryError as exc:
        raise LoginError(f"no token endpoint of {issuer}: {exc}") from exc


def _object(answer: httpx.Response, issuer: str) -> dict[str, Any]:
    try:
        data = answer.json()
    except ValueError as exc:
        raise LoginError(f"{issuer} answered without JSON") from exc
    if not isinstance(data, dict):
        raise LoginError(f"{issuer} answered with something else than an object")
    return data


def _tokens(
    issuer: str, client_id: str, answer: httpx.Response, now: float, token_url: str
) -> Tokens:
    if answer.status_code != httpx.codes.OK:
        raise LoginError(f"sign-in refused by {issuer}: {_reason(answer)}")
    data = _object(answer, issuer)
    if not isinstance(data.get("access_token"), str):
        raise LoginError(f"{issuer} answered without a token")
    lives, renews = (_life(data.get(k)) for k in ("expires_in", "refresh_expires_in"))
    return Tokens(
        issuer=issuer,
        client_id=client_id,
        access_token=data["access_token"],
        refresh_token=str(data.get("refresh_token") or ""),
        expires_at=now + lives,
        # 0: the refresh token has no expiry of its own (offline session).
        refresh_expires_at=now + renews if renews else 0.0,
        token_url=token_url,
    )


def _life(value: object) -> float:
    ok = isinstance(value, int | float) and not isinstance(value, bool) and value > 0
    return float(value) if ok else 0.0  # type: ignore[arg-type]


def password_login(
    http: httpx.Client,
    user: str,
    password: str,
    *,
    issuer: str = DEV_ISSUER,
    client_id: str = DEV_CLIENT,
    token_url: str | None = None,
    now: float | None = None,
) -> Tokens:
    url = _endpoint(http, issuer, token_url)
    answer = http.post(
        url,
        data={
            "grant_type": "password",
            "client_id": client_id,
            "username": user,
            "password": password,
            "scope": "openid",
        },
    )
    return _tokens(issuer, client_id, answer, time.time() if now is None else now, url)


@dataclass(frozen=True)
class DeviceCode:
    """What the person is shown: the address to open and the code to confirm."""

    address: str
    code: str
    minutes: int


def _shown(answer: Any, issuer: str) -> DeviceCode:
    """The address and the code as they may be printed. Both come from the
    identity provider; an address that leaves https or a text with control
    characters is no address a person should be sent to."""
    address, code = answer.get("verification_uri"), answer.get("user_code")
    if not isinstance(address, str) or not isinstance(code, str):
        raise LoginError(f"{issuer} answered without an address or a code")
    parts = urlsplit(address)
    schemes = {"https"} if urlsplit(issuer).scheme == "https" else {"https", "http"}
    if parts.scheme not in schemes or not parts.netloc or not address.isprintable():
        raise LoginError(f"{issuer} named an address that is not safe to open")
    if not code.isprintable() or not 0 < len(code) <= _CODE_MAX:
        raise LoginError(f"{issuer} sent a code that cannot be shown")
    return DeviceCode(address, code, max(1, int(_seconds(answer.get("expires_in"), 600.0) // 60)))


def _seconds(value: object, default: float) -> float:
    ok = isinstance(value, int | float) and not isinstance(value, bool) and value > 0
    return min(float(value), DEVICE_MAX_S) if ok else default  # type: ignore[arg-type]


def claims(token: str) -> dict[str, Any]:
    """The claims of a token for display and an early message, unchecked: the
    API checks the token, this command decides nothing by it."""
    try:
        body = token.split(".")[1]
        found = json.loads(base64.urlsafe_b64decode(body + "=" * (-len(body) % 4)))
    except (IndexError, ValueError):
        return {}
    return found if isinstance(found, dict) else {}


def device_login(  # noqa: PLR0913 - addresses, clock and what the person is shown
    http: httpx.Client,
    show: Callable[[DeviceCode], None],
    *,
    issuer: str,
    client_id: str = names.CLI,
    token_url: str | None = None,
    device_url: str | None = None,
    sleep: Callable[[float], None] | None = None,
    clock: Callable[[], float] = time.time,
) -> Tokens:
    """Sign in with a browser anywhere: ``show`` tells the person address and
    code, then the token endpoint is asked until the person confirmed, refused
    or let the code expire. PKCE S256, because the platform asks it of every
    client."""
    token = _endpoint(http, issuer, token_url)
    device = device_url or _device_endpoint(http, issuer)
    verifier = secrets.token_urlsafe(64)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest())
    answer = http.post(
        device,
        data={
            "client_id": client_id,
            "scope": f"openid {names.API_SCOPE}",
            "code_challenge": challenge.rstrip(b"=").decode(),
            "code_challenge_method": "S256",
        },
    )
    if answer.status_code != httpx.codes.OK:
        raise LoginError(f"sign-in refused by {issuer}: {_reason(answer)}")
    started = _object(answer, issuer)
    show(_shown(started, issuer))
    pause = _seconds(started.get("interval"), DEVICE_PAUSE_S)
    end = clock() + _seconds(started.get("expires_in"), 600.0)
    while clock() < end:
        (sleep or time.sleep)(pause)
        answer = http.post(
            token,
            data={
                "grant_type": DEVICE_GRANT,
                "client_id": client_id,
                "device_code": str(started.get("device_code", "")),
                "code_verifier": verifier,
            },
        )
        error = None if answer.status_code == httpx.codes.OK else _error(answer)
        if error == "slow_down":
            pause += DEVICE_PAUSE_S
        elif error == "access_denied":
            raise DeniedError
        elif error == "expired_token":
            break
        elif error != "authorization_pending":
            found = _tokens(issuer, client_id, answer, clock(), token)
            audience = claims(found.access_token).get("aud")
            if audience != names.API and not (isinstance(audience, list) and names.API in audience):
                # Signed in, but the token opens nothing here: say so now
                # and not with the first refused command.
                raise NoAccessError
            return found
    raise ExpiredError


class NotSignedInError(LoginError):
    """No token is stored."""


class SessionEndedError(LoginError):
    """The stored token can no longer be renewed."""


class DeniedError(LoginError):
    """The person refused the sign-in in the browser."""


class ExpiredError(LoginError):
    """Nobody confirmed the code in time."""


class NoAccessError(LoginError):
    """The identity provider gives the client no token for papaia Flow."""


def _device_endpoint(http: httpx.Client, issuer: str) -> str:
    try:
        found = discover(http, issuer).device_authorization_endpoint
    except DiscoveryError as exc:
        raise LoginError(f"no sign-in address of {issuer}: {exc}") from exc
    if not found:
        raise LoginError(f"{issuer} offers no sign-in with a code")
    return found


def _error(answer: httpx.Response) -> str:
    try:
        return str(answer.json().get("error", ""))
    except (ValueError, AttributeError):
        return ""


def _reason(answer: httpx.Response) -> str:
    try:
        body = answer.json()
        said = body.get("error_description") or body.get("error")
    except (ValueError, AttributeError):
        said = answer.text
    return cli_words.clean(said or f"HTTP {answer.status_code}")


def refresh(http: httpx.Client, tokens: Tokens, now: float | None = None) -> Tokens:
    url = _endpoint(http, tokens.issuer, tokens.token_url)
    answer = http.post(
        url,
        data={
            "grant_type": "refresh_token",
            "client_id": tokens.client_id,
            "refresh_token": tokens.refresh_token,
        },
    )
    now = time.time() if now is None else now
    found = _tokens(tokens.issuer, tokens.client_id, answer, now, url)
    return dataclasses.replace(found, revoke_url=tokens.revoke_url)


def revoke(http: httpx.Client, tokens: Tokens) -> bool:
    """Make the refresh token useless at the identity provider (RFC 7009);
    False when that did not work. An access token that was issued already is
    valid until it expires, within minutes. Other clients in the browser session
    of the person go on: this is no logout at the identity provider."""
    if not tokens.refresh_token:
        return True
    try:
        url = tokens.revoke_url or discover(http, tokens.issuer).revocation_endpoint
        if not url:
            return False
        answer = http.post(
            url,
            data={
                "client_id": tokens.client_id,
                "token": tokens.refresh_token,
                "token_type_hint": "refresh_token",
            },
            timeout=REVOKE_TIMEOUT_S,
        )
    except (httpx.HTTPError, httpx.InvalidURL, DiscoveryError):
        return False
    return answer.status_code == httpx.codes.OK


def person(tokens: Tokens) -> str:
    return person_of(tokens.access_token)


def person_of(token: str) -> str:
    """The name in the token, for display; "" without one."""
    found = claims(token)
    return str(found.get("preferred_username") or found.get("name") or found.get("sub") or "")


def same_session(one: Tokens, other: Tokens) -> bool | None:
    """Whether both come from one session of one person: then revoking the
    older one would end the newer one with it. None when a token does not
    say whose it is or which session it belongs to."""
    a, b = claims(one.access_token), claims(other.access_token)
    for name in ("sub", "sid"):
        if not a.get(name) or not b.get(name):
            return None
        if a[name] != b[name]:
            return False
    return True


def save(tokens: Tokens, directory: Path) -> Path:
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    directory.chmod(0o700)  # also one that existed
    path = directory / "token.json"
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        json.dump(tokens.to_json(), fh)
    os.chmod(path, 0o600)
    return path


def load(directory: Path) -> Tokens | None:
    path = directory / "token.json"
    if not path.is_file():
        return None
    try:
        return Tokens(**json.loads(path.read_text("utf-8")))
    except (TypeError, ValueError):
        return None  # not written by this command: sign in again


def forget(directory: Path) -> bool:
    path = directory / "token.json"
    if path.is_file():
        path.unlink()
        return True
    return False


def access_token(directory: Path, http: httpx.Client, now: float | None = None) -> str:
    """A valid access token from the store, renewed if needed."""
    now = time.time() if now is None else now
    tokens = load(directory)
    if tokens is None:
        raise NotSignedInError("not signed in: run `flow login`")
    if tokens.expires_at - MARGIN_S > now:
        return tokens.access_token
    if not tokens.refresh_token or 0 < tokens.refresh_expires_at <= now:
        raise SessionEndedError("session expired: run `flow login` again")
    renewed = refresh(http, tokens, now)
    save(renewed, directory)
    return renewed.access_token
