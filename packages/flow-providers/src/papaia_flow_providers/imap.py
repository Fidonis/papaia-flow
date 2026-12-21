"""IMAP side of the shipped provider ``mail``: the inbox trigger ``received``
and the actions ``move`` and ``attachment`` (AR-51: "IMAP-Eingang, Versand,
Verschieben"; R1, A1).

Standard library only (``imaplib``, ``email``). The connection names the
IMAP server in ``imap_host``/``imap_port`` and the way out in ``imap_via``
(the target-bound forward of flow-egress); the certificate is verified
against ``imap_host`` whatever address the forward has. ``imap_security`` is
``tls`` (default) or ``starttls``; ``none`` only with
``FLOW_MAIL_ALLOW_PLAINTEXT=1`` (development stack). The password comes per
call or poll as a one-time secret reference (ADR 0053, ADR 0089).

The trigger is polled by Flow (delivery mode ``pull``). The marker carries
folder, ``UIDVALIDITY`` and the last delivered UID; the provider keeps no
state and never changes a message while reading (``BODY.PEEK``). A message
becomes one event; its ``id`` is derived from the ``Message-ID`` (AR-64 rank
1), else from ``UIDVALIDITY`` and UID (rank 2). The event carries the plain
text (bounded so the envelope stays inside GW-51), the addresses, the thread
and ``auto_submitted`` (RFC 3834 and ``Precedence``) and a reference
``ref`` for ``move``. Attachments are listed by ``index``, name, type and
size; their content is not delivered with the event (GW-51). The action
``attachment`` fetches one of them on demand and hands it to Flow as an
artifact of its execution (ADR 0096), so only what a workflow reads leaves
the mailbox.

Where a new subscription starts is set by ``start``: ``new`` (default:
messages that arrive from now on), ``unseen`` or ``all``. A changed
``UIDVALIDITY`` (the server renumbered the folder) continues with messages
that arrive from then on; repeats are removed by Flow's duplicate window.

Filters of the trigger keep a mail that does not fit inside the provider:
it becomes no event and no run, and nothing of it reaches Flow (data
minimisation). ``from`` lists senders, an address or ``@domain``;
``subject_contains`` lists texts of which the subject holds one (case is
ignored); ``with_attachment`` takes only mails with an attachment;
``skip_automatic`` leaves out automatic mails (out of office, delivery
reports). A skipped mail moves the marker on like a delivered one.

``from`` compares the From header, which the sender writes: it sorts, it
does not prove who sent the mail. ``@domain`` matches that exact domain
only, not a subdomain; an entry without ``@`` is a whole address.
"""

from __future__ import annotations

import contextlib
import email
import email.policy
import hashlib
import html.parser
import imaplib
import json
import os
import re
import socket
import ssl
import time
from collections.abc import Callable
from dataclasses import dataclass
from email.message import EmailMessage
from email.utils import getaddresses, parsedate_to_datetime
from typing import Any

from papaia_flow_providers import egress_tunnel
from papaia_flow_sdk import ActionFailure

EVENT_TYPE = "papaia.flow.mail.received.v1"
TIMEOUT_S = 30.0
TEXT_MAX_CHARS = 32 * 1024  # with headers the envelope stays inside GW-51
SUBJECT_MAX_CHARS = 998
ADDRESSES_MAX = 50
ATTACHMENTS_MAX = 50
FILTER_MAX = 50
FETCH_MAX_BYTES = 25 * 1024 * 1024
_FOLDER = re.compile(r"^[^\x00-\x1f\"\\]{1,200}$")
_REF = re.compile(r"^imap:(\d{1,10}):(\d{1,10}):(.{1,200})$")
_UID_LINE = re.compile(rb"UID (\d+)")

