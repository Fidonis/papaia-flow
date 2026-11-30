"""mTLS with the Flow CA: role separation, expiry, revocation (SE-91 (a), B-16, T-64, T-67)."""

from __future__ import annotations

import datetime as dt
import ssl
import stat
from pathlib import Path

import httpx
import pytest
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route
from tls_support import Pki, serve

from papaia_flow_contract import pki as pk
from papaia_flow_contract.tls import Peer, RequirePeer, Revocations, peer_from


def _echo() -> Starlette:
    async def who(request: Request) -> JSONResponse:
        peer: Peer = request.state.peer
        return JSONResponse({"identity": peer.identity})

    return Starlette(routes=[Route("/who", who)])


def _app(kind: str, revocations: Revocations, clock: object = None) -> RequirePeer:
    if clock is None:
        return RequirePeer(_echo(), kind, revocations)
    return RequirePeer(_echo(), kind, revocations, clock=clock)  # type: ignore[arg-type]


def _get(ca: Pki, files: object, url: str) -> httpx.Response:
    with httpx.Client(verify=ca.client_ssl(files)) as c:  # type: ignore[arg-type]
        return c.get(f"{url}/who")


@pytest.fixture
def ca(tmp_path: Path) -> Pki:
    return Pki.create(tmp_path)


def test_provider_listener_accepts_a_provider_and_refuses_a_worker(ca: Pki) -> None:
    server = ca.server()
    with serve(_app("provider", Revocations(None)), server, ca.ca_file("provider")) as url:
        assert _get(ca, ca.provider("files"), url).json() == {"identity": "provider/files"}
        with pytest.raises(httpx.HTTPError):
            _get(ca, ca.worker("default", "w1"), url)


def test_worker_listener_refuses_a_provider_certificate(ca: Pki) -> None:
    server = ca.server()
    with serve(_app("worker", Revocations(None)), server, ca.ca_file("worker")) as url:
        assert _get(ca, ca.worker("fetch", "w1"), url).json() == {"identity": "worker/fetch/w1"}
        with pytest.raises(httpx.HTTPError):
            _get(ca, ca.provider("files"), url)


def test_service_listener_accepts_only_service_clients(ca: Pki) -> None:
    """The command listener of flow-control (ADR 0044): service client
    certificates only; a worker certificate and a server certificate of the
    service CA fail the handshake."""
    server = ca.server()
    api = ca.write("api", ca.service_ca.issue_service_client("api"))
    with serve(_app("service", Revocations(None)), server, ca.ca_file("service")) as url:
        assert _get(ca, api, url).json() == {"identity": "service/api"}
        for refused in (ca.worker("default", "w1"), ca.server("other")):
            with pytest.raises(httpx.HTTPError):
                _get(ca, refused, url)


def test_foreign_ca_and_no_certificate_are_refused(ca: Pki, tmp_path: Path) -> None:
    other = Pki.create(tmp_path / "other")
    server = ca.server()
    with serve(_app("provider", Revocations(None)), server, ca.ca_file("provider")) as url:
        foreign = other.provider("files")
        with httpx.Client(verify=ca.client_ssl(foreign)) as c, pytest.raises(httpx.HTTPError):
            c.get(f"{url}/who")
        anonymous = ssl.create_default_context(cafile=ca.ca_file("service"))
        anonymous.verify_flags |= ssl.VERIFY_X509_PARTIAL_CHAIN  # server is trusted
        with httpx.Client(verify=anonymous) as c, pytest.raises(httpx.HTTPError):
            c.get(f"{url}/who")


def test_name_outside_the_constraint_is_refused(ca: Pki) -> None:
    # The worker intermediate signs a provider name: refused by the name
    # constraint in the handshake or by the identity check.
    rogue = ca.write("rogue", ca.worker_ca.issue_unchecked("files.provider.flow.internal"))
    server = ca.server()
    with (
        serve(_app("worker", Revocations(None)), server, ca.ca_file("worker")) as url,
        httpx.Client(verify=ca.client_ssl(rogue)) as c,
    ):
        try:
            response = c.get(f"{url}/who")
        except httpx.HTTPError:
            return
        assert response.status_code == 403  # noqa: PLR2004


def test_expired_certificate_is_refused(ca: Pki) -> None:
    old = dt.datetime.now(dt.UTC) - dt.timedelta(days=10)
    expired = ca.provider("files", days=1, now=old)
    server = ca.server()
    with (
        serve(_app("provider", Revocations(None)), server, ca.ca_file("provider")) as url,
        httpx.Client(verify=ca.client_ssl(expired)) as c,
        pytest.raises(httpx.HTTPError),
    ):
        c.get(f"{url}/who")


def test_expiry_during_a_connection_is_refused(ca: Pki) -> None:
    now = [0.0]
    app = _app("provider", Revocations(None), clock=lambda: now[0])
    server = ca.server()
    with (
        serve(app, server, ca.ca_file("provider")) as url,
        httpx.Client(verify=ca.client_ssl(ca.provider("files"))) as c,
    ):
        assert c.get(f"{url}/who").status_code == 200  # noqa: PLR2004
        now[0] = 4e9  # past notAfter
        response = c.get(f"{url}/who")
        assert (response.status_code, response.json()["reason"]) == (
            403,
            "certificate_expired",
        )


