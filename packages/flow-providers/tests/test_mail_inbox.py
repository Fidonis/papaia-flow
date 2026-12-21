"""Provider ``mail``, IMAP side (AR-51, R1): trigger ``received`` and action
``move``.

Unit tests cover the event built from a message and the connection rules.
The tests against a server need an IMAP test server (GreenMail 2.1.14,
Apache-2.0) and run when ``FLOW_IMAP_TEST`` names it (``host:port``) with
mailbox ``inbox@example.com`` and password ``FLOW_IMAP_TEST_PASSWORD``.
``make test-providers-live`` starts one and sets both (deploy/compose/providers).
"""

from __future__ import annotations

import asyncio
import contextlib
import imaplib
import json
import os
import secrets
import smtplib
import socket
import ssl
import threading
from collections.abc import Iterator
from email.message import EmailMessage
from typing import Any

import httpx
import pytest

from papaia_flow_providers import imap, mail
from papaia_flow_sdk import ActionFailure
from papaia_flow_sdk.conformance import Target, run_suite

RAW = (
    b"From: Erika Muster <erika@example.org>\r\n"
    b"To: sales@example.com, other@example.com\r\n"
    b"Subject: Offer please\r\n"
    b"Message-ID: <m-2@example.org>\r\n"
    b"In-Reply-To: <m-1@example.com>\r\n"
    b"References: <m-0@example.com> <m-1@example.com>\r\n"
    b"Date: Tue, 17 Nov 2026 10:00:00 +0100\r\n"
    b"Content-Type: text/plain; charset=utf-8\r\n\r\n"
    b"Hello, we need 10 pumps.\r\n"
)


def _event(raw: bytes) -> dict[str, Any]:
    return imap.to_event(
        raw, folder="INBOX", validity=7, uid=42, source="urn:t", received="2026-11-17T09:00:00Z"
    )


def test_event_carries_what_r1_uses() -> None:
    event = _event(RAW)
    data = event["data"]
    assert data["from"] == "erika@example.org"
    assert data["from_name"] == "Erika Muster"
    assert data["subject"] == "Offer please"
    assert data["text"] == "Hello, we need 10 pumps.\n"
    assert data["message_id"] == "<m-2@example.org>"
    assert data["thread_id"] == "<m-0@example.com>"
    assert data["in_reply_to"] == "<m-1@example.com>"
    assert data["ref"] == "imap:7:42:INBOX"
    assert data["auto_submitted"] is False
    assert data["to"] == ["sales@example.com", "other@example.com"]
    # AR-64 rank 1: the id comes from the Message-ID, not from the UID.
    assert event["id"] == _event(RAW)["id"]
    other_uid = imap.to_event(
        RAW, folder="INBOX", validity=8, uid=1, source="urn:t", received="2026-11-17T09:00:00Z"
    )
    assert other_uid["id"] == event["id"]


@pytest.mark.parametrize("header", [b"Auto-Submitted: auto-replied\r\n", b"Precedence: bulk\r\n"])
def test_automatic_mail_is_marked(header: bytes) -> None:
    assert _event(header + RAW)["data"]["auto_submitted"] is True


def test_html_only_mail_becomes_text_and_long_text_is_cut() -> None:
    html = (
        b"From: a@example.org\r\nSubject: x\r\nContent-Type: text/html\r\n\r\n"
        b"<p>Hi<script>alert(1)</script></p><p>" + b"y" * 40000 + b"</p>"
    )
    data = _event(html)["data"]
    assert data["text"].startswith("\nHi\n")
    assert "alert" not in data["text"]
    assert data["text_truncated"] is True
    assert len(json.dumps(_event(html))) < 64 * 1024


def test_attachments_are_listed_without_content() -> None:
    msg = EmailMessage()
    msg["From"] = "a@example.org"
    msg["Subject"] = "with file"
    msg.set_content("see file")
    msg.add_attachment(b"%PDF-1.4", maintype="application", subtype="pdf", filename="o.pdf")
    data = _event(msg.as_bytes())["data"]
    assert data["attachments"] == [
        {"index": 0, "name": "o.pdf", "content_type": "application/pdf", "size": 8}
    ]


