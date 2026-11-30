"""Answer to the caller of a webhook (ADR 0121): shared rules.

The trigger of a workflow declares in ``answer`` how its caller is answered
(``mode: ack`` the fixed answer at once, ``mode: step`` the answer of an
``answer`` step of the run, at most ``timeout_s``), the audience of the
answer (``data_class``) and the ``fallback``. The activation copies the
declaration into the subscription's config under :data:`CONFIG_KEY`.

Three places apply these rules and must agree: flow-control when the step
writes the answer, flow-ingress when it hands the answer out, and the
receiver of the webhook when it sends it. Nothing here touches a database.

Bounds:

* status from :data:`STATUSES` (no redirect, no server error: an answer
  never sends the caller elsewhere and never tells it to retry an event
  that was accepted);
* media type ``application/json`` or ``text/plain``; never HTML;
* headers only from :data:`HEADERS`, values printable and short; nothing of
  the request is reflected;
* body at most :data:`BODY_MAX_BYTES` (GW-05 allows 64 KiB);
* every answer carries ``cache-control: no-store`` and
  ``x-content-type-options: nosniff``.

:class:`SafeApp` puts the strict content policy (:data:`CONTENT_POLICY`) on
every answer of a surface, whatever the handler sets and also on the answer
to a failed handler: an answer of Flow is data, never a document that loads,
runs or frames anything.
"""

from __future__ import annotations

import base64
import hashlib
import json
import math
import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from starlette.applications import Starlette
from starlette.types import ASGIApp, Message, Receive, Scope, Send

CONFIG_KEY = "answer"
MODES = ("ack", "step")
STATUSES = (200, 201, 202, 204, 400, 404, 409, 422)
MEDIA_TYPES = ("application/json", "text/plain")
HEADERS = ("content-language", "etag", "last-modified", "retry-after")
HEADER_VALUE_MAX = 200
CLASSES = ("public", "internal")
BODY_MAX_BYTES = 16 * 1024
TIMEOUT_DEFAULT_S = 10
TIMEOUT_MAX_S = 30
# GW-05: a synchronous answer within 10 s. An installation may raise the
# ceiling up to TIMEOUT_MAX_S; under kritis it stays at GW-05.
TIMEOUT_DEFAULT_CEILING_S = 10
CEILING_ENV = "FLOW_ANSWER_TIMEOUT_MAX_S"
# How long an answer is kept for a repeated delivery of the same event.
KEEP_S = 3600
DEFAULT_FALLBACK: dict[str, Any] = {
    "status": 202,
    "media_type": "application/json",
    "body": {"status": "accepted"},
}
_VALUE = re.compile(r"^[\x20-\x7e]*$")
# No script, style, image, frame, form target or base URL from anywhere.
CONTENT_POLICY = "default-src 'none'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'"
SAFETY_HEADERS = (
    (b"content-security-policy", CONTENT_POLICY.encode()),
    (b"x-content-type-options", b"nosniff"),
    (b"referrer-policy", b"no-referrer"),
)


