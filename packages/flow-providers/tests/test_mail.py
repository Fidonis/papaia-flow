"""Shipped provider ``mail`` (AR-51; A2, A6): sender only from the connection,
no header injection, TLS required, error classes incl. ``unknown_outcome``.

``Server`` is a minimal SMTP server on a local socket (no TLS), used with
``security: none`` under ``FLOW_MAIL_ALLOW_PLAINTEXT=1`` as in the dev stack."""

from __future__ import annotations

import asyncio
import base64
import contextlib
import datetime as dt
import email
import socketserver
import threading
from collections.abc import Iterator
from typing import Any

import httpx
import pytest

from papaia_flow_providers import mail
from papaia_flow_sdk import ActionFailure
from papaia_flow_sdk.conformance import Target, run_suite

CONFIG = {"host": "smtp.example.com", "from": "flow@example.com", "from_name": "Flow"}
TEST_SECRET = "pw"  # noqa: S105 - test value
SEND = {"to": ["a@example.org"], "subject": "Hello", "text": "Body"}


class Server(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True

    def __init__(self, behaviour: str = "ok") -> None:
        self.behaviour = behaviour
        self.received: list[dict[str, Any]] = []
        super().__init__(("127.0.0.1", 0), Handler)


class Handler(socketserver.StreamRequestHandler):
    server: Server

    def reply(self, line: str) -> None:
        self.wfile.write(line.encode() + b"\r\n")

    def handle(self) -> None:  # noqa: PLR0912 - one branch per SMTP command
        srv, rcpts, sender = self.server, [], ""
        self.reply("220 test ESMTP")
        while line := self.rfile.readline():
            cmd = line.decode().strip()
            verb = cmd.split(" ", 1)[0].upper()
            if verb == "EHLO":
                ext = ["250-test", "250-AUTH PLAIN", "250 8BITMIME"]
                for x in ext:
                    self.reply(x)
            elif verb == "AUTH":
                self.reply("535 no" if srv.behaviour == "badauth" else "235 ok")
            elif verb == "MAIL":
                sender = cmd
                self.reply("250 ok")
            elif verb == "RCPT":
                if srv.behaviour == "refuse" or "blocked" in cmd:
                    self.reply("550 no such user")
                else:
                    rcpts.append(cmd)
                    self.reply("250 ok")
            elif verb == "DATA":
                self.reply("354 go")
                body = b""
                while (chunk := self.rfile.readline()) != b".\r\n":
                    body += chunk
                if srv.behaviour == "drop":
                    return  # connection lost after the data: outcome unknown
                if srv.behaviour == "busy":
                    self.reply("451 try later")
                    continue
                srv.received.append({"from": sender, "rcpts": rcpts, "data": body})
                self.reply("250 queued")
            elif verb == "QUIT":
                self.reply("221 bye")
                return
            else:
                self.reply("250 ok")


@contextlib.contextmanager
def server(behaviour: str = "ok") -> Iterator[Server]:
    srv = Server(behaviour)
    thread = threading.Thread(target=srv.serve_forever, daemon=True)
    thread.start()
    try:
        yield srv
    finally:
        srv.shutdown()
        srv.server_close()


def _config(srv: Server, **extra: Any) -> dict[str, Any]:
    port = srv.server_address[1]
    return {**CONFIG, "via": f"127.0.0.1:{port}", "security": "none", **extra}


def _call(
    app: Any, data: Any, config: dict[str, Any], password: str = TEST_SECRET
) -> dict[str, Any]:
    async def go() -> dict[str, Any]:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://p") as http:
            key = "k-1"
            r = await http.post(
                "/v1/actions/send",
                json={
                    "execution_id": "e-1",
                    "idempotency_key": key,
                    "deadline": (dt.datetime.now(dt.UTC) + dt.timedelta(seconds=30)).isoformat(),
                    "input": data,
                    "connection": {"config": config, "secrets": {"password": password}},
                },
                headers={"Idempotency-Key": key},
            )
            return dict(r.json())

    return asyncio.run(go())


@pytest.fixture(autouse=True)
def _quick_host_name(monkeypatch: pytest.MonkeyPatch) -> None:
    """The client asks the resolver for its own name before it greets; on a
    machine whose resolver is slow that alone outlasts the deadline."""
    monkeypatch.setattr("socket.getfqdn", lambda *_: "client.test")


@pytest.fixture
def plaintext(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FLOW_MAIL_ALLOW_PLAINTEXT", "1")


# -- message -------------------------------------------------------------------------


def test_sender_comes_from_the_connection_only() -> None:
    msg, rcpts = mail.build(
        {**SEND, "cc": ["c@example.org"], "bcc": ["b@example.org"], "from": "boss@x.com"},
        CONFIG,
        "<1@example.com>",
    )
    assert msg["From"] == "Flow <flow@example.com>"
    assert "Bcc" not in msg
    assert rcpts == ["a@example.org", "c@example.org", "b@example.org"]


@pytest.mark.parametrize(
    ("data", "match"),
    [
        ({**SEND, "subject": "Hi\r\nBcc: x@evil.com"}, "one line"),
        ({**SEND, "to": ["a@example.org\r\nBcc: x@evil.com"]}, "one plain address"),
        ({**SEND, "to": ["a@example.org, x@evil.com"]}, "one plain address"),
        ({**SEND, "to": ["Name <a@example.org>"]}, "one plain address"),
        ({**SEND, "to": []}, "at least one"),
        ({**SEND, "to": [f"u{i}@example.org" for i in range(51)]}, "at most 50"),
        ({"to": ["a@example.org"], "subject": "s"}, "text or html"),
        (
            {**SEND, "attachments": [{"name": "../x", "content": "eA=="}]},
            "plain file name",
        ),
        ({**SEND, "attachments": [{"name": "a", "content": "!!"}]}, "not base64"),
    ],
)
def test_build_refuses(data: dict[str, Any], match: str) -> None:
    with pytest.raises(ActionFailure, match=match) as info:
        mail.build(data, CONFIG, "<1@x>")
    assert info.value.error_class == "invalid_input"


def test_allowed_domains() -> None:
    config = {**CONFIG, "allowed_domains": ["example.org"]}
    mail.build(SEND, config, "<1@x>")
    with pytest.raises(ActionFailure, match="outside the allowed domains") as info:
        mail.build({**SEND, "bcc": ["x@other.net"]}, config, "<1@x>")
    assert info.value.error_class == "forbidden"


def test_html_and_attachment() -> None:
    data = {
        **SEND,
        "html": "<p>Body</p>",
        "attachments": [
            {"name": "r.pdf", "content_type": "application/pdf", "content": "JVBERg=="}
        ],
    }
    msg, _ = mail.build(data, CONFIG, "<1@x>")
    parts = [p.get_content_type() for p in msg.walk()]
    assert "text/html" in parts
    assert "application/pdf" in parts


def test_message_id_is_stable_per_execution() -> None:
    call = {"execution_id": "e", "idempotency_key": "k"}
    assert mail.message_id(call, CONFIG) == mail.message_id(call, CONFIG)
    assert mail.message_id(call, CONFIG).endswith("@example.com>")
    assert mail.message_id({**call, "execution_id": "f"}, CONFIG) != mail.message_id(call, CONFIG)


# -- sending -----------------------------------------------------------------------


def test_send_through_the_forward(plaintext: None) -> None:
    with server() as srv:
        answer = _call(mail.create_app(), {**SEND, "bcc": ["b@example.org"]}, _config(srv))
    assert answer["status"] == "succeeded", answer
    assert answer["output"]["accepted"] == ["a@example.org", "b@example.org"]
    (got,) = srv.received
    assert "flow@example.com" in got["from"]
    parsed = email.message_from_bytes(got["data"])
    assert parsed["Subject"] == "Hello"
    assert parsed["Message-ID"] == answer["output"]["message_id"]
    assert "Bcc" not in parsed
    assert "pw" not in str(answer)


def test_plaintext_is_refused_outside_the_dev_stack(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("FLOW_MAIL_ALLOW_PLAINTEXT", raising=False)
    with server() as srv:
        answer = _call(mail.create_app(), SEND, _config(srv))
    assert answer["error"]["class"] == "forbidden"
    assert srv.received == []


def test_starttls_is_required() -> None:
    with server() as srv:
        answer = _call(mail.create_app(), SEND, _config(srv, security="starttls"))
    assert answer["error"]["class"] == "permanent"
    assert "STARTTLS" in answer["error"]["message"]
    assert srv.received == []


@pytest.mark.parametrize(
    ("behaviour", "error_class"),
    [
        ("badauth", "auth"),
        ("refuse", "invalid_input"),
        ("busy", "retryable"),
        ("drop", "unknown_outcome"),
    ],
)
def test_server_answers_become_error_classes(
    plaintext: None, behaviour: str, error_class: str
) -> None:
    with server(behaviour) as srv:
        answer = _call(mail.create_app(), SEND, _config(srv, username="flow"))
    assert answer["error"]["class"] == error_class, answer


def test_partly_refused_recipients(plaintext: None) -> None:
    with server() as srv:
        data = {**SEND, "to": ["a@example.org", "blocked@example.org"]}
        answer = _call(mail.create_app(), data, _config(srv))
    assert answer["output"]["accepted"] == ["a@example.org"]


def test_unreachable_server_is_retryable(plaintext: None) -> None:
    answer = _call(mail.create_app(), SEND, {**CONFIG, "via": "127.0.0.1:1", "security": "none"})
    assert answer["error"]["class"] == "retryable"


def test_mail_passes_core(plaintext: None) -> None:
    with server() as srv:
        target = Target(
            action="send",
            input={**SEND, "subject": "n={n}"},
            invalid_input={"to": "x"},
            connection=_config(srv),
        )

        async def go() -> Any:
            transport = httpx.ASGITransport(app=mail.create_app())
            async with httpx.AsyncClient(transport=transport, base_url="http://provider") as http:
                return await run_suite(http, target, ["core"])

        report = asyncio.run(go())
    assert report.passed, [r for r in report.results if not r.passed]


def test_attachment_round_trip(plaintext: None) -> None:
    raw = b"%PDF-1.4 test"
    with server() as srv:
        data = {
            **SEND,
            "attachments": [{"name": "a.pdf", "content": base64.b64encode(raw).decode()}],
        }
        _call(mail.create_app(), data, _config(srv))
    parsed = email.message_from_bytes(srv.received[0]["data"])
    payloads = [p.get_payload(decode=True) for p in parsed.walk() if p.get_filename() == "a.pdf"]
    assert payloads == [raw]


def test_reply_threads_with_the_received_mail(plaintext: None) -> None:
    """R1: ``mail/send@1`` with ``in_reply_to`` and ``body``."""
    with server() as srv:
        data = {"to": ["a@example.org"], "subject": "Re: x", "body": "Answer"}
        _call(mail.create_app(), {**data, "in_reply_to": "<m-2@example.org>"}, _config(srv))
    parsed = email.message_from_bytes(srv.received[0]["data"])
    assert parsed["In-Reply-To"] == "<m-2@example.org>"
    assert parsed["References"] == "<m-2@example.org>"
    assert str(parsed.get_payload()).strip() == "Answer"


@pytest.mark.parametrize("parent", ["<a@b>\r\nBcc: x@example.org", "no-brackets@b"])
def test_reply_header_cannot_be_injected(parent: str) -> None:
    with pytest.raises(ActionFailure):
        mail.build({**SEND, "in_reply_to": parent}, CONFIG, "<id@example.com>")
