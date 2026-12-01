"""The delivery of audit rows to papaia-audit with the core's audit certificate
(FLO-52, PLT-19; ADR 0132, amendment core 1.10.0).

The core issues the client certificate of the source papaia-flow from the
ingest CA of papaia-audit and writes it with that CA into
``infra/audit/clients/papaia-flow``; flow-pki-init copies the three files
for flow-control (``FLOW_AUDIT_CLIENT_DIR``). Without them flow-control
starts all the same and the rows wait in the outbox. The handshake tests
run against a local TLS server that stands in for the ingest and keeps its
rule that a row's writer names the source of the client certificate; the
outbox is the kit's statements on a table in memory.
"""

from __future__ import annotations

import asyncio
import http.server
import json
import logging
import ssl
import threading
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager, contextmanager
from pathlib import Path
from typing import Any, cast

import pytest
from papaia_kit.audit.outbox import prepare_row
from papaia_kit.audit.transport import INGEST_URL, IngestError

from papaia_flow_contract_core.pki import Authority, Issued
from papaia_flow_services import platform_audit

KIT_LOG = "papaia_kit.audit.writer"


def _suite(folder: Path, **more: str) -> dict[str, str]:
    return {"PAPAIA_MODE": "suite", "FLOW_AUDIT_CLIENT_DIR": str(folder), **more}


def _row(writer: str = "papaia-flow/control") -> dict[str, Any]:
    return platform_audit.submission(
        "binding.created", object_kind="folder", object_id="sales", actor="P-anna", writer=writer
    )


def _client_folder(folder: Path, ca: Authority, ca_file: Authority | None = None) -> Issued:
    """The three files as the core writes them (the key 0600), put in place as
    a whole the way flow-pki-init does it: a new folder renamed over the old."""
    issued = ca.issue_unchecked(platform_audit.AUDIT_SOURCE)
    staged = folder.with_name(folder.name + ".new")
    staged.mkdir()
    (staged / "ca.crt").write_bytes((ca_file or ca).cert_pem)
    (staged / "client.crt").write_bytes(issued.cert_pem)
    (staged / "client.key").write_bytes(issued.key_pem)
    (staged / "client.key").chmod(0o600)
    if folder.exists():
        for path in folder.iterdir():
            path.unlink()
        folder.rmdir()
    staged.rename(folder)
    return issued


class _Outbox:
    """Flow's outbox in memory behind the kit's statements, with the numbered
    parameters of asyncpg; ``acquire`` stands in for the pool."""

    def __init__(self, *rows: dict[str, Any]) -> None:
        self.bodies: dict[int, str] = {}
        self.add(*rows)

    def add(self, *rows: dict[str, Any]) -> None:
        for row in rows:
            seq = max(self.bodies, default=0) + 1
            self.bodies[seq] = prepare_row(row, seq)[1]

    async def fetch(self, sql: str, *params: Any) -> list[tuple[Any, ...]]:
        if sql.startswith("SELECT source_seq, body FROM audit_outbox"):
            return [(seq, self.bodies[seq]) for seq in sorted(self.bodies)][: int(params[0])]
        if sql.startswith("DELETE FROM audit_outbox"):
            self.bodies.pop(int(params[0]), None)
            return []
        raise AssertionError(sql)

    @asynccontextmanager
    async def acquire(self) -> AsyncIterator[_Outbox]:
        yield self


def _deliver(outbox: _Outbox, transport: platform_audit.AuditClientTransport) -> Any:
    return asyncio.run(platform_audit.delivery(cast(Any, outbox), transport).deliver_once())