TRIGGER: dict[str, Any] = {
    "name": "received",
    "version": 1,
    "title": {"en": "Mail received", "de": "Mail eingegangen"},
    "delivery": "pull",
    "guarantee": "at_least_once",
    "replay": "source",
    "ordering": "none",
    "instances": "single",
    "config_schema": {
        "type": "object",
        "properties": {
            "folder": {"type": "string"},
            "start": {"enum": ["new", "unseen", "all"]},
            "from": {
                "type": "array",
                "maxItems": FILTER_MAX,
                "items": {"type": "string", "minLength": 1, "maxLength": 200},
            },
            "subject_contains": {
                "type": "array",
                "maxItems": FILTER_MAX,
                "items": {"type": "string", "minLength": 1, "maxLength": 200},
            },
            "with_attachment": {"type": "boolean"},
            "skip_automatic": {"type": "boolean"},
        },
    },
    "events": [
        {
            "type": EVENT_TYPE,
            "envelope": ["time", "datacontenttype", "subject"],
            "data_schema": {
                "type": "object",
                "required": ["ref", "message_id", "from", "subject"],
                "properties": {
                    "ref": {"type": "string"},
                    "message_id": {"type": "string"},
                    "thread_id": {"type": "string"},
                    "in_reply_to": {"type": "string"},
                    "from": {"type": "string"},
                    "from_name": {"type": "string"},
                    "to": {"type": "array"},
                    "cc": {"type": "array"},
                    "subject": {"type": "string"},
                    "date": {"type": "string"},
                    "text": {"type": "string"},
                    "text_truncated": {"type": "boolean"},
                    "auto_submitted": {"type": "boolean"},
                    "attachments": {"type": "array"},
                },
            },
        }
    ],
    "trust": "untrusted",
    "data_class_hint": "personal",
}

MOVE_ACTION: dict[str, Any] = {
    "name": "move",
    "version": 1,
    "title": {"en": "Move mail", "de": "Mail verschieben"},
    "effect": "write",
    # A second move of the same message finds it gone: not repeatable blindly.
    "retry": "at_most_once",
    "timeout": "60s",
    "input_schema": {
        "type": "object",
        "required": ["message", "folder"],
        "properties": {
            "message": {"type": "string"},
            "folder": {"type": "string"},
        },
    },
    "output_schema": {
        "type": "object",
        "properties": {"folder": {"type": "string"}, "moved": {"type": "boolean"}},
    },
    "errors": ["invalid_input", "auth", "forbidden", "not_found", "retryable", "unknown_outcome"],
}

ATTACHMENT_ACTION: dict[str, Any] = {
    "name": "attachment",
    "version": 1,
    "title": {"en": "Fetch mail attachment", "de": "Mail-Anhang abrufen"},
    "effect": "read",
    "retry": "safe",
    "timeout": "120s",
    "input_schema": {
        "type": "object",
        "required": ["message", "index"],
        "properties": {
            "message": {"type": "string"},
            "index": {"type": "integer", "minimum": 0, "maximum": ATTACHMENTS_MAX - 1},
        },
    },
    "output_schema": {
        "type": "object",
        "properties": {
            "artifact": {
                "type": "object",
                "required": ["ref", "sha256", "size", "media_type"],
                "properties": {
                    "ref": {"type": "string"},
                    "sha256": {"type": "string"},
                    "size": {"type": "integer"},
                    "media_type": {"type": "string"},
                },
            },
            "name": {"type": "string"},
            "content_type": {"type": "string"},
        },
    },
    "errors": ["invalid_input", "auth", "forbidden", "not_found", "permanent", "retryable"],
}

CONNECTION_PROPERTIES: dict[str, Any] = {
    "imap_host": {"type": "string"},
    "imap_port": {"type": "integer"},
    "imap_via": {"type": "string"},
    "imap_security": {"enum": ["tls", "starttls", "none"]},
    "allowed_folders": {"type": "array", "items": {"type": "string"}},
}


# -- connection ------------------------------------------------------------------------------


@dataclass(frozen=True)
class Server:
    host: str
    port: int
    address: str
    address_port: int
    security: str
    # No ``imap_via``: the server is reached through the CONNECT listener
    # of flow-egress (the hosts of the approved connection).
    tunnel: bool = False


def server(config: dict[str, Any]) -> Server:
    host = config.get("imap_host")
    if not isinstance(host, str) or not host:
        raise ActionFailure("invalid_input", "the connection names no imap_host")
    security = config.get("imap_security", "tls")
    if security not in ("tls", "starttls", "none"):
        raise ActionFailure("invalid_input", "imap_security is tls or starttls")
    if security == "none" and os.environ.get("FLOW_MAIL_ALLOW_PLAINTEXT") != "1":
        raise ActionFailure("forbidden", "mail without TLS is not allowed")
    port = int(config.get("imap_port", 993 if security == "tls" else 143))
    via = config.get("imap_via")
    if via is None:
        return Server(host, port, host, port, security, tunnel=True)
    address, _, via_port = str(via).rpartition(":")
    if not address or not via_port.isdigit():
        raise ActionFailure("invalid_input", "imap_via is address:port")
    return Server(host, port, address, int(via_port), security)