class _Mailbox:
    """An IMAP client with one folder (UIDVALIDITY 7) and one mail (UID 42)."""

    def __init__(self, raw: bytes) -> None:
        self.raw = raw
        self.commands: list[str] = []

    def select(self, folder: str, readonly: bool = False) -> tuple[str, list[Any]]:
        self.commands.append(f"select {folder} {readonly}")
        return "OK", [b"1"]

    def response(self, name: str) -> tuple[str, list[Any]]:
        return name, [b"7"]

    def uid(self, command: str, *args: str) -> tuple[str, list[Any]]:
        self.commands.append(command + " " + " ".join(args))
        if command == "SEARCH":
            return "OK", [b"42"]
        head = b"1 (UID 42 RFC822.SIZE %d BODY[] {%d}" % (len(self.raw), len(self.raw))
        return "OK", [(head, self.raw), b")"]

    def logout(self) -> tuple[str, list[Any]]:
        return "BYE", []


@pytest.mark.parametrize(
    ("config", "fits"),
    [
        ({}, True),
        ({"from": ["erika@example.org"]}, True),
        ({"from": ["ERIKA@Example.org"]}, True),
        ({"from": ["@example.org"]}, True),
        ({"from": ["@example.com", "anna@example.org"]}, False),
        ({"from": ["@ample.org"]}, False),
        ({"from": ["example.org"]}, False),
        ({"from": ["@sub.example.org"]}, False),
        ({"subject_contains": ["offer"]}, True),
        ({"subject_contains": ["Anfrage", "OFFER"]}, True),
        ({"subject_contains": ["invoice"]}, False),
        ({"with_attachment": True}, False),
        ({"skip_automatic": True}, True),
    ],
)
def test_a_filter_keeps_what_fits(config: dict[str, Any], fits: bool) -> None:
    assert imap.mail_filter(config)(_event(RAW)["data"]) is fits


def test_a_filter_takes_mails_with_an_attachment_and_leaves_automatic_ones() -> None:
    assert imap.mail_filter({"with_attachment": True})(_event(_with_pdf())["data"]) is True
    auto = RAW.replace(b"Subject:", b"Auto-Submitted: auto-replied\r\nSubject:")
    assert imap.mail_filter({"skip_automatic": True})(_event(auto)["data"]) is False


@pytest.mark.parametrize(
    "config",
    [
        {"from": "erika@example.org"},
        {"from": [""]},
        {"subject_contains": ["x"] * 51},
        {"subject_contains": [7]},
        {"with_attachment": "yes"},
    ],
)
def test_a_wrong_filter_is_invalid_input(config: dict[str, Any]) -> None:
    with pytest.raises(ActionFailure) as info:
        imap.mail_filter(config)
    assert info.value.error_class == "invalid_input"


def test_a_mail_that_does_not_fit_becomes_no_event_but_moves_the_marker() -> None:
    # Data minimisation: nothing of a skipped mail reaches Flow, and it is
    # not read again.
    box = _Mailbox(RAW)
    body = {
        "source": "urn:t",
        "position": None,
        "limit": 10,
        "config": {"start": "all", "subject_contains": ["invoice"]},
        "connection": {"config": {"imap_host": "h"}},
    }
    answer = imap.poll_blocking(body, "pw", _opener(box))
    assert answer["events"] == []
    assert json.loads(answer["position"]) == {"f": "INBOX", "v": 7, "u": 42}
    kept = imap.poll_blocking(
        {**body, "config": {"start": "all", "subject_contains": ["offer"]}}, "pw", _opener(box)
    )
    assert [e["data"]["subject"] for e in kept["events"]] == ["Offer please"]


def _with_pdf() -> bytes:
    msg = EmailMessage()
    msg["From"] = "a@example.org"
    msg["Subject"] = "invoice"
    msg.set_content("see file")
    msg.add_attachment(b"hello", maintype="text", subtype="plain", filename="n.txt")
    msg.add_attachment(b"%PDF-1.4 x", maintype="application", subtype="pdf", filename="r.pdf")
    return msg.as_bytes()


def _opener(box: _Mailbox) -> imap.Opener:
    return lambda *_: box  # type: ignore[return-value]


