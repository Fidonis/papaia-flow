"""``flow login``: tokens of the command line, kept outside the repository.

M1 signs in with the password grant of the development client ``flow-dev-cli``
of the dev realm (ADR 0040). The grant is a development convenience only; the
production sign-in of the command line (device grant) comes with M2.

The token endpoint is ``--token-url`` (``FLOW_IDP_TOKEN_URL``) when given,
else the one the discovery document of the issuer names (ADR 0109); it is
stored with the tokens for the renewal.

Tokens are stored in ``$FLOW_CONFIG_DIR/token.json`` (default
``$XDG_CONFIG_HOME/papaia-flow`` or ``~/.config/papaia-flow``) with mode 0600.
An expired access token is renewed with the refresh token when it is used.
"""

from __future__ import annotations

import json
import os
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx

from papaia_flow_services.discovery import DiscoveryError, discover

DEV_ISSUER = "http://localhost:58080/realms/flow-dev"
DEV_CLIENT = "flow-dev-cli"
# Renew this many seconds before the access token expires.
MARGIN_S = 30.0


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

    def to_json(self) -> dict[str, Any]:
        return self.__dict__.copy()


def _endpoint(http: httpx.Client, issuer: str, token_url: str | None) -> str:
    if token_url:
        return token_url
    try:
        return discover(http, issuer).token_endpoint
    except DiscoveryError as exc:
        raise LoginError(f"no token endpoint of {issuer}: {exc}") from exc


def _tokens(
    issuer: str, client_id: str, answer: httpx.Response, now: float, token_url: str
) -> Tokens:
    if answer.status_code != httpx.codes.OK:
        try:
            detail = answer.json().get("error_description") or answer.json().get("error")
        except ValueError:
            detail = answer.text[:200]
        raise LoginError(f"sign-in refused by {issuer}: {detail}")
    data = answer.json()
    return Tokens(
        issuer=issuer,
        client_id=client_id,
        access_token=str(data["access_token"]),
        refresh_token=str(data.get("refresh_token", "")),
        expires_at=now + float(data.get("expires_in", 0)),
        # 0: the refresh token has no expiry of its own (offline session).
        refresh_expires_at=(now + float(data["refresh_expires_in"]))
        if data.get("refresh_expires_in")
        else 0.0,
        token_url=token_url,
    )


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
    return _tokens(tokens.issuer, tokens.client_id, answer, now, url)


def save(tokens: Tokens, directory: Path) -> Path:
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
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
    return Tokens(**json.loads(path.read_text("utf-8")))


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
        raise LoginError("not signed in: run `flow login`")
    if tokens.expires_at - MARGIN_S > now:
        return tokens.access_token
    if not tokens.refresh_token or 0 < tokens.refresh_expires_at <= now:
        raise LoginError("session expired: run `flow login` again")
    renewed = refresh(http, tokens, now)
    save(renewed, directory)
    return renewed.access_token
