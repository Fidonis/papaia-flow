"""Shipped provider ``mail``: send mail through an approved connection (AR-51;
A2, A6); receive (trigger ``received``), move (action ``move``) and fetch an
attachment as an artifact (action ``attachment``, ADR 0096) over IMAP, see
:mod:`papaia_flow_providers.imap` (R1, A1).

The connection names the SMTP server, the sender and the way out; the step
names recipients, subject, text and attachments. The step cannot choose the
sender: ``From`` is the ``from`` of the connection, so a workflow cannot send
in somebody else's name. Credentials (``password``) reach the provider per
call (ADR 0053) and are held only for that call.

Connection ``config``:

* ``host``, ``port``: the SMTP server; ``host`` is also the name its TLS
  certificate is verified against;
* ``via``: ``address:port`` of the target-bound forward of flow-egress the
  provider connects to (the provider network has no other way out);
  without ``via`` the provider connects to ``host`` directly;
* ``security``: ``starttls`` (default) or ``tls``; both verify the
  certificate. ``none`` is refused unless the provider host is started with
  ``FLOW_MAIL_ALLOW_PLAINTEXT=1`` (development stack only);
* ``username`` (optional), ``from``, optional ``from_name``;
* ``allowed_domains`` (optional): recipients outside these domains are
  refused before anything is sent.

The message is built with the standard library (``email``, policy SMTP):
header values with line breaks are refused (no header injection). The
``Message-ID`` is derived from the execution, so a receiver can recognise a
duplicate. Errors after the server accepted the data command and before its
answer give ``unknown_outcome``: the mail may have gone out.
"""

from __future__ import annotations

import asyncio
import base64
import binascii
import hashlib
import os
import re
import smtplib
import socket
import ssl
from collections.abc import Awaitable, Callable
from email.headerregistry import Address
from email.message import EmailMessage
from email.policy import SMTP
from email.utils import formatdate
from typing import Any

import httpx
import uvicorn
from starlette.applications import Starlette

from papaia_flow_contract import limits
from papaia_flow_providers import egress_tunnel, imap
from papaia_flow_providers.form_texts import with_texts
from papaia_flow_sdk import ActionFailure, provider_app
from papaia_flow_sdk.artifacts import Uploader
from papaia_flow_sdk.serving import KEEP_ALIVE_SECONDS

RECIPIENTS_MAX = 50
MESSAGE_MAX_BYTES = 10 * 1024 * 1024
SUBJECT_MAX_CHARS = 998
ATTACHMENTS_MAX = 20
SMTP_TIMEOUT_S = 30.0
_MESSAGE_ID = re.compile(r"^<[^<>\s]{1,250}@[^<>\s]{1,250}>$")
_LIST = {"type": "array", "items": {"type": "string"}, "maxItems": RECIPIENTS_MAX}