def test_an_attachment_is_read_without_changing_the_mail() -> None:
    # ADR 0096 (A1): only the asked attachment, read only (EXAMINE, PEEK).
    box = _Mailbox(_with_pdf())
    ref = _event(box.raw)["data"]["ref"]
    part = imap.attachment_blocking(
        {"message": ref, "index": 1}, {"imap_host": "h"}, "pw", _opener(box)
    )
    assert (part.data, part.name, part.content_type) == (b"%PDF-1.4 x", "r.pdf", "application/pdf")
    assert box.commands[0].endswith("True")  # read only
    assert all("STORE" not in c and "MOVE" not in c for c in box.commands)
    with pytest.raises(ActionFailure) as info:
        imap.attachment_blocking(
            {"message": ref, "index": 2}, {"imap_host": "h"}, "pw", _opener(box)
        )
    assert info.value.error_class == "not_found"
    renumbered = ref.replace("imap:7:", "imap:8:")
    with pytest.raises(ActionFailure) as info:
        imap.attachment_blocking(
            {"message": renumbered, "index": 0}, {"imap_host": "h"}, "pw", _opener(box)
        )
    assert info.value.error_class == "not_found"
    with pytest.raises(ActionFailure) as info:
        imap.attachment_blocking(
            {"message": ref, "index": 0},
            {"imap_host": "h", "allowed_folders": ["Archive"]},
            "pw",
            _opener(box),
        )
    assert info.value.error_class == "forbidden"


def test_an_attachment_is_uploaded_for_the_execution() -> None:
    # ADR 0096: the action hands the attachment to Flow as an artifact of its
    # own execution; a later step gets it with an input token.
    box = _Mailbox(_with_pdf())
    ref = _event(box.raw)["data"]["ref"]
    uploads: list[tuple[bytes, str, str | None]] = []

    class Flow:
        async def upload_artifact(
            self,
            data: bytes,
            media_type: str,
            *,
            subscription: str | None = None,
            execution: str | None = None,
        ) -> dict[str, Any]:
            uploads.append((data, media_type, execution))
            return {
                "ref": "art_" + "a" * 32,
                "sha256": "sha256:x",
                "size": len(data),
                "media_type": media_type,
                "expires_at": "later",
            }

    async def call(app: Any, execution: str) -> dict[str, Any]:
        body = {
            "idempotency_key": "k-1",
            "execution_id": execution,
            "deadline": "2099-01-01T00:00:00+00:00",
            "input": {"message": ref, "index": 1},
            "connection": {"config": {"imap_host": "h"}, "secrets": {"password": "pw"}},
        }
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://m") as http:
            r = await http.post(
                "/v1/actions/attachment", json=body, headers={"Idempotency-Key": "k-1"}
            )
        answer: dict[str, Any] = r.json()
        return answer

    app = mail.create_app(opener=_opener(box), artifacts=Flow())
    answer = asyncio.run(call(app, "9:fetch:1"))
    assert answer["status"] == "succeeded", answer
    assert answer["output"] == {
        "artifact": {
            "ref": "art_" + "a" * 32,
            "sha256": "sha256:x",
            "size": 10,
            "media_type": "application/pdf",
        },
        "name": "r.pdf",
        "content_type": "application/pdf",
    }
    assert uploads == [(b"%PDF-1.4 x", "application/pdf", "9:fetch:1")]
    none = asyncio.run(call(mail.create_app(opener=_opener(box)), "9:fetch:1"))
    assert none["error"]["class"] == "permanent"