def _client_class(where: Server, context: ssl.SSLContext) -> type[imaplib.IMAP4]:
    """An IMAP client that dials the forward and verifies ``host``."""
    base: type[imaplib.IMAP4] = imaplib.IMAP4_SSL if where.security == "tls" else imaplib.IMAP4

    class Client(base):  # type: ignore[valid-type, misc]
        def _create_socket(self, timeout: float | None) -> socket.socket:
            if where.tunnel:
                sock = egress_tunnel.dial(where.host, where.port, timeout)
            else:
                sock = socket.create_connection((where.address, where.address_port), timeout)
            if where.security == "tls":
                return context.wrap_socket(sock, server_hostname=where.host)
            return sock

    return Client


def open_mailbox(config: dict[str, Any], password: str | None, timeout_s: float) -> imaplib.IMAP4:
    """Signed-in client; the caller logs out."""
    where = server(config)
    context = ssl.create_default_context()
    cls = _client_class(where, context)
    kwargs: dict[str, Any] = {"timeout": timeout_s}
    if where.security == "tls":
        kwargs["ssl_context"] = context
    client = cls(where.host, where.port, **kwargs)
    try:
        if where.security == "starttls":
            client.starttls(ssl_context=context)
        username = config.get("username")
        if not username:
            raise ActionFailure("invalid_input", "the connection names no username")
        client.login(str(username), password or "")
    except BaseException:
        _logout(client)
        raise
    return client


def _logout(client: imaplib.IMAP4) -> None:
    try:
        client.logout()
    except (imaplib.IMAP4.error, OSError):
        client.shutdown()


def classify(exc: BaseException, sent: bool = False) -> ActionFailure:  # noqa: PLR0911 - one per kind
    if isinstance(exc, ActionFailure):
        return exc
    if isinstance(exc, ssl.SSLCertVerificationError):
        return ActionFailure("permanent", "the server certificate is not trusted")
    if isinstance(exc, imaplib.IMAP4.error):
        text = str(exc).lower()
        if "authenticat" in text or "login" in text or "credentials" in text:
            return ActionFailure("auth", "the server refused the sign-in")
        return ActionFailure("permanent", "the server refused the command")
    if isinstance(exc, (OSError, EOFError)):
        if sent:
            return ActionFailure("unknown_outcome", "connection lost during the change")
        return ActionFailure("retryable", f"server not reachable: {type(exc).__name__}")
    return ActionFailure("permanent", type(exc).__name__)


def _quote(folder: str) -> str:
    if not _FOLDER.match(folder):
        raise ActionFailure("invalid_input", "folder: up to 200 characters, no quotes")
    return '"' + folder + '"'


def _ok(answer: tuple[str, list[Any]], what: str) -> list[Any]:
    status, data = answer
    if status != "OK":
        raise ActionFailure("permanent", f"{what} refused by the server")
    return data


def _uidvalidity(client: imaplib.IMAP4) -> int:
    _, data = client.response("UIDVALIDITY")
    try:
        return int(data[0])
    except (TypeError, ValueError, IndexError) as exc:
        raise ActionFailure("permanent", "the server sent no UIDVALIDITY") from exc


def _search(client: imaplib.IMAP4, criteria: str) -> list[int]:
    data = _ok(client.uid("SEARCH", criteria), "SEARCH")
    raw = b" ".join(d for d in data if isinstance(d, bytes))
    return sorted(int(x) for x in raw.split() if x.isdigit())


# -- messages ----------------------------------------------------------------------------------


