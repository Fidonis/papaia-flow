"""Shipped trigger provider ``webhook``: receive signed webhooks (AR-51, SE-40,
OP-34, OP-36; A8).

The receiver is the only part of Flow that senders outside reach (TB1). It
has no database and delivers only through the provider contract to
``flow-ingress`` (delivery mode ``stream``): every leased subscription is one
hook at ``POST /hooks/<path>``.

Signature profiles (SE-40; there is no unauthenticated mode):

* ``standard`` (default): Standard Webhooks. ``v1a`` (ed25519) with the
  sender's public keys from the subscription (``public_keys``); ``v1``
  (HMAC-SHA256) with a secret of at least 32 bytes (P-17). The time window
  is 300 s (P-17).
* ``hmac``: header, algorithm (``sha256``, ``sha512``), encoding (``hex``,
  ``base64``) and optional prefix (``sha256=``) per hook, as shops and
  repositories send it. The id comes from ``id_header`` or, without it, from
  the digest of the body; an optional ``timestamp_header`` adds the window.
* ``oidc``: ``Authorization: Bearer <JWT>`` of an issuer, audience and
  subject bound per hook (:mod:`papaia_flow_providers.webhook_oidc`); the
  event id is the token's ``jti``, the verified facts go to ``data.caller``.
  papaia Studio's gateway egress delivers this way.
* ``mtls``: the client certificate, verified by the TLS listener against
  ``FLOW_WEBHOOK_CLIENT_CA``, must carry one of the hook's
  ``client_names`` (DNS name or common name) and, if listed, one of its
  ``client_fingerprints`` (SHA-256 of the certificate). Served only on the
  TLS listener; on the plain one such a hook answers ``401``.

Secrets never travel in the subscription. A hook that needs one names an
approved connection; the receiver redeems its lease for it at every refresh
of the hooks, at least every 60 s (ADR 0089, OP-85, P-09). Without a secret
such a hook is refused and listed in ``errors``, it is never served unsigned.

Answers carry no internals: ``202`` only after ``flow-ingress`` accepted the
event (OP-36), or the answer a hook declares (ADR 0121): with ``ack`` the
fixed answer of the release, with ``step`` the answer of an ``answer`` step
of the run within a bounded wait, else the fallback; the caller is held only
after the event was accepted; ``401`` for any signature problem, ``404`` for an unknown
path, ``413`` above the limit, ``503`` with ``Retry-After`` when Flow cannot
take the event (the sender retries). A repeated delivery id is accepted
again and removed by Flow's duplicate window (GW-26: ``(source, id)``, 24 h),
so a delivery that failed before can be retried with the same id.

A body up to :data:`BODY_MAX_BYTES` travels inside the event envelope
(GW-51). A larger one, up to GW-04 (1 MiB; ``max_body_bytes`` of a hook
only lowers it, FLO-56), goes by claim-check (AR-62, ADR 0090): it is uploaded
as an artifact of the subscription after the signature check, and the event
carries ``data.body_artifact`` and names it in ``flowartifacts``.

Query parameters reach the event only by name: ``query`` of a hook lists the
names kept in ``data.query``, like ``headers``. The signature of a hook covers
the body, not the address, and some senders put a token into the query; a
parameter nobody named never reaches a run. A form post
(``application/x-www-form-urlencoded``) carries its fields in ``data.form``
next to the raw ``body``. A name given once is a text, a name given more
often a list of texts.
"""

from __future__ import annotations

import asyncio
import base64
import binascii
import datetime as dt
import hashlib
import hmac
import json
import re
import ssl
import time
import urllib.parse
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any

import httpx
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import Route

from papaia_flow_contract import answer as answers
from papaia_flow_contract import signing
from papaia_flow_contract.key_set import KeysUnavailableError
from papaia_flow_providers import webhook_oidc as oidc
from papaia_flow_providers.form_texts import with_texts
from papaia_flow_sdk import SecretRedeemer, StaleLeaseError, provider_app