class SafetyHeaders:
    """ASGI middleware: :data:`SAFETY_HEADERS` on every HTTP answer, replacing
    what the handler set under the same names."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        names = {name for name, _ in SAFETY_HEADERS}

        async def guarded(message: Message) -> None:
            if message["type"] == "http.response.start":
                kept = [h for h in message.get("headers", []) if h[0].lower() not in names]
                message = {**message, "headers": [*kept, *SAFETY_HEADERS]}
            await send(message)

        await self.app(scope, receive, guarded)


class SafeApp(Starlette):
    """A Starlette application with :class:`SafetyHeaders` around everything,
    the answer to an unhandled error included."""

    def build_middleware_stack(self) -> ASGIApp:
        return SafetyHeaders(super().build_middleware_stack())


class AnswerError(ValueError):
    """An answer or a declaration outside the bounds; ``reason`` names the part."""

    def __init__(self, reason: str, detail: str = "") -> None:
        super().__init__(f"{reason}: {detail}" if detail else reason)
        self.reason = reason


@dataclass(frozen=True)
class Answer:
    status: int
    media_type: str
    headers: tuple[tuple[str, str], ...]
    body: bytes

    @property
    def digest(self) -> str:
        """Digest over status, media type, headers and body: what the
        governance trail keeps instead of the content."""
        canon = (
            json.dumps(
                [self.status, self.media_type, list(self.headers)], separators=(",", ":")
            ).encode()
            + b"\n"
            + self.body
        )
        return "sha256:" + hashlib.sha256(canon).hexdigest()


def _status(value: Any) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value not in STATUSES:
        raise AnswerError("status", f"one of {', '.join(map(str, STATUSES))}")
    return value


def _headers(value: Any) -> tuple[tuple[str, str], ...]:
    if value is None:
        return ()
    if not isinstance(value, Mapping):
        raise AnswerError("headers", "a mapping of header names to text")
    out = []
    for name, text in value.items():
        key = str(name).lower()
        if key not in HEADERS:
            raise AnswerError("headers", f"{name} is not one of {', '.join(HEADERS)}")
        if not isinstance(text, str) or len(text) > HEADER_VALUE_MAX or not _VALUE.match(text):
            raise AnswerError("headers", f"{key}: printable text of at most {HEADER_VALUE_MAX}")
        out.append((key, text))
    return tuple(sorted(out))


def _finite(value: Any) -> bool:
    if isinstance(value, float):
        return math.isfinite(value)
    if isinstance(value, Mapping):
        return all(_finite(v) for v in value.values())
    if isinstance(value, list):
        return all(_finite(v) for v in value)
    return True


def _body(media_type: str, status: int, value: Any, present: bool) -> bytes:
    if status == 204:  # noqa: PLR2004 - no content
        if present and value is not None:
            raise AnswerError("body", "status 204 has no body")
        return b""
    if not present or value is None:
        return b""
    if media_type == "text/plain":
        if not isinstance(value, str):
            raise AnswerError("body", "text/plain needs a text")
        raw = value.encode("utf-8")
    else:
        if not _finite(value):
            raise AnswerError("body", "no JSON value")
        try:
            raw = json.dumps(
                value, ensure_ascii=False, separators=(",", ":"), allow_nan=False
            ).encode("utf-8")
        except (TypeError, ValueError) as exc:
            raise AnswerError("body", "no JSON value") from exc
    if len(raw) > BODY_MAX_BYTES:
        raise AnswerError("too_large", f"at most {BODY_MAX_BYTES} bytes")
    return raw


def build(spec: Any) -> Answer:
    """An answer from ``{status?, media_type?, headers?, body?}``; raises
    :class:`AnswerError` for anything outside the bounds."""
    if not isinstance(spec, Mapping):
        raise AnswerError("answer", "a mapping")
    status = _status(spec.get("status", 200))
    media_type = spec.get("media_type", "application/json")
    if media_type not in MEDIA_TYPES:
        raise AnswerError("media_type", f"one of {', '.join(MEDIA_TYPES)}")
    return Answer(
        status=status,
        media_type=str(media_type),
        headers=_headers(spec.get("headers")),
        body=_body(str(media_type), status, spec.get("body"), "body" in spec),
    )


def response_headers(answer: Answer) -> dict[str, str]:
    """The headers sent with ``answer``: a fixed content type and the
    safety headers first, then the allowed ones of the step."""
    out = dict(answer.headers)
    out["content-type"] = f"{answer.media_type}; charset=utf-8"
    out["cache-control"] = "no-store"
    out["x-content-type-options"] = "nosniff"
    return out


def to_wire(answer: Answer) -> dict[str, Any]:
    return {
        "status": answer.status,
        "media_type": answer.media_type,
        "headers": dict(answer.headers),
        "body": base64.b64encode(answer.body).decode("ascii"),
    }


def from_wire(data: Any) -> Answer:
    """An answer as flow-ingress hands it out; checked again, so a receiver
    never sends what the rules do not allow."""
    if not isinstance(data, Mapping):
        raise AnswerError("answer", "a mapping")
    try:
        raw = base64.b64decode(str(data.get("body", "")), validate=True)
    except ValueError as exc:
        raise AnswerError("body", "base64") from exc
    if len(raw) > BODY_MAX_BYTES:
        raise AnswerError("too_large", f"at most {BODY_MAX_BYTES} bytes")
    status = _status(data.get("status"))
    media_type = data.get("media_type")
    if media_type not in MEDIA_TYPES:
        raise AnswerError("media_type", f"one of {', '.join(MEDIA_TYPES)}")
    if status == 204 and raw:  # noqa: PLR2004
        raise AnswerError("body", "status 204 has no body")
    return Answer(status, str(media_type), _headers(data.get("headers")), raw)


@dataclass(frozen=True)
class Policy:
    mode: str
    timeout_s: int
    data_class: str
    fallback: Answer

    def wait_s(self, ceiling_s: float) -> float:
        return float(min(self.timeout_s, ceiling_s))


def policy(config: Any) -> Policy | None:
    """The declaration a subscription carries; None without one."""
    if not isinstance(config, Mapping) or CONFIG_KEY not in config:
        return None
    spec = config[CONFIG_KEY]
    if not isinstance(spec, Mapping):
        raise AnswerError("answer", "a mapping")
    mode = spec.get("mode")
    if mode not in MODES:
        raise AnswerError("mode", "ack or step")
    timeout = spec.get("timeout_s", TIMEOUT_DEFAULT_S)
    if isinstance(timeout, bool) or not isinstance(timeout, int):
        raise AnswerError("timeout_s", "an integer")
    if not 1 <= timeout <= TIMEOUT_MAX_S:
        raise AnswerError("timeout_s", f"1 to {TIMEOUT_MAX_S}")
    data_class = spec.get("data_class", "public")
    if data_class not in CLASSES:
        raise AnswerError("data_class", f"one of {', '.join(CLASSES)}")
    fallback = spec.get("fallback", {})
    if not isinstance(fallback, Mapping):
        raise AnswerError("fallback", "a mapping")
    given = dict(fallback)
    given.setdefault("status", DEFAULT_FALLBACK["status"])
    given.setdefault("media_type", DEFAULT_FALLBACK["media_type"])
    if "body" not in given and given["status"] != 204 and given["media_type"] == "application/json":  # noqa: PLR2004
        given["body"] = DEFAULT_FALLBACK["body"]
    return Policy(str(mode), timeout, str(data_class), build(given))


def ceiling(env: Mapping[str, str]) -> float:
    """Longest wait of the installation: GW-05 unless raised, never above
    :data:`TIMEOUT_MAX_S`, and not raised under kritis."""
    try:
        value = int(env.get(CEILING_ENV, str(TIMEOUT_DEFAULT_CEILING_S)))
    except ValueError:
        value = TIMEOUT_DEFAULT_CEILING_S
    top = TIMEOUT_MAX_S
    if env.get("FLOW_SECURITY_PROFILE", "").strip().lower() == "kritis":
        top = TIMEOUT_DEFAULT_CEILING_S
    return float(max(1, min(top, value)))