class _Text(html.parser.HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.parts: list[str] = []
        self.skip = 0

    def handle_starttag(self, tag: str, attrs: Any) -> None:
        if tag in ("script", "style"):
            self.skip += 1
        if tag in ("br", "p", "div", "li", "tr"):
            self.parts.append("\n")

    def handle_endtag(self, tag: str) -> None:
        if tag in ("script", "style") and self.skip:
            self.skip -= 1

    def handle_data(self, data: str) -> None:
        if not self.skip:
            self.parts.append(data)


def _plain(msg: EmailMessage) -> str:
    part = msg.get_body(preferencelist=("plain", "html"))
    if part is None:
        return ""
    try:
        content = part.get_content()
    except (LookupError, ValueError):
        payload = part.get_payload(decode=True)
        content = payload.decode("utf-8", "replace") if isinstance(payload, bytes) else ""
    if not isinstance(content, str):
        return ""
    if part.get_content_subtype() == "html":
        parser = _Text()
        parser.feed(content)
        content = "".join(parser.parts)
    return content.replace("\r\n", "\n")


def _addresses(msg: EmailMessage, header: str) -> list[str]:
    values = [str(v) for v in msg.get_all(header, [])]
    return [addr for _, addr in getaddresses(values) if addr][:ADDRESSES_MAX]


def _thread(msg: EmailMessage, message_id: str) -> str:
    refs = str(msg.get("References", "")).split()
    if refs:
        return refs[0]
    reply = str(msg.get("In-Reply-To", "")).strip()
    return reply or message_id


def _automatic(msg: EmailMessage) -> bool:
    auto = str(msg.get("Auto-Submitted", "no")).strip().lower()
    precedence = str(msg.get("Precedence", "")).strip().lower()
    return auto not in ("", "no") or precedence in ("bulk", "junk", "list")


def to_event(
    raw: bytes, *, folder: str, validity: int, uid: int, source: str, received: str
) -> dict[str, Any]:
    msg = email.message_from_bytes(raw, policy=email.policy.default)
    assert isinstance(msg, EmailMessage)  # noqa: S101 - policy.default builds EmailMessage
    message_id = str(msg.get("Message-ID", "")).strip()
    sender = getaddresses([str(msg.get("From", ""))])
    name, addr = sender[0] if sender else ("", "")
    text = _plain(msg)
    subject = str(msg.get("Subject", ""))[:SUBJECT_MAX_CHARS]
    attachments = [
        {
            "index": index,
            "name": str(part.get_filename() or ""),
            "content_type": part.get_content_type(),
            "size": len(part.get_payload(decode=True) or b""),
        }
        for index, part in enumerate(msg.iter_attachments())
    ][:ATTACHMENTS_MAX]
    data: dict[str, Any] = {
        "ref": f"imap:{validity}:{uid}:{folder}",
        "message_id": message_id,
        "thread_id": _thread(msg, message_id),
        "from": addr,
        "from_name": name,
        "to": _addresses(msg, "To"),
        "cc": _addresses(msg, "Cc"),
        "subject": subject,
        "text": text[:TEXT_MAX_CHARS],
        "text_truncated": len(text) > TEXT_MAX_CHARS,
        "auto_submitted": _automatic(msg),
        "attachments": attachments,
    }
    reply = str(msg.get("In-Reply-To", "")).strip()
    if reply:
        data["in_reply_to"] = reply
    with contextlib.suppress(TypeError, ValueError, IndexError):
        data["date"] = parsedate_to_datetime(str(msg["Date"])).isoformat()
    key = message_id or f"{validity}/{uid}"
    return {
        "specversion": "1.0",
        "id": "mail/" + hashlib.sha256(key.encode()).hexdigest()[:40],
        "source": source,
        "type": EVENT_TYPE,
        "subject": subject[:200] if subject else None,
        "time": received,
        "datacontenttype": "application/json",
        "data": data,
    }


# -- trigger ------------------------------------------------------------------------------------

Opener = Callable[[dict[str, Any], str | None, float], imaplib.IMAP4]


def _marker(text: Any, folder: str) -> tuple[int, int] | None:
    if text is None:
        return None
    try:
        marker = json.loads(str(text))
        if marker.get("f") != folder:
            return None
        return int(marker["v"]), int(marker["u"])
    except (ValueError, TypeError, KeyError, AttributeError):
        return None


def _received(client: imaplib.IMAP4, uid: int) -> str:
    data = _ok(client.uid("FETCH", str(uid), "(INTERNALDATE)"), "FETCH")
    for item in data:
        line = item if isinstance(item, bytes) else b""
        date = imaplib.Internaldate2tuple(line)
        if date is not None:
            return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.mktime(date)))
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def _fetch(client: imaplib.IMAP4, uid: int) -> bytes | None:
    data = _ok(client.uid("FETCH", str(uid), "(RFC822.SIZE BODY.PEEK[])"), "FETCH")
    for item in data:
        if isinstance(item, tuple) and len(item) == 2 and isinstance(item[1], bytes):  # noqa: PLR2004
            head, body = item
            size = re.search(rb"RFC822\.SIZE (\d+)", head)
            if size and int(size.group(1)) > FETCH_MAX_BYTES:
                return None
            return bytes(body)
    return None