EVENT_TYPE = "papaia.flow.webhook.received.v1"
BODY_MAX_BYTES = 48 * 1024  # inside the 64 KiB envelope of GW-51
BODY_LIMIT_BYTES = 1024 * 1024  # GW-04 default
# FLO-56-A1 (ADR 0131): no hook takes more than 1 MiB; a hook only lowers the limit.
BODY_LIMIT_MAX_BYTES = BODY_LIMIT_BYTES
SECRETS_KEEP_S = 50.0  # P-09: a hook's secret is at most 60 s old
HEADERS_MAX = 20
QUERY_MAX = 20
FORM_FIELDS_MAX = 200
ID_MAX_CHARS = 200
_PATH = re.compile(r"^[a-z0-9][a-z0-9-]{7,62}$")
_HEADER = re.compile(r"^[A-Za-z0-9-]{1,64}$")
_PARAM = re.compile(r"^[A-Za-z0-9_.\[\]-]{1,64}$")
DIGESTS = {"sha256": hashlib.sha256, "sha512": hashlib.sha512}
SecretSource = Callable[[dict[str, Any]], Awaitable[list[bytes]]]

MANIFEST: dict[str, Any] = {
    "apiVersion": "provider.flow.papaia/v1alpha",
    "kind": "Provider",
    "metadata": {
        "name": "webhook",
        "vendor": "fidonis",
        "version": "0.1.0",
        "license": "MIT",
        "contract": "v1alpha",
    },
    "spec": {
        "endpoint": {"base_path": "/v1", "auth": ["mtls"]},
        "triggers": [
            {
                "name": "receive",
                "version": 1,
                "title": {
                    "en": "Receive a webhook from a system",
                    "de": "Webhook eines Systems empfangen",
                },
                "delivery": "stream",
                "guarantee": "at_least_once",
                "replay": "none",
                "ordering": "none",
                "instances": "single",
                "config_schema": {
                    "type": "object",
                    "required": ["path"],
                    "properties": {
                        "path": {"type": "string", "pattern": _PATH.pattern},
                        "profile": {"enum": ["standard", "hmac", "oidc", "mtls"]},
                        "public_keys": {"type": "array", "items": {"type": "string"}},
                        "header": {"type": "string"},
                        "algorithm": {"enum": list(DIGESTS)},
                        "encoding": {"enum": ["hex", "base64"]},
                        "prefix": {"type": "string"},
                        "id_header": {"type": "string"},
                        "timestamp_header": {"type": "string"},
                        "headers": {
                            "type": "array",
                            "items": {"type": "string"},
                            "maxItems": HEADERS_MAX,
                        },
                        "query": {
                            "type": "array",
                            "items": {"type": "string"},
                            "maxItems": QUERY_MAX,
                        },
                        "issuer": {"type": "string"},
                        "audience": {"type": "string"},
                        "jwks_url": {"type": "string"},
                        "jwks": {"type": "object"},
                        "subjects": {"type": "array", "items": {"type": "string"}},
                        "actors": {"type": "array", "items": {"type": "string"}},
                        "leeway_s": {"type": "integer", "minimum": 0, "maximum": 60},
                        "client_names": {"type": "array", "items": {"type": "string"}},
                        "client_fingerprints": {"type": "array", "items": {"type": "string"}},
                        "max_body_bytes": {
                            "type": "integer",
                            "minimum": 1,
                            "maximum": BODY_LIMIT_MAX_BYTES,
                        },
                    },
                },
                "events": [
                    {
                        "type": EVENT_TYPE,
                        "envelope": ["time", "datacontenttype"],
                        "data_schema": {
                            "type": "object",
                            "required": ["content_type"],
                            "properties": {
                                "body": {},
                                "body_artifact": {
                                    "type": "object",
                                    "required": ["ref", "size", "sha256", "media_type"],
                                },
                                "content_type": {"type": "string"},
                                "headers": {"type": "object"},
                                "query": {"type": "object"},
                                "form": {"type": "object"},
                                "caller": {
                                    "description": "Verified facts of profile oidc.",
                                    "type": "object",
                                },
                            },
                        },
                    }
                ],
                "trust": "untrusted",
                "data_class_hint": "internal",
            }
        ],
    },
}
MANIFEST = with_texts(MANIFEST)


class HookError(ValueError):
    """A subscription that cannot be served as a hook."""