def test_revocation_acts_on_open_connections(ca: Pki, tmp_path: Path) -> None:
    listing = tmp_path / "revoked.txt"
    pk.write_revocations(listing, set())
    revocations = Revocations(listing, check_s=0)
    files = ca.provider("files")
    serial = pk.Issued(files.cert.read_bytes(), b"").serial
    server = ca.server()
    with (
        serve(_app("provider", revocations), server, ca.ca_file("provider")) as url,
        httpx.Client(verify=ca.client_ssl(files)) as c,
    ):
        assert c.get(f"{url}/who").status_code == 200  # noqa: PLR2004
        pk.write_revocations(listing, {serial})
        response = c.get(f"{url}/who")
        assert response.json() == {"reason": "certificate_revoked"}


def test_revocations_fail_closed_and_keep_the_last_list(tmp_path: Path) -> None:
    listing = tmp_path / "revoked.txt"
    never = Revocations(listing, check_s=0)
    assert never.revoked(1) is True  # never read: fail closed
    pk.write_revocations(listing, {5})
    r = Revocations(listing, check_s=0)
    assert (r.revoked(5), r.revoked(6)) == (True, False)
    listing.unlink()  # flow-control unreachable, file gone: last list holds
    assert (r.revoked(5), r.revoked(6)) == (True, False)
    assert Revocations(None).revoked(5) is False


def test_peer_from_certificates() -> None:
    def cert(name: str) -> dict[str, object]:
        return {
            "subjectAltName": (("DNS", name),),
            "serialNumber": "0A",
            "notAfter": "Jan  1 00:00:00 2030 GMT",
        }

    assert peer_from(cert("files.provider.flow.internal")) == Peer(
        "provider", "files", None, 10, 1893456000.0
    )
    worker = peer_from(cert("w1.fetch.worker.flow.internal"))
    assert worker is not None and worker.identity == "worker/fetch/w1"
    service = peer_from(cert("api.service.flow.internal"))
    assert service is not None and service.identity == "service/api"
    assert peer_from(cert("a.b.service.flow.internal")) is None
    assert peer_from(cert("files.provider.example.org")) is None
    assert peer_from(cert("a.b.provider.flow.internal")) is None
    assert peer_from({"subjectAltName": ()}) is None


def test_names_and_renewal() -> None:
    assert pk.provider_dns("files") == "files.provider.flow.internal"
    assert pk.provider_dns("my_mail") == "my-mail.provider.flow.internal"
    named = peer_from(
        {"subjectAltName": (("DNS", "my-mail.provider.flow.internal"),), "serialNumber": "1"}
    )
    assert named is not None and named.id == "my_mail"
    assert pk.worker_dns("default", "w-1") == "w-1.default.worker.flow.internal"
    assert pk.service_dns("api") == "api.service.flow.internal"
    with pytest.raises(ValueError, match="DNS label"):
        pk.provider_dns("Bad_Id")
    with pytest.raises(ValueError, match="DNS label"):
        pk.service_dns("API")
    root = pk.Authority.create_root()
    leaf = root.intermediate("provider").issue_provider("files")
    now = dt.datetime.now(dt.UTC)
    assert pk.needs_renewal(leaf.cert_pem, now) is False
    assert pk.needs_renewal(leaf.cert_pem, now + dt.timedelta(days=61)) is True
    with pytest.raises(ValueError, match="role"):
        root.intermediate("admin")
    with pytest.raises(ValueError):
        root.intermediate("service").issue_server([])
    copy = pk.Authority.load(root.cert_pem, root.key_pem)
    assert copy.cert == root.cert


def test_keys_are_stored_with_mode_0600(tmp_path: Path) -> None:
    store = pk.DirectoryKeyStore(tmp_path / "keys")
    store.put("worker-ca", b"PEM")
    assert store.get("worker-ca") == b"PEM"
    mode = stat.S_IMODE((tmp_path / "keys" / "worker-ca").stat().st_mode)
    assert mode == 0o600  # noqa: PLR2004


def test_uvicorn_protocol_api_that_mtls_relies_on() -> None:
    # MTLSProtocol subclasses uvicorn's H11Protocol (uvicorn is pinned exactly).
    # It relies on connection_made(transport) and on self.app being the ASGI
    # application each request cycle uses. An update that changes either fails here.
    import inspect  # noqa: PLC0415
    from importlib.metadata import version  # noqa: PLC0415

    from uvicorn.protocols.http.h11_impl import H11Protocol  # noqa: PLC0415

    assert version("uvicorn") == "0.54.0"
    assert list(inspect.signature(H11Protocol.connection_made).parameters) == [
        "self",
        "transport",
    ]
    lines = [line.strip() for line in inspect.getsource(H11Protocol).splitlines()]
    assert "self.app = config.loaded_app" in lines  # set once per connection
    assert "app = self.app" in lines  # read when a request cycle starts