def test_plaintext_imap_needs_the_dev_switch(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("FLOW_MAIL_ALLOW_PLAINTEXT", raising=False)
    with pytest.raises(ActionFailure) as info:
        imap.server({"imap_host": "imap.example.com", "imap_security": "none"})
    assert info.value.error_class == "forbidden"


def test_folders_outside_the_connection_are_forbidden() -> None:
    config = {"imap_host": "imap.example.com", "allowed_folders": ["INBOX", "Junk"]}
    with pytest.raises(ActionFailure) as info:
        imap.move_blocking({"message": "imap:1:2:INBOX", "folder": "Sent"}, config, "pw")
    assert info.value.error_class == "forbidden"


@pytest.mark.parametrize("message", ["2", "imap:1:x:INBOX", 'imap:1:2:IN"BOX'])
def test_move_refuses_a_foreign_reference(message: str) -> None:
    with pytest.raises(ActionFailure) as info:
        imap.move_blocking({"message": message, "folder": "Junk"}, {"imap_host": "h"}, "pw")
    assert info.value.error_class == "invalid_input"


# -- TLS through the forward ------------------------------------------------------------------


@contextlib.contextmanager
def _tls_server(name: str, tmp: Any) -> Iterator[tuple[int, ssl.SSLContext]]:
    """A TLS IMAP greeting server with a certificate for ``name`` only."""
    import datetime as dt  # noqa: PLC0415

    from cryptography import x509  # noqa: PLC0415
    from cryptography.hazmat.primitives import hashes, serialization  # noqa: PLC0415
    from cryptography.hazmat.primitives.asymmetric import ec  # noqa: PLC0415
    from cryptography.x509.oid import NameOID  # noqa: PLC0415

    key = ec.generate_private_key(ec.SECP256R1())
    subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, name)])
    now = dt.datetime.now(dt.UTC)
    cert = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(subject)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - dt.timedelta(minutes=5))
        .not_valid_after(now + dt.timedelta(hours=1))
        .add_extension(x509.SubjectAlternativeName([x509.DNSName(name)]), critical=False)
        .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
        .sign(key, hashes.SHA256())
    )
    pem = cert.public_bytes(serialization.Encoding.PEM)
    (tmp / "c.pem").write_bytes(pem)
    (tmp / "k.pem").write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    server_ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    server_ctx.load_cert_chain(tmp / "c.pem", tmp / "k.pem")
    listener = socket.create_server(("127.0.0.1", 0))
    port = listener.getsockname()[1]

    def serve() -> None:
        while True:
            try:
                raw, _ = listener.accept()
            except OSError:
                return
            try:
                with server_ctx.wrap_socket(raw, server_side=True) as conn:
                    conn.sendall(b"* OK [CAPABILITY IMAP4rev1] ready\r\n")
                    for line in conn.makefile("rb"):
                        tag, _, rest = line.partition(b" ")
                        if rest.upper().startswith(b"CAPABILITY"):
                            conn.sendall(b"* CAPABILITY IMAP4rev1\r\n" + tag + b" OK done\r\n")
                        else:
                            conn.sendall(tag + b" NO [AUTHENTICATIONFAILED] no\r\n")
            except (OSError, ssl.SSLError):
                continue

    threading.Thread(target=serve, daemon=True).start()
    client_ctx = ssl.create_default_context(cadata=pem.decode())
    try:
        yield port, client_ctx
    finally:
        listener.close()