class Refused(Exception):  # noqa: N818 - an answer, not a fault
    def __init__(self, status: int, reason: str) -> None:
        super().__init__(reason)
        self.status = status


@dataclass(frozen=True)
class Hook:
    subscription: str
    epoch: int
    source: str
    path: str
    profile: str
    keys: signing.SigningKeys | None = None
    secrets: tuple[bytes, ...] = ()
    header: str = ""
    algorithm: str = "sha256"
    encoding: str = "hex"
    prefix: str = ""
    id_header: str = ""
    timestamp_header: str = ""
    headers: tuple[str, ...] = field(default_factory=tuple)
    query: tuple[str, ...] = field(default_factory=tuple)
    oidc: oidc.OidcPolicy | None = None
    client_names: tuple[str, ...] = ()
    client_fingerprints: tuple[str, ...] = ()
    max_body: int = BODY_LIMIT_BYTES
    # How the caller is answered (ADR 0121); None: 202 as always.
    answer: answers.Policy | None = None

    @classmethod
    def from_subscription(cls, sub: dict[str, Any], secrets: list[bytes]) -> Hook:
        config = sub.get("config") or {}
        path = config.get("path")
        if not isinstance(path, str) or not _PATH.match(path):
            raise HookError("path: 8 to 63 lowercase letters, digits or dashes")
        kept = tuple(str(h).lower() for h in config.get("headers", []))
        if len(kept) > HEADERS_MAX or not all(_HEADER.match(h) for h in kept):
            raise HookError("headers: header names, at most 20")
        limit = config.get("max_body_bytes", BODY_LIMIT_BYTES)
        if not isinstance(limit, int) or not 0 < limit <= BODY_LIMIT_MAX_BYTES:
            raise HookError("max_body_bytes: at most 1 MiB (GW-04, FLO-56)")
        try:
            answer_policy = answers.policy(config)
        except answers.AnswerError as exc:
            raise HookError(f"answer: {exc}") from exc
        base: dict[str, Any] = {
            "subscription": str(sub["id"]),
            "epoch": int(sub["epoch"]),
            "source": str(sub["source"]),
            "path": path,
            "headers": kept,
            "query": _query_names(config),
            "max_body": limit,
            "answer": answer_policy,
        }
        profile = config.get("profile", "standard")
        if profile == "standard":
            public = tuple(str(k) for k in config.get("public_keys", []))
            if not public and not secrets:
                raise HookError("standard profile needs public keys or a delivered secret")
            try:
                keys = signing.SigningKeys(secrets=tuple(secrets), public_keys=public)
            except ValueError as exc:
                raise HookError(str(exc)) from exc
            return cls(profile=profile, keys=keys, **base)
        if profile == "hmac":
            return cls._hmac(config, secrets, base)
        if profile == "oidc":
            try:
                policy = oidc.OidcPolicy.from_config(config)
            except ValueError as exc:
                raise HookError(str(exc)) from exc
            return cls(profile=profile, oidc=policy, **base)
        if profile == "mtls":
            return cls._mtls(config, base)
        raise HookError(f"unknown profile {profile!r}")

    @classmethod
    def _mtls(cls, config: dict[str, Any], base: dict[str, Any]) -> Hook:
        names = tuple(str(n).lower() for n in config.get("client_names", []) if n)
        if not names:
            raise HookError("mtls profile needs client_names")
        prints = tuple(
            str(f).lower().replace(":", "") for f in config.get("client_fingerprints", [])
        )
        if not all(re.fullmatch(r"[0-9a-f]{64}", f) for f in prints):
            raise HookError("client_fingerprints: SHA-256 in hex")
        id_header = str(config.get("id_header", ""))
        if id_header and not _HEADER.match(id_header):
            raise HookError(f"invalid header name {id_header!r}")
        return cls(
            profile="mtls",
            client_names=names,
            client_fingerprints=prints,
            id_header=id_header.lower(),
            **base,
        )

    def verify_peer(self, peer: dict[str, Any] | None, body: bytes, headers: dict[str, str]) -> str:
        """Delivery id of an mtls hook; raises :class:`Refused` (401)."""
        if not peer or not peer.get("cert"):
            raise Refused(401, "no client certificate")
        cert = peer["cert"]
        names = {str(v).lower() for k, v in cert.get("subjectAltName", ()) if k == "DNS"}
        names |= {
            str(v).lower() for rdn in cert.get("subject", ()) for k, v in rdn if k == "commonName"
        }
        if not names & set(self.client_names):
            raise Refused(401, "client name")
        if self.client_fingerprints and peer.get("sha256") not in self.client_fingerprints:
            raise Refused(401, "client fingerprint")
        msg_id = headers.get(self.id_header, "") if self.id_header else ""
        return msg_id or "sha256:" + hashlib.sha256(body).hexdigest()

    @classmethod
    def _hmac(cls, config: dict[str, Any], secrets: list[bytes], base: dict[str, Any]) -> Hook:
        if not secrets:
            raise HookError("hmac profile needs a delivered secret")
        if any(len(s) < signing.SECRET_MIN_BYTES for s in secrets):
            raise HookError(f"a secret has at least {signing.SECRET_MIN_BYTES} bytes (P-17)")
        names = {k: str(config.get(k, "")) for k in ("header", "id_header", "timestamp_header")}
        if not names["header"]:
            raise HookError("hmac profile needs the signature header")
        for value in names.values():
            if value and not _HEADER.match(value):
                raise HookError(f"invalid header name {value!r}")
        algorithm = str(config.get("algorithm", "sha256"))
        encoding = str(config.get("encoding", "hex"))
        if algorithm not in DIGESTS or encoding not in ("hex", "base64"):
            raise HookError("algorithm sha256|sha512, encoding hex|base64")
        return cls(
            profile="hmac",
            secrets=tuple(secrets),
            algorithm=algorithm,
            encoding=encoding,
            prefix=str(config.get("prefix", "")),
            header=names["header"].lower(),
            id_header=names["id_header"].lower(),
            timestamp_header=names["timestamp_header"].lower(),
            **base,
        )

    def verify(self, headers: dict[str, str], body: bytes, now: float) -> str:
        """The delivery id; raises :class:`Refused` (401) for any problem."""
        if self.profile == "standard":
            assert self.keys is not None  # noqa: S101 - set for this profile
            try:
                return signing.verify(headers, body, self.keys, now=now)
            except signing.SignatureError as exc:
                raise Refused(401, exc.reason) from exc
        given = headers.get(self.header, "")
        if not given.startswith(self.prefix):
            raise Refused(401, "signature")
        raw = given[len(self.prefix) :].strip()
        try:
            sent = (
                bytes.fromhex(raw)
                if self.encoding == "hex"
                else base64.b64decode(raw, validate=True)
            )
        except (ValueError, binascii.Error) as exc:
            raise Refused(401, "signature") from exc
        digest = DIGESTS[self.algorithm]
        if not any(
            hmac.compare_digest(hmac.new(s, body, digest).digest(), sent) for s in self.secrets
        ):
            raise Refused(401, "signature")
        if self.timestamp_header:
            try:
                stamp = int(headers.get(self.timestamp_header, ""))
            except ValueError as exc:
                raise Refused(401, "timestamp") from exc
            if abs(now - stamp) > signing.WINDOW_S:
                raise Refused(401, "timestamp")
        msg_id = headers.get(self.id_header, "") if self.id_header else ""
        return msg_id or "sha256:" + hashlib.sha256(body).hexdigest()