class _Ingest:
    """A stand-in for the ingest of papaia-audit on 127.0.0.1: a server
    certificate of the ingest CA, a client certificate of that CA required.
    Like the ingest it stores a row only while the writer names the source of
    the client certificate and acknowledges the stored rows in order."""

    def __init__(self, ca: Authority, folder: Path) -> None:
        issued = ca.issue_server(["127.0.0.1"])
        folder.mkdir()
        (folder / "server.crt").write_bytes(issued.cert_pem)
        (folder / "server.key").write_bytes(issued.key_pem)
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(folder / "server.crt", folder / "server.key")
        context.load_verify_locations(cadata=ca.cert_pem.decode("ascii"))
        context.verify_mode = ssl.CERT_REQUIRED
        self.stored: list[dict[str, Any]] = []
        # (common name, serial number) of the client certificate of each call.
        self.clients: list[tuple[str, int]] = []
        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), self._handler())
        self.server.socket = context.wrap_socket(self.server.socket, server_side=True)
        self.url = f"https://127.0.0.1:{self.server.server_address[1]}/v1/ingest"

    def _handler(self) -> type[http.server.BaseHTTPRequestHandler]:
        ingest = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_POST(self) -> None:  # noqa: N802 - the name http.server calls
                peer: dict[str, Any] = dict(
                    cast(ssl.SSLSocket, self.connection).getpeercert() or {}
                )
                subject = {key: value for part in peer["subject"] for key, value in part}
                source = str(subject["commonName"])
                ingest.clients.append((source, int(peer["serialNumber"], 16)))
                body = self.rfile.read(int(self.headers["Content-Length"]))
                acknowledged = []
                for line in body.splitlines():
                    row = json.loads(line)
                    if str(row["writer"]).split("/", 1)[0] != source:
                        break
                    ingest.stored.append(row)
                    acknowledged.append(
                        {"source_seq": row["source_seq"], "seq": len(ingest.stored)}
                    )
                answer = json.dumps({"acknowledged": acknowledged}).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(answer)))
                self.end_headers()
                self.wfile.write(answer)

            def log_message(self, *_args: Any) -> None:
                return None

        return Handler

    @contextmanager
    def running(self) -> Iterator[_Ingest]:
        thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        thread.start()
        try:
            yield self
        finally:
            self.server.shutdown()
            self.server.server_close()
            thread.join()


# -- what stops the start, and what does not -----------------------------------------------


def test_the_stack_names_the_audit_client_folder() -> None:
    """A delivery without the setting is a mistake of the bundle: refused at
    the start. The suite PKI does not stand in: papaia-audit accepts only
    certificates of its own ingest CA."""
    with pytest.raises(platform_audit.ModeError, match="FLOW_AUDIT_CLIENT_DIR"):
        platform_audit.ingest_transport({"PAPAIA_MODE": "suite"})
    with pytest.raises(platform_audit.ModeError, match="FLOW_AUDIT_CLIENT_DIR"):
        platform_audit.ingest_transport({"PAPAIA_MODE": "suite", "FLOW_SUITE_TLS_DIR": "/pki"})


@pytest.mark.parametrize(
    ("url", "message"),
    [
        ("http://papaia-audit:8443/v1/ingest", "https"),
        ("https://user@papaia-audit:8443/v1/ingest", "user information"),
        ("https:///v1/ingest", "host"),
        ("https://papaia-audit:8443/v1/ingest?x=1", "query"),
    ],
)
def test_the_ingest_address_is_https_only(tmp_path: Path, url: str, message: str) -> None:
    """Checked at the start, while no certificate is there yet."""
    with pytest.raises(ValueError, match=message):
        platform_audit.ingest_transport(_suite(tmp_path, PAPAIA_AUDIT_INGEST_URL=url))
    assert platform_audit.ingest_transport(_suite(tmp_path)).url == INGEST_URL
    assert INGEST_URL == "https://papaia-audit:8443/v1/ingest"


def test_without_the_certificate_flow_control_starts_and_the_rows_wait(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO)
    transport = platform_audit.ingest_transport(_suite(tmp_path / "audit"))
    # The start logs the missing files at once, before a row waits.
    assert transport.check() == platform_audit.CLIENT_MISSING
    assert "client.crt, client.key" in caplog.text
    assert "ca.crt" in caplog.text
    outbox = _Outbox(_row(), _row())
    for _ in range(2):
        result = _deliver(outbox, transport)
        assert (result.error, result.acknowledged) == ("tls", 0)
    assert sorted(outbox.bodies) == [1, 2]
    # The kit's line names the missing certificate at every attempt, Flow's own once.
    kit = [r.getMessage() for r in caplog.records if r.name == KIT_LOG]
    assert kit == ["audit delivery failed: tls (2 rows, kept, audit_client_missing)"] * 2
    assert caplog.text.count("audit client certificate of papaia-flow missing") == 1
    with pytest.raises(IngestError) as failed:
        asyncio.run(transport.send(b"{}\n"))
    assert (failed.value.reason, failed.value.detail) == ("tls", "audit_client_missing")