MANIFEST: dict[str, Any] = {
    "apiVersion": "provider.flow.papaia/v1alpha",
    "kind": "Provider",
    "metadata": {
        "name": "mail",
        "vendor": "fidonis",
        "version": "0.1.0",
        "license": "MIT",
        "contract": "v1alpha",
    },
    "spec": {
        "endpoint": {"base_path": "/v1", "auth": ["mtls"]},
        "connection": {
            "schema": {
                "type": "object",
                "required": ["host", "from"],
                "properties": {
                    "host": {"type": "string"},
                    "port": {"type": "integer"},
                    "via": {"type": "string"},
                    "security": {"enum": ["starttls", "tls", "none"]},
                    "username": {"type": "string"},
                    "from": {"type": "string"},
                    "from_name": {"type": "string"},
                    "allowed_domains": {"type": "array", "items": {"type": "string"}},
                    **imap.CONNECTION_PROPERTIES,
                },
            },
            # The password of ``username`` at the mail server (ADR 0053).
            "secrets": ["password"],
        },
        "triggers": [imap.TRIGGER],
        "actions": [
            {
                "name": "send",
                "version": 1,
                "title": {"en": "Send mail", "de": "Mail senden"},
                "effect": "send",
                "retry": "at_most_once",
                "timeout": "60s",
                "input_schema": {
                    "type": "object",
                    "required": ["to", "subject"],
                    "properties": {
                        "to": _LIST,
                        "cc": _LIST,
                        "bcc": _LIST,
                        "reply_to": {"type": "string"},
                        "in_reply_to": {"type": "string"},
                        "subject": {"type": "string", "maxLength": SUBJECT_MAX_CHARS},
                        "text": {"type": "string"},
                        "body": {"type": "string"},
                        "html": {"type": "string"},
                        "attachments": {
                            "type": "array",
                            "maxItems": ATTACHMENTS_MAX,
                            "items": {
                                "type": "object",
                                "required": ["name", "content"],
                                "properties": {
                                    "name": {"type": "string"},
                                    "content_type": {"type": "string"},
                                    "content": {"type": "string", "contentEncoding": "base64"},
                                },
                            },
                        },
                    },
                },
                "output_schema": {
                    "type": "object",
                    "properties": {
                        "message_id": {"type": "string"},
                        "accepted": {"type": "array"},
                    },
                },
                "errors": [
                    "invalid_input",
                    "auth",
                    "forbidden",
                    "retryable",
                    "permanent",
                    "unknown_outcome",
                ],
            },
            imap.MOVE_ACTION,
            imap.ATTACHMENT_ACTION,
        ],
    },
}
MANIFEST = with_texts(MANIFEST)


# -- message -------------------------------------------------------------------------


def _address(value: Any, field: str) -> Address:
    if not isinstance(value, str) or any(c in value for c in '\r\n<>,;"') or value.count("@") != 1:
        raise ActionFailure("invalid_input", f"{field}: one plain address per entry")
    local, domain = value.strip().rsplit("@", 1)
    if not local or not domain or " " in value.strip() or "." not in domain:
        raise ActionFailure("invalid_input", f"{field}: {value!r} is no address")
    try:
        return Address(username=local, domain=domain.lower())
    except (ValueError, IndexError) as exc:
        raise ActionFailure("invalid_input", f"{field}: {value!r} is no address") from exc


def _list(data: dict[str, Any], field: str) -> list[Address]:
    values = data.get(field, [])
    if not isinstance(values, list):
        raise ActionFailure("invalid_input", f"{field} must be a list")
    return [_address(v, field) for v in values]


def _plain(value: Any, field: str) -> str:
    if not isinstance(value, str) or "\r" in value or "\n" in value:
        raise ActionFailure("invalid_input", f"{field} must be one line of text")
    return value


def build(data: Any, config: dict[str, Any], message_id: str) -> tuple[EmailMessage, list[str]]:
    """The message and its envelope recipients; nothing is sent here."""
    if not isinstance(data, dict):
        raise ActionFailure("invalid_input", "input must be an object")
    to, cc, bcc = _list(data, "to"), _list(data, "cc"), _list(data, "bcc")
    everyone = [*to, *cc, *bcc]
    if not to:
        raise ActionFailure("invalid_input", "at least one recipient in to")
    if len(everyone) > RECIPIENTS_MAX:
        raise ActionFailure("invalid_input", f"at most {RECIPIENTS_MAX} recipients")
    allowed = config.get("allowed_domains")
    if allowed is not None:
        domains = {str(d).lower() for d in allowed}
        outside = sorted({a.domain for a in everyone} - domains)
        if outside:
            raise ActionFailure("forbidden", f"recipients outside the allowed domains: {outside}")
    sender = _address(config.get("from"), "from")
    name = _plain(config.get("from_name", ""), "from_name")
    subject = _plain(data.get("subject"), "subject")
    msg = EmailMessage(policy=SMTP)
    msg["From"] = Address(display_name=name, username=sender.username, domain=sender.domain)
    msg["To"] = to
    if cc:
        msg["Cc"] = cc
    if "reply_to" in data:
        msg["Reply-To"] = _address(data["reply_to"], "reply_to")
    msg["Subject"] = subject
    msg["Date"] = formatdate(localtime=False)
    msg["Message-ID"] = message_id
    _thread(msg, data)
    text, html = data.get("text", data.get("body")), data.get("html")
    if text is None and html is None:
        raise ActionFailure("invalid_input", "text or html is required")
    if text is not None and not isinstance(text, str):
        raise ActionFailure("invalid_input", "text must be text")
    if html is not None and not isinstance(html, str):
        raise ActionFailure("invalid_input", "html must be text")
    msg.set_content(text if text is not None else "")
    if html is not None:
        msg.add_alternative(html, subtype="html")
    _attach(msg, data.get("attachments", []))
    if len(msg.as_bytes()) > MESSAGE_MAX_BYTES:
        raise ActionFailure("invalid_input", f"message larger than {MESSAGE_MAX_BYTES} bytes")
    return msg, [a.addr_spec for a in everyone]