def _body(content_type: str, body: bytes) -> Any:
    kind = content_type.split(";", 1)[0].strip().lower()
    if kind == "application/json" or kind.endswith("+json"):
        try:
            return json.loads(body)
        except (ValueError, UnicodeDecodeError) as exc:
            raise Refused(400, "body is no JSON") from exc
    if kind.startswith("text/") or kind == "application/x-www-form-urlencoded":
        try:
            return body.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise Refused(415, "body is no UTF-8 text") from exc
    raise Refused(415, "content type not accepted")


def _query_names(config: dict[str, Any]) -> tuple[str, ...]:
    names = config.get("query", [])
    if (
        not isinstance(names, list)
        or len(names) > QUERY_MAX
        or not all(isinstance(n, str) and _PARAM.match(n) for n in names)
    ):
        raise HookError(f"query: parameter names, at most {QUERY_MAX}")
    return tuple(names)


def _fields(text: str, most: int) -> dict[str, str | list[str]]:
    """Name/value pairs of a query or form body; a repeated name is a list."""
    try:
        pairs = urllib.parse.parse_qsl(
            text, keep_blank_values=True, errors="strict", max_num_fields=most
        )
    except (ValueError, UnicodeDecodeError) as exc:
        raise Refused(400, "fields not readable") from exc
    out: dict[str, str | list[str]] = {}
    for name, value in pairs:
        had = out.get(name)
        if had is None:
            out[name] = value
        elif isinstance(had, list):
            had.append(value)
        else:
            out[name] = [had, value]
    return out