def test_unusable_files_hold_the_rows_and_never_show_their_content(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO)
    folder = tmp_path / "audit"
    folder.mkdir()
    for name in platform_audit.AUDIT_CLIENT_FILES:
        (folder / name).write_text("not a certificate", encoding="ascii")
    transport = platform_audit.ingest_transport(_suite(folder))
    assert transport.check() == platform_audit.CLIENT_UNUSABLE
    outbox = _Outbox(_row())
    result = _deliver(outbox, transport)
    assert result.error == "tls"
    assert sorted(outbox.bodies) == [1]
    assert "audit_client_unusable" in caplog.text
    assert "not a certificate" not in caplog.text


# -- delivery over mutual TLS with the ingest CA ---------------------------------------------


def test_a_certificate_that_arrives_after_the_start_delivers_the_waiting_rows(
    tmp_path: Path,
) -> None:
    """The core issues the certificate later (``papaia-ctl audit cert``) and
    flow-pki-init copies it at the next start of the add-on, while
    flow-control may keep running: the next attempt reads the files."""
    ca = Authority.create_root("papaia-audit ingest CA")
    ingest = _Ingest(ca, tmp_path / "server")
    folder = tmp_path / "audit"
    transport = platform_audit.ingest_transport(_suite(folder, PAPAIA_AUDIT_INGEST_URL=ingest.url))
    writer = platform_audit.writer_name("flow-control")
    outbox = _Outbox(_row(writer), _row(writer))
    with ingest.running():
        assert _deliver(outbox, transport).error == "tls"
        issued = _client_folder(folder, ca)
        assert transport.check() is None
        result = _deliver(outbox, transport)
    assert (result.error, result.sent, result.acknowledged) == (None, 2, 2)
    assert outbox.bodies == {}
    # The source is the certificate's; every row names it as its writer.
    assert ingest.clients == [("papaia-flow", issued.serial)]
    assert [row["writer"] for row in ingest.stored] == ["papaia-flow/control"] * 2
    assert [row["source_seq"] for row in ingest.stored] == [1, 2]


def test_a_replaced_certificate_is_presented_without_a_restart(tmp_path: Path) -> None:
    """``audit cert`` replaces the certificate; the old one stops working at
    papaia-audit, so the next delivery presents the new files."""
    ca = Authority.create_root("papaia-audit ingest CA")
    ingest = _Ingest(ca, tmp_path / "server")
    folder = tmp_path / "audit"
    first = _client_folder(folder, ca)
    transport = platform_audit.AuditClientTransport(folder, ingest.url)
    outbox = _Outbox(_row())
    with ingest.running():
        assert _deliver(outbox, transport).acknowledged == 1
        second = _client_folder(folder, ca)
        outbox.add(_row())
        assert _deliver(outbox, transport).acknowledged == 1
    assert first.serial != second.serial
    assert ingest.clients == [("papaia-flow", first.serial), ("papaia-flow", second.serial)]


def test_the_server_is_checked_against_the_ingest_ca_of_the_folder(tmp_path: Path) -> None:
    """A server whose certificate does not chain to ``ca.crt`` of the folder
    gets no row; the rows wait."""
    ca = Authority.create_root("papaia-audit ingest CA")
    other = Authority.create_root("another CA")
    ingest = _Ingest(ca, tmp_path / "server")
    folder = tmp_path / "audit"
    _client_folder(folder, ca, ca_file=other)
    transport = platform_audit.AuditClientTransport(folder, ingest.url)
    outbox = _Outbox(_row())
    with ingest.running():
        with pytest.raises(IngestError) as refused:
            transport.send_now(b"{}\n")
        result = _deliver(outbox, transport)
    assert refused.value.reason == "tls"
    assert result.error == "tls"
    assert sorted(outbox.bodies) == [1]
    assert ingest.stored == []