def _thread(msg: EmailMessage, data: dict[str, Any]) -> None:
    """The answer to a received mail (R1): threads at the receiver."""
    if "in_reply_to" not in data:
        return
    parent = _plain(data["in_reply_to"], "in_reply_to").strip()
    if not _MESSAGE_ID.match(parent):
        raise ActionFailure("invalid_input", "in_reply_to is one <message-id>")
    msg["In-Reply-To"] = parent
    msg["References"] = parent


def _attach(msg: EmailMessage, attachments: Any) -> None:
    if not isinstance(attachments, list) or len(attachments) > ATTACHMENTS_MAX:
        raise ActionFailure("invalid_input", f"attachments: a list of at most {ATTACHMENTS_MAX}")
    for item in attachments:
        if not isinstance(item, dict):
            raise ActionFailure("invalid_input", "an attachment is an object")
        name = _plain(item.get("name"), "attachment name")
        if not name or "/" in name or "\\" in name:
            raise ActionFailure("invalid_input", "attachment name is a plain file name")
        kind = _plain(item.get("content_type", "application/octet-stream"), "content_type")
        main, _, sub = kind.partition("/")
        if not main or not sub:
            raise ActionFailure("invalid_input", "content_type is type/subtype")
        try:
            raw = base64.b64decode(str(item.get("content", "")), validate=True)
        except binascii.Error as exc:
            raise ActionFailure("invalid_input", "attachment content is not base64") from exc
        msg.add_attachment(raw, maintype=main, subtype=sub, filename=name)


def message_id(call: dict[str, Any], config: dict[str, Any]) -> str:
    """Stable per execution: a resent call carries the same id."""
    seed = f"{call.get('execution_id', '')}|{call.get('idempotency_key', '')}"
    digest = hashlib.sha256(seed.encode()).hexdigest()[:32]
    domain = str(config.get("from", "x@flow.invalid")).rsplit("@", 1)[-1]
    return f"<{digest}@{domain}>"


# -- sending -----------------------------------------------------------------------


class _Phase:
    sent_data = False


def _target(config: dict[str, Any]) -> tuple[str, int, str, int]:
    host = config.get("host")
    if not isinstance(host, str) or not host:
        raise ActionFailure("invalid_input", "the connection names no host")
    security = config.get("security", "starttls")
    port = int(config.get("port", 465 if security == "tls" else 587))
    via = config.get("via")
    if via is None:
        return host, port, host, port
    address, _, via_port = str(via).rpartition(":")
    if not address or not via_port.isdigit():
        raise ActionFailure("invalid_input", "via is address:port")
    return host, port, address, int(via_port)