def test_tls_is_verified_against_the_server_name_not_the_forward(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    with _tls_server("imap.example.com", tmp_path) as (port, ctx):
        monkeypatch.setattr(ssl, "create_default_context", lambda: ctx)
        config = {
            "imap_host": "imap.example.com",
            "imap_via": f"127.0.0.1:{port}",
            "username": "u",
        }
        # The name matches: TLS stands, the server refuses the sign-in.
        with pytest.raises(imaplib.IMAP4.error) as refused:
            imap.open_mailbox(config, "pw", 5)
        assert imap.classify(refused.value).error_class == "auth"
        # Another name with the same forward: the certificate does not fit.
        with pytest.raises(ssl.SSLCertVerificationError):
            imap.open_mailbox({**config, "imap_host": "evil.example.com"}, "pw", 5)


# -- against a server --------------------------------------------------------------------------

SERVER = os.environ.get("FLOW_IMAP_TEST", "")
needs_server = pytest.mark.skipif(not SERVER, reason="FLOW_IMAP_TEST not set")
USER, PASSWORD = "inbox@example.com", os.environ.get("FLOW_IMAP_TEST_PASSWORD", "")


@pytest.fixture
def plaintext(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FLOW_MAIL_ALLOW_PLAINTEXT", "1")


def _config() -> dict[str, Any]:
    imap_at = SERVER.split(",")[0]
    return {
        "host": "smtp.example.com",
        "from": USER,
        "imap_host": "imap.example.com",
        "imap_via": imap_at,
        "imap_security": "none",
        "username": USER,
    }


def _folder() -> str:
    """A fresh folder per test keeps tests apart on one server."""
    name = "t" + secrets.token_hex(4)
    imap_at = SERVER.split(",")[0]
    host, port = imap_at.rsplit(":", 1)
    client = imaplib.IMAP4(host, int(port))
    client.login(USER, PASSWORD)
    client.create(name)
    client.create(name + "-junk")
    client.logout()
    return name


def _deliver(folder: str, n: int, tag: str) -> None:
    imap_at = SERVER.split(",")[0]
    host, port = imap_at.rsplit(":", 1)
    client = imaplib.IMAP4(host, int(port))
    client.login(USER, PASSWORD)
    for i in range(n):
        msg = EmailMessage()
        msg["From"] = "Erika <erika@example.org>"
        msg["To"] = USER
        msg["Subject"] = f"{tag} {i}"
        msg["Message-ID"] = f"<{tag}-{i}@example.org>"
        msg.set_content(f"body {i}")
        client.append(folder, None, None, msg.as_bytes())
    client.logout()


def _poll(folder: str, position: Any, limit: int = 100, start: str = "all") -> dict[str, Any]:
    body = {
        "subscription": "s",
        "source": "urn:t",
        "position": position,
        "limit": limit,
        "config": {"folder": folder, "start": start},
        "connection": {"config": _config()},
    }
    return imap.poll_blocking(body, PASSWORD)


@needs_server
def test_poll_pages_and_resumes_from_the_marker(plaintext: None) -> None:
    folder = _folder()
    _deliver(folder, 3, "a")
    first = _poll(folder, None, limit=2)
    assert [e["data"]["subject"] for e in first["events"]] == ["a 0", "a 1"]
    assert first["more"] is True
    rest = _poll(folder, first["position"])
    assert [e["data"]["subject"] for e in rest["events"]] == ["a 2"]
    assert _poll(folder, rest["position"])["events"] == []
    _deliver(folder, 1, "b")
    assert [e["data"]["subject"] for e in _poll(folder, rest["position"])["events"]] == ["b 0"]
    # Polling reads with BODY.PEEK: the messages stay unseen.
    unseen = _poll(folder, None, start="unseen")
    assert len(unseen["events"]) == 4


@needs_server
def test_new_subscription_starts_with_the_next_mail(plaintext: None) -> None:
    folder = _folder()
    _deliver(folder, 2, "old")
    first = _poll(folder, None, start="new")
    assert first["events"] == []
    _deliver(folder, 1, "new")
    assert [e["data"]["subject"] for e in _poll(folder, first["position"])["events"]] == ["new 0"]


@needs_server
def test_move_moves_once_and_then_finds_nothing(plaintext: None) -> None:
    folder = _folder()
    _deliver(folder, 1, "m")
    ref = _poll(folder, None)["events"][0]["data"]["ref"]
    config = _config()
    out = imap.move_blocking({"message": ref, "folder": folder + "-junk"}, config, PASSWORD)
    assert out == {"folder": folder + "-junk", "moved": True}
    assert _poll(folder, None)["events"] == []
    assert len(_poll(folder + "-junk", None)["events"]) == 1
    with pytest.raises(ActionFailure) as info:
        imap.move_blocking({"message": ref, "folder": folder + "-junk"}, config, PASSWORD)
    assert info.value.error_class == "not_found"


@needs_server
def test_wrong_password_is_auth(plaintext: None) -> None:
    with pytest.raises(ActionFailure) as info:
        body = {"config": {"folder": "INBOX"}, "connection": {"config": _config()}}
        try:
            imap.poll_blocking(body, "wrong")
        except Exception as exc:  # noqa: BLE001 - classified like the provider does
            raise imap.classify(exc) from exc
    assert info.value.error_class == "auth"


@needs_server
def test_mail_passes_core_and_pull_for_move_and_received(plaintext: None) -> None:
    folder = _folder()
    _deliver(folder, 30, "c")
    refs = [e["data"]["ref"] for e in _poll(folder, None)["events"]]
    pending = iter(refs)

    async def go() -> Any:
        # The suite sends the password as a connection secret (in production
        # a one-time reference); every valid move takes the next message.
        target = Target(
            action="move",
            input={"message": "{n}", "folder": folder + "-junk"},
            invalid_input={"message": "nothing"},
            trigger="received",
            trigger_config={"folder": folder, "start": "all"},
            connection=_config(),
        )
        app = mail.create_app()
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://provider") as http:
            original = http.post

            async def post(url: str, **kw: Any) -> httpx.Response:
                body = kw.get("json")
                if isinstance(body, dict) and isinstance(body.get("input"), dict):
                    if body["input"].get("message", "").isalnum():
                        body["input"]["message"] = next(pending)
                    body["connection"]["secrets"] = {"password": PASSWORD}
                if isinstance(body, dict) and "config" in body and "connection" in body:
                    body["connection"]["secrets"] = {"password": PASSWORD}
                return await original(url, **kw)

            http.post = post  # type: ignore[method-assign, assignment]
            return await run_suite(http, target, ["core", "pull"])

    report = asyncio.run(go())
    assert report.passed, [r for r in report.results if not r.passed]


def test_smtp_and_imap_settings_live_on_one_connection() -> None:
    props = mail.MANIFEST["spec"]["connection"]["schema"]["properties"]
    assert {"host", "imap_host", "imap_via", "allowed_folders"} <= set(props)
    assert [t["name"] for t in mail.MANIFEST["spec"]["triggers"]] == ["received"]
    assert {a["name"] for a in mail.MANIFEST["spec"]["actions"]} == {"send", "move", "attachment"}
    _ = smtplib  # the send side is covered by test_mail.py