def _kept(hook: Hook, headers: dict[str, str], query: str) -> dict[str, Any]:
    """The headers and query parameters the hook names, nothing else."""
    out: dict[str, Any] = {}
    if hook.headers:
        out["headers"] = {h: headers[h] for h in hook.headers if h in headers}
    if hook.query:
        given = _fields(query, FORM_FIELDS_MAX)
        out["query"] = {n: given[n] for n in hook.query if n in given}
    return out


def _form(content_type: str, parsed: Any) -> dict[str, Any]:
    """The fields of a form post; nothing for other media types."""
    if content_type.split(";", 1)[0].strip().lower() != "application/x-www-form-urlencoded":
        return {}
    return {"form": _fields(str(parsed), FORM_FIELDS_MAX)}


def event_id(hook: Hook, msg_id: str) -> str:
    text = f"{hook.path}/{msg_id}"
    if len(text) <= ID_MAX_CHARS:
        return text
    return f"{hook.path}/sha256:{hashlib.sha256(msg_id.encode()).hexdigest()}"


async def _no_secrets(_sub: dict[str, Any]) -> list[bytes]:
    return []


def lease_secrets(redeemer: SecretRedeemer, clock: Callable[[], float] = time.time) -> SecretSource:
    """Secrets of a hook's connection by lease redemption (ADR 0089): asked
    again when the kept values are older than :data:`SECRETS_KEEP_S`, so a
    rotated or withdrawn secret takes effect within 60 s (P-09)."""
    kept: dict[tuple[str, int], tuple[float, list[bytes]]] = {}

    async def source(sub: dict[str, Any]) -> list[bytes]:
        if not sub.get("connection"):
            return []
        key = (str(sub["id"]), int(sub["epoch"]))
        now = clock()
        held = kept.get(key)
        if held is not None and now - held[0] < SECRETS_KEEP_S:
            return held[1]
        got = await redeemer.connection(key[0], key[1], clock)
        values = [str(got["secrets"][n]).encode() for n in sorted(got["secrets"])]
        for old in [k for k in kept if k[0] == key[0]]:
            del kept[old]
        kept[key] = (now, values)
        return values

    return source


# Callers held for the answer of their run (ADR 0121); above the bound a
# caller gets the fallback at once.
WAITS_PER_HOOK = 20
WAITS_TOTAL = 100