def _client(config: dict[str, Any], timeout_s: float) -> smtplib.SMTP:
    host, _port, address, port = _target(config)
    direct = config.get("via") is None
    security = config.get("security", "starttls")
    if security == "none" and os.environ.get("FLOW_MAIL_ALLOW_PLAINTEXT") != "1":
        raise ActionFailure("forbidden", "mail without TLS is not allowed")
    if security not in ("starttls", "tls", "none"):
        raise ActionFailure("invalid_input", "security is starttls or tls")
    context = ssl.create_default_context()

    class Client(smtplib.SMTP_SSL if security == "tls" else smtplib.SMTP):  # type: ignore[misc]
        """Connects to the forward, verifies the certificate against ``host``."""

        def _get_socket(self, _host: str, _port: int, timeout: float) -> socket.socket:
            # Without ``via`` the server is reached through the CONNECT
            # listener of flow-egress (the hosts of the approved connection).
            if direct:
                sock = egress_tunnel.dial(address, port, timeout)
            else:
                sock = socket.create_connection((address, port), timeout)
            if security == "tls":
                return context.wrap_socket(sock, server_hostname=host)
            return sock

    kwargs: dict[str, Any] = {"timeout": timeout_s}
    if security == "tls":
        kwargs["context"] = context
    client = Client(**kwargs)
    # connect() keeps ``host`` as the name STARTTLS verifies; _get_socket
    # above dials the forward.
    client.connect(host, port)
    if security == "starttls":
        client.ehlo()
        if not client.has_extn("starttls"):
            client.close()
            raise ActionFailure("permanent", "the server offers no STARTTLS")
        client.starttls(context=context)
    client.ehlo()
    return client


def send_blocking(  # noqa: PLR0913 - the parts of one delivery
    *,
    config: dict[str, Any],
    password: str | None,
    msg: EmailMessage,
    rcpts: list[str],
    timeout_s: float,
    phase: _Phase,
) -> list[str]:
    client = _client(config, timeout_s)
    try:
        if config.get("username"):
            client.login(str(config["username"]), password or "")
        _mark_data(client, phase)
        refused = client.send_message(msg, to_addrs=rcpts)
        return [r for r in rcpts if r not in refused]
    finally:
        try:
            client.quit()
        except (smtplib.SMTPException, OSError):
            client.close()


def _mark_data(client: smtplib.SMTP, phase: _Phase) -> None:
    """Notes when the message data is handed over (for ``unknown_outcome``)."""
    original = client.data

    def data(msg: Any) -> Any:
        phase.sent_data = True
        return original(msg)

    client.data = data  # type: ignore[method-assign]


def classify(exc: BaseException, phase: _Phase) -> ActionFailure:  # noqa: PLR0911 - one per kind
    if isinstance(exc, ActionFailure):
        return exc
    if isinstance(exc, smtplib.SMTPAuthenticationError):
        return ActionFailure("auth", "the server refused the sign-in")
    if isinstance(exc, smtplib.SMTPRecipientsRefused):
        return ActionFailure("invalid_input", "the server refused every recipient")
    if isinstance(exc, smtplib.SMTPSenderRefused):
        return ActionFailure("forbidden", "the server refused the sender")
    if isinstance(exc, ssl.SSLCertVerificationError):
        return ActionFailure("permanent", "the server certificate is not trusted")
    # A definite answer (also after the data) means: not accepted.
    if isinstance(exc, smtplib.SMTPResponseException):
        code = exc.smtp_code
        error = "retryable" if 400 <= code < 500 else "permanent"  # noqa: PLR2004
        return ActionFailure(error, f"the server answered {code}")
    # SMTPException is an OSError: anything else after the data is a loss.
    if phase.sent_data and isinstance(exc, OSError):
        return ActionFailure("unknown_outcome", "connection lost while the message was handed over")
    if isinstance(exc, (smtplib.SMTPException, OSError)):
        return ActionFailure("retryable", f"server not reachable: {type(exc).__name__}")
    return ActionFailure("permanent", type(exc).__name__)