def poll_blocking(
    body: dict[str, Any], password: str | None, opener: Opener | None = None
) -> dict[str, Any]:
    config = body.get("config") or {}
    folder = str(config.get("folder", "INBOX"))
    start = str(config.get("start", "new"))
    if start not in ("new", "unseen", "all"):
        raise ActionFailure("invalid_input", "start is new, unseen or all")
    fits = mail_filter(config)
    connection = (body.get("connection") or {}).get("config") or {}
    _allowed_folder(connection, folder)
    limit = int(body.get("limit", 100))
    client = (opener or open_mailbox)(connection, password, TIMEOUT_S)
    try:
        _ok(client.select(_quote(folder), readonly=True), "EXAMINE")
        validity = _uidvalidity(client)
        before = _marker(body.get("position"), folder)
        if before is not None and before[0] == validity:
            last = before[1]
            uids = [u for u in _search(client, f"UID {last + 1}:*") if u > last]
        elif start == "new" or before is not None:
            # New subscription or renumbered folder: from now on.
            everything = _search(client, "ALL")
            last = everything[-1] if everything else 0
            uids = []
        else:
            last = 0
            uids = _search(client, "UNSEEN" if start == "unseen" else "ALL")
        page, more = uids[:limit], len(uids) > limit
        events = []
        for uid in page:
            raw = _fetch(client, uid)
            if raw is None:
                raw = b"Subject: (message too large)\r\n\r\n"
            event = to_event(
                raw,
                folder=folder,
                validity=validity,
                uid=uid,
                source=str(body.get("source", "")),
                received=_received(client, uid),
            )
            if fits(event["data"]):
                events.append(event)
            last = uid
        marker = json.dumps({"f": folder, "v": validity, "u": last}, separators=(",", ":"))
        return {"events": events, "position": marker, "more": more}
    finally:
        _logout(client)


def _texts(config: dict[str, Any], name: str) -> list[str]:
    value = config.get(name, [])
    if (
        not isinstance(value, list)
        or len(value) > FILTER_MAX
        or not all(isinstance(v, str) and 0 < len(v.strip()) <= 200 for v in value)  # noqa: PLR2004
    ):
        raise ActionFailure("invalid_input", f"{name} is a list of at most {FILTER_MAX} texts")
    return [v.strip().casefold() for v in value]


def mail_filter(config: dict[str, Any]) -> Callable[[dict[str, Any]], bool]:
    """Whether the data of an event fits the filters of the trigger."""
    senders = _texts(config, "from")
    subjects = _texts(config, "subject_contains")
    flags = {}
    for name in ("with_attachment", "skip_automatic"):
        flags[name] = config.get(name, False)
        if not isinstance(flags[name], bool):
            raise ActionFailure("invalid_input", f"{name} is true or false")

    def fits(data: dict[str, Any]) -> bool:
        sender = str(data.get("from", "")).casefold()
        if senders and not any(
            sender.endswith(s) if s.startswith("@") else sender == s for s in senders
        ):
            return False
        subject = str(data.get("subject", "")).casefold()
        if subjects and not any(s in subject for s in subjects):
            return False
        if flags["with_attachment"] and not data.get("attachments"):
            return False
        return not (flags["skip_automatic"] and data.get("auto_submitted"))

    return fits


def _allowed_folder(connection: dict[str, Any], folder: str) -> None:
    _quote(folder)
    allowed = connection.get("allowed_folders")
    if allowed is not None and folder not in [str(f) for f in allowed]:
        raise ActionFailure("forbidden", f"folder {folder!r} is not allowed by the connection")


# -- move ------------------------------------------------------------------------------------------