class WebhookReceiver:
    """Hooks of the leased subscriptions and their delivery to Flow."""

    def __init__(  # noqa: PLR0913 - test seams and bounds
        self,
        client: Any,
        secrets: SecretSource | None = None,
        clock: Callable[[], float] = time.time,
        jwks: oidc.JwksCache | None = None,
        *,
        waits_per_hook: int = WAITS_PER_HOOK,
        waits_total: int = WAITS_TOTAL,
    ) -> None:
        self.client = client
        self.secrets = secrets or _no_secrets
        self.clock = clock
        self.jwks = jwks
        self.revision: str | None = None
        self.hooks: dict[str, Hook] = {}
        self.errors: dict[str, str] = {}
        self.waits_per_hook = waits_per_hook
        self.waits_total = waits_total
        self._held: dict[str, int] = {}

    async def refresh(self, wait_s: float = 0.0) -> None:
        listing = await self.client.subscriptions(wait_s=wait_s, revision=self.revision)
        self.revision = listing["revision"]
        hooks: dict[str, Hook] = {}
        errors: dict[str, str] = {}
        taken: set[str] = set()
        for sub in listing["subscriptions"]:
            try:
                hook = Hook.from_subscription(sub, await self.secrets(sub))
            except (HookError, KeyError, TypeError, ValueError) as exc:
                errors[str(sub.get("id"))] = str(exc)
                continue
            except Exception as exc:  # noqa: BLE001 - a redemption that failed
                errors[str(sub.get("id"))] = "secret not available: " + type(exc).__name__
                continue
            if hook.path in taken or hook.path in hooks:
                # Two subscriptions on one path: neither is served (fail closed).
                errors[hook.subscription] = f"path {hook.path} used twice"
                other = hooks.pop(hook.path, None)
                if other is not None:
                    errors[other.subscription] = f"path {hook.path} used twice"
                taken.add(hook.path)
                continue
            hooks[hook.path] = hook
        self.hooks, self.errors = hooks, errors
        if self.jwks is not None:
            self.jwks.keep(h.oidc.jwks_url for h in hooks.values() if h.oidc is not None)

    def limit(self, path: str) -> int:
        """Largest body the hook at ``path`` takes (GW-04)."""
        hook = self.hooks.get(path)
        return hook.max_body if hook is not None else BODY_MAX_BYTES

    async def _identify(
        self, hook: Hook, headers: dict[str, str], body: bytes, peer: dict[str, Any] | None
    ) -> tuple[str, dict[str, Any] | None]:
        """Delivery id and, for ``oidc``, the verified claims; Refused (401;
        503 while the keys of the sender's issuer are not available)."""
        if hook.profile == "mtls":
            return hook.verify_peer(peer, body, headers), None
        if hook.oidc is not None:
            try:
                claims = await oidc.verify(
                    hook.oidc, headers.get("authorization", ""), self.jwks, self.clock()
                )
            except oidc.TokenRefusedError as exc:
                raise Refused(401, exc.reason) from exc
            except KeysUnavailableError as exc:
                # The token may be valid: the sender shall try again.
                raise Refused(503, "keys of the issuer not available") from exc
            return str(claims["jti"]), claims
        return hook.verify(headers, body, self.clock()), None

    @property
    def waiting(self) -> int:
        return sum(self._held.values())

    async def answer(self, hook: Hook, event: str) -> answers.Answer | None:
        """The answer for the caller of an accepted event (ADR 0121): None
        for 202 as always, the fixed answer for ``ack``, the run's answer
        for ``step`` or else the fallback. Never raises."""
        policy = hook.answer
        if policy is None:
            return None
        if policy.mode == "ack":
            return policy.fallback
        held = self._held.get(hook.path, 0)
        if held >= self.waits_per_hook or self.waiting >= self.waits_total:
            return policy.fallback
        self._held[hook.path] = held + 1
        try:
            state = await self.client.await_answer(hook.subscription, event, policy.timeout_s)
            if isinstance(state, dict) and state.get("state") == "answered":
                return answers.from_wire(state.get("answer"))
        except (answers.AnswerError, httpx.HTTPError, OSError, TimeoutError, ValueError):
            pass
        finally:
            self._held[hook.path] -= 1
            if not self._held[hook.path]:
                del self._held[hook.path]
        return policy.fallback

    async def receive(
        self,
        path: str,
        headers: dict[str, str],
        body: bytes,
        peer: dict[str, Any] | None = None,
        query: str = "",
    ) -> answers.Answer | None:
        """Verify and deliver; returns when Flow accepted, else raises
        Refused. The result is the answer for the caller, None for 202."""
        hook = self.hooks.get(path)
        if hook is None:
            raise Refused(404, "unknown hook")
        if len(body) > hook.max_body:
            raise Refused(413, "too large")
        msg_id, claims = await self._identify(hook, headers, body, peer)
        content_type = headers.get("content-type", "application/json")
        parsed = _body(content_type, body)
        data: dict[str, Any] = {"content_type": content_type}
        if claims is not None:
            try:
                data["caller"] = oidc.caller(claims, parsed)
            except oidc.TokenRefusedError as exc:
                raise Refused(401, exc.reason) from exc
        data |= _kept(hook, headers, query)
        stamp = dt.datetime.fromtimestamp(self.clock(), dt.UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
        event: dict[str, Any] = {
            "specversion": "1.0",
            "id": event_id(hook, msg_id),
            "source": hook.source,
            "type": EVENT_TYPE,
            "time": stamp,
            "datacontenttype": "application/json",
            "data": data,
        }
        try:
            if len(body) > BODY_MAX_BYTES:
                # Claim-check (AR-62, ADR 0090): checked first, then uploaded.
                media = content_type.split(";", 1)[0].strip() or "application/octet-stream"
                art = await self.client.upload_artifact(body, media, subscription=hook.subscription)
                data["body_artifact"] = {k: art[k] for k in ("ref", "size", "sha256", "media_type")}
                event["flowartifacts"] = art["ref"]
            else:
                data["body"] = parsed
                data |= _form(content_type, parsed)
            results = await self.client.deliver_all(hook.subscription, hook.epoch, [event], None)
        except StaleLeaseError as exc:
            self.hooks.pop(path, None)
            raise Refused(503, "lease moved") from exc
        except (httpx.HTTPError, OSError, TimeoutError) as exc:
            raise Refused(503, "flow not reachable") from exc
        status = results[0].get("status") if results else None
        if status in ("accepted", "duplicate"):
            # Accepted first (OP-36); only then is the caller held.
            return await self.answer(hook, str(event["id"]))
        if results and results[0].get("reason") == "too_large":
            raise Refused(413, "too large")
        raise Refused(503, "not accepted")

    def app(self) -> Starlette:
        async def hook(request: Request) -> Response:
            path = request.path_params["path"]
            limit = self.limit(path)
            declared = request.headers.get("content-length")
            if declared is not None and (not declared.isdigit() or int(declared) > limit):
                return _answer(413)
            body = b""
            async for chunk in request.stream():
                body += chunk
                if len(body) > limit:
                    return _answer(413)
            headers = {k.lower(): v for k, v in request.headers.items()}
            try:
                given = await self.receive(
                    path, headers, body, _peer(request), query=request.url.query
                )
            except Refused as refused:
                return _answer(refused.status)
            if given is None:
                return _answer(202)
            return Response(
                given.body, status_code=given.status, headers=answers.response_headers(given)
            )

        async def health(_request: Request) -> Response:
            return JSONResponse({"status": "ok" if self.revision is not None else "unavailable"})

        # FLO-56-A6: the strict content policy on every answer.
        return answers.SafeApp(
            routes=[
                Route("/hooks/{path}", hook, methods=["POST"]),
                Route("/healthz", health, methods=["GET"]),
            ]
        )

    async def run(self, stop: asyncio.Event, wait_s: float = 12.0) -> None:  # pragma: no cover
        """Open a session, then keep the hooks in step with the leases."""
        await self.client.open()
        while not stop.is_set():
            await self.refresh(wait_s=wait_s)


def _peer(request: Request) -> dict[str, Any] | None:
    """The client certificate the TLS listener verified (``MTLSProtocol``):
    parsed fields and the SHA-256 of the DER form; None on the plain listener."""
    tls = request.scope.get("extensions", {}).get("tls")
    if not isinstance(tls, dict) or not tls.get("papaia.peer"):
        return None
    chain = tls.get("client_cert_chain") or []
    der = ssl.PEM_cert_to_DER_cert(chain[0]) if chain else b""
    return {"cert": tls["papaia.peer"], "sha256": hashlib.sha256(der).hexdigest()}


_TEXT = {202: "accepted", 400: "bad request", 401: "unauthorized", 404: "not found"}
_TEXT |= {413: "too large", 415: "unsupported media type", 503: "unavailable"}


def _answer(status: int) -> Response:
    headers = {"retry-after": "30"} if status == 503 else {}  # noqa: PLR2004
    return JSONResponse({"status": _TEXT.get(status, "error")}, status_code=status, headers=headers)


def create_app() -> Starlette:
    """Provider side for Flow (manifest, health, connection check)."""

    async def check(_connection: dict[str, Any]) -> None:
        return None

    return provider_app(MANIFEST, check=check)