class MailProvider:
    def __init__(self, send: Any = None) -> None:
        self.send = send or send_blocking

    async def call(self, data: Any, call: dict[str, Any]) -> dict[str, Any]:
        connection = call.get("connection") or {}
        config = connection.get("config") or {}
        mid = message_id(call, config)
        msg, rcpts = build(data, config, mid)
        password = (connection.get("secrets") or {}).get("password")
        phase = _Phase()
        try:
            accepted = await asyncio.to_thread(
                self.send,
                config=config,
                password=password,
                msg=msg,
                rcpts=rcpts,
                timeout_s=SMTP_TIMEOUT_S,
                phase=phase,
            )
        except Exception as exc:  # noqa: BLE001 - every failure gets its class
            raise classify(exc, phase) from exc
        return {"message_id": mid, "accepted": accepted}


# A media type as the attachment declares it; anything else is stored as bytes.
_MEDIA = re.compile(r"^[a-z0-9][a-z0-9!#$&^_.+-]{0,62}/[a-z0-9][a-z0-9!#$&^_.+-]{0,62}$")


def create_app(
    send: Any = None,
    opener: imap.Opener | None = None,
    artifacts: Uploader | None = None,
    redeem: Callable[[str], Awaitable[dict[str, str]]] | None = None,
) -> Starlette:
    """``artifacts``: the Flow client that takes fetched attachments (AR-62);
    ``redeem``: the way to flow-ingress for the secrets of a call (ADR 0053)."""
    provider = MailProvider(send)

    async def send_action(data: Any, info: dict[str, Any]) -> Any:
        return await provider.call(data, info)

    async def move_action(data: Any, info: dict[str, Any]) -> Any:
        connection = info.get("connection") or {}
        password = (connection.get("secrets") or {}).get("password")
        return await asyncio.to_thread(
            imap.move_blocking, data, connection.get("config") or {}, password, opener
        )

    async def attachment_action(data: Any, info: dict[str, Any]) -> Any:
        if artifacts is None:
            raise ActionFailure("permanent", "no artifact channel to Flow is configured")
        execution = str(info.get("execution_id") or "")
        if not execution:
            raise ActionFailure("invalid_input", "an attachment needs the call's execution id")
        connection = info.get("connection") or {}
        password = (connection.get("secrets") or {}).get("password")
        part = await asyncio.to_thread(
            imap.attachment_blocking, data, connection.get("config") or {}, password, opener
        )
        if len(part.data) > limits.ARTIFACT_MAX_BYTES:
            raise ActionFailure("permanent", "the attachment is larger than an artifact (GW-04)")
        media = part.content_type if _MEDIA.match(part.content_type) else "application/octet-stream"
        try:
            ref = await artifacts.upload_artifact(part.data, media, execution=execution)
        except httpx.HTTPError as exc:
            raise ActionFailure(
                "retryable", f"artifact upload failed: {type(exc).__name__}"
            ) from exc
        art = {k: ref[k] for k in ("ref", "sha256", "size", "media_type")}
        return {"artifact": art, "name": part.name, "content_type": part.content_type}

    async def received(body: dict[str, Any]) -> dict[str, Any]:
        password = ((body.get("connection") or {}).get("secrets") or {}).get("password")
        try:
            return await asyncio.to_thread(imap.poll_blocking, body, password, opener)
        except Exception as exc:  # noqa: BLE001 - every failure gets its class
            raise imap.classify(exc) from exc

    async def check(connection: dict[str, Any]) -> None:
        config = connection.get("config") or {}
        _target(config)
        _address(config.get("from"), "from")
        imap.check_connection(config)

    return provider_app(
        MANIFEST,
        actions={"send": send_action, "move": move_action, "attachment": attachment_action},
        polls={"received": received},
        check=check,
        redeem=redeem,
    )


def main() -> None:  # pragma: no cover - process entry point
    port = int(os.environ.get("FLOW_MAIL_PORT", "8080"))
    uvicorn.run(
        create_app(),
        host="127.0.0.1",
        port=port,
        log_level="warning",
        timeout_keep_alive=KEEP_ALIVE_SECONDS,
    )


if __name__ == "__main__":  # pragma: no cover
    main()