def move_blocking(
    data: Any, config: dict[str, Any], password: str | None, opener: Opener | None = None
) -> dict[str, Any]:
    if not isinstance(data, dict):
        raise ActionFailure("invalid_input", "input must be an object")
    match = _REF.match(str(data.get("message", "")))
    if match is None:
        raise ActionFailure("invalid_input", "message is the ref of a received mail")
    validity, uid, source = int(match.group(1)), int(match.group(2)), match.group(3)
    target = str(data.get("folder", ""))
    _allowed_folder(config, source)
    _allowed_folder(config, target)
    if target == source:
        raise ActionFailure("invalid_input", "the mail is already in that folder")
    client = (opener or open_mailbox)(config, password, TIMEOUT_S)
    sent = False
    try:
        _ok(client.select(_quote(source)), "SELECT")
        if _uidvalidity(client) != validity:
            raise ActionFailure("not_found", "the folder was renumbered; the mail is unknown")
        if uid not in _search(client, f"UID {uid}"):
            raise ActionFailure("not_found", "the mail is no longer in the folder")
        capabilities = {c.upper() for c in getattr(client, "capabilities", ())}
        sent = True
        if "MOVE" in capabilities:
            _ok(client.uid("MOVE", str(uid), _quote(target)), "MOVE")
        else:
            _ok(client.uid("COPY", str(uid), _quote(target)), "COPY")
            _ok(client.uid("STORE", str(uid), "+FLAGS.SILENT", r"(\Deleted)"), "STORE")
            if "UIDPLUS" in capabilities:
                _ok(client.uid("EXPUNGE", str(uid)), "EXPUNGE")
        return {"folder": target, "moved": True}
    except Exception as exc:  # noqa: BLE001 - every failure gets its class
        raise classify(exc, sent) from exc
    finally:
        _logout(client)


# -- attachment --------------------------------------------------------------------------------


@dataclass(frozen=True)
class Attachment:
    data: bytes
    name: str
    content_type: str


def attachment_blocking(
    data: Any, config: dict[str, Any], password: str | None, opener: Opener | None = None
) -> Attachment:
    """One attachment of a received mail, read without changing the mail
    (``BODY.PEEK``); at most :data:`FETCH_MAX_BYTES` (ADR 0096)."""
    if not isinstance(data, dict):
        raise ActionFailure("invalid_input", "input must be an object")
    match = _REF.match(str(data.get("message", "")))
    if match is None:
        raise ActionFailure("invalid_input", "message is the ref of a received mail")
    index = data.get("index")
    if not isinstance(index, int) or isinstance(index, bool) or not 0 <= index < ATTACHMENTS_MAX:
        raise ActionFailure("invalid_input", f"index is 0 to {ATTACHMENTS_MAX - 1}")
    validity, uid, folder = int(match.group(1)), int(match.group(2)), match.group(3)
    _allowed_folder(config, folder)
    client = (opener or open_mailbox)(config, password, TIMEOUT_S)
    try:
        _ok(client.select(_quote(folder), readonly=True), "EXAMINE")
        if _uidvalidity(client) != validity:
            raise ActionFailure("not_found", "the folder was renumbered; the mail is unknown")
        if uid not in _search(client, f"UID {uid}"):
            raise ActionFailure("not_found", "the mail is no longer in the folder")
        raw = _fetch(client, uid)
    except Exception as exc:  # noqa: BLE001 - every failure gets its class
        raise classify(exc) from exc
    finally:
        _logout(client)
    if raw is None:
        raise ActionFailure("permanent", f"the mail is larger than {FETCH_MAX_BYTES} bytes")
    msg = email.message_from_bytes(raw, policy=email.policy.default)
    assert isinstance(msg, EmailMessage)  # noqa: S101 - policy.default builds EmailMessage
    parts = list(msg.iter_attachments())
    if index >= len(parts):
        raise ActionFailure("not_found", f"the mail has {len(parts)} attachments")
    part = parts[index]
    payload = part.get_payload(decode=True)
    return Attachment(
        payload if isinstance(payload, bytes) else b"",
        str(part.get_filename() or ""),
        part.get_content_type(),
    )


def check_connection(config: dict[str, Any]) -> None:
    if config.get("imap_host") is not None:
        server(config)
