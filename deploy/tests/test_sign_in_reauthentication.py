"""The re-authentication of the delegation: the password-only form (FLO-20-A1, FLO-09-A3).

The delegation ``flow.run`` asks the person to sign in again (``prompt=login``,
``max_age``). The bundled identity provider then shows a form with the
password field only and names the person it re-authenticates. The pages here
are recorded from the bundled identity provider (26.8.2, see
``fixtures/idp-26.8.2/README.md``) and served by a stand-in of console and
issuer behind one TLS edge. The helper answers the password-only form only
on a re-authentication of a person it already signed in at that issuer;
every other form still ends in ``more-steps``.
"""

from __future__ import annotations

import datetime as dt
import importlib.util
import ipaddress
import json
import ssl
import sys
import threading
from collections.abc import Iterator
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import ModuleType
from typing import Any, ClassVar
from urllib.parse import parse_qs, urlencode, urlsplit

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

HELPERS = Path(__file__).resolve().parents[1] / "flow-smoke"
PAGES = Path(__file__).resolve().parent / "fixtures" / "idp-26.8.2"
PASSWORD = "check-password-of-the-test-0123456"  # noqa: S105 - value of the test only
PERSON = "flow-check-1"
# The console names a session by the display name of the token and the
# account by its user name (``preferred_username``); an account of the
# platform realm carries a display name of its own.
DISPLAY_NAME = "Check flow-check-1"
AUTHORIZE = "/idp/realms/flow/protocol/openid-connect/auth"
ACTION = "/idp/realms/flow/login-actions/authenticate"
OTP_FIELD = (
    '<input id="otp" name="otp" value="" type="text" autocomplete="one-time-code"/>\n'
    '                    <input type="hidden" id="id-hidden-input" name="credentialId" />'
)


def _load(name: str) -> ModuleType:
    sys.path.insert(0, str(HELPERS))
    try:
        spec = importlib.util.spec_from_file_location(name, HELPERS / f"{name}.py")
        assert spec is not None
        assert spec.loader is not None
        module = importlib.util.module_from_spec(spec)
        sys.modules[name] = module
        spec.loader.exec_module(module)
        return module
    finally:
        sys.path.remove(str(HELPERS))


sign_in = _load("sign_in")
smoke_flow = _load("smoke_flow")


def page(name: str) -> str:
    return (PAGES / f"{name}.html").read_text()


class Site(BaseHTTPRequestHandler):
    """Console and bundled issuer of one installation behind one TLS edge.

    The issuer keeps one session per browser (cookie ``KEYCLOAK_IDENTITY``):
    without it the authorization shows the recorded login form; with it and
    ``prompt=login`` or ``max_age`` it shows the recorded re-authentication
    form; with it and neither, it answers at once (the decision scope)."""

    posts: ClassVar[list[dict[str, str]]] = []
    # What the issuer shows instead of the recorded pages, per kind of page.
    shown: ClassVar[dict[str, str]] = {}
    # The page the issuer showed last: decides how the next post is answered.
    last: ClassVar[str] = ""
    # The account name of the console's session (``/auth/session``).
    account: ClassVar[str] = PERSON
    delegations: ClassVar[int] = 0
    # The grant page as the holder serves it: its Referrer-Policy decides
    # the Origin a browser sends with its form (FLOW-107).
    referrer_policy: ClassVar[str] = "same-origin"
    # Origin and Sec-Fetch-Site of each POST /delegation.
    grants: ClassVar[list[tuple[str | None, str | None]]] = []

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002 - name of the base class
        return

    def _send(self, status: int, body: str = "", headers: dict[str, str] | None = None) -> None:
        raw = body.encode()
        self.send_response(status)
        for name, value in (headers or {}).items():
            self.send_header(name, value)
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def _origin(self) -> str:
        return f"https://{self.headers['Host']}"

    def _cookie(self, name: str) -> str:
        for part in self.headers.get("Cookie", "").split(";"):
            key, _, value = part.strip().partition("=")
            if key == name:
                return value
        return ""

    def _authorize(self, callback: str, extra: dict[str, str]) -> str:
        params = {
            "response_type": "code",
            "client_id": "flow-console",
            "redirect_uri": f"{self._origin()}{callback}",
            "state": "state-1",
            "code_challenge": "c" * 43,
            "code_challenge_method": "S256",
        } | extra
        return f"{self._origin()}{AUTHORIZE}?{urlencode(params)}"

    def _show(self, kind: str, recorded: str) -> None:
        cls = type(self)
        cls.last = kind
        self._send(
            200,
            cls.shown.get(kind, page(recorded)),
            {"Set-Cookie": "AUTH_SESSION_ID=a1; Path=/idp/realms/flow/; Secure; HttpOnly"},
        )

    def do_GET(self) -> None:  # noqa: N802 - name of the base class
        url = urlsplit(self.path)
        query = {k: v[0] for k, v in parse_qs(url.query).items()}
        if url.path == "/auth/login":
            self._send(302, headers={"Location": self._authorize("/auth/callback", {})})
        elif url.path == AUTHORIZE:
            fresh = "login" in query.get("prompt", "").split() or "max_age" in query
            back = urlsplit(query["redirect_uri"]).path
            if not self._cookie("KEYCLOAK_IDENTITY"):
                self._show("login", "login")
            elif fresh:
                self._show("reauthentication", "reauthentication")
            else:
                self._send(302, headers={"Location": f"{self._origin()}{back}?code=c2&state=s"})
        elif url.path == "/auth/callback":
            self._send(
                303,
                headers={
                    "Location": "/",
                    "Set-Cookie": "__Host-flow_session=session-1; Path=/; Secure; HttpOnly",
                },
            )
        elif url.path == "/delegation":
            card = (
                "<main><h1>Vollmacht für Ihre Abläufe</h1>"
                '<form method="post" action="/delegation">'
                '<input type="hidden" name="pk_idem" value="smoke-1">'
                '<button type="submit" name="action" value="grant">Vollmacht erteilen</button> '
                '<button type="submit" name="action" value="cancel">Abbrechen</button>'
                "</form></main>"
            )
            headers = {"Content-Type": "text/html; charset=utf-8"}
            if Site.referrer_policy:
                headers["Referrer-Policy"] = Site.referrer_policy
            self._send(200, card, headers)
        elif url.path == "/auth/delegation/callback":
            type(self).delegations += 1
            self._send(200, '<p role="status">Vollmacht erteilt.</p>')
        elif url.path == "/auth/session":
            if self._cookie("__Host-flow_session") != "session-1":
                self._send(401)
                return
            body = json.dumps(
                {"name": DISPLAY_NAME, "user": Site.account, "roles": [], "csrf": "csrf-1"}
            )
            self._send(200, body, {"Content-Type": "application/json"})
        else:
            self._send(404)

    def do_POST(self) -> None:  # noqa: N802 - name of the base class
        cls = type(self)
        raw = self.rfile.read(int(self.headers.get("Content-Length", "0"))).decode()
        form = {k: v[0] for k, v in parse_qs(raw, keep_blank_values=True).items()}
        path = urlsplit(self.path).path
        if path == "/delegation":
            # The check of the holder: the configured origin exactly.
            origin = self.headers.get("Origin")
            cls.grants.append((origin, self.headers.get("Sec-Fetch-Site")))
            if origin != self._origin() or form.get("action") != "grant":
                self._send(403, "<p>Diese Anfrage kommt nicht von der Erteilungsseite.</p>")
                return
            location = self._authorize(
                "/auth/delegation/callback", {"prompt": "login", "max_age": "300"}
            )
            self._send(303, headers={"Location": location})
            return
        cls.posts.append(form)
        if path != ACTION or self._cookie("AUTH_SESSION_ID") != "a1":
            self._send(400)
        elif cls.last == "login" and form.get("password") == PASSWORD:
            self._send(
                302,
                headers={
                    "Location": f"{self._origin()}/auth/callback?code=c1&state=state-1",
                    "Set-Cookie": "KEYCLOAK_IDENTITY=i1; Path=/idp/realms/flow/; Secure; HttpOnly",
                },
            )
        elif cls.last == "login":
            self._send(200, page("login-wrong-password"))
        elif "username" in form or "otp" in form:
            # The recorded re-authentication form posts the password only.
            self._send(400)
        elif form.get("password") == PASSWORD:
            back = f"{self._origin()}/auth/delegation/callback?code=c3&state=state-1"
            self._send(302, headers={"Location": back})
        else:
            self._send(200, page("reauthentication-wrong-password"))


@dataclass
class Edge:
    console: str
    context: ssl.SSLContext


def _certificate(directory: Path) -> tuple[Path, Path]:
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "flow-edge")])
    now = dt.datetime.now(dt.UTC)
    cert = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - dt.timedelta(minutes=5))
        .not_valid_after(now + dt.timedelta(hours=1))
        .add_extension(
            x509.SubjectAlternativeName(
                [x509.DNSName("localhost"), x509.IPAddress(ipaddress.ip_address("127.0.0.1"))]
            ),
            critical=False,
        )
        .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
        .sign(key, hashes.SHA256())
    )
    cert_file, key_file = directory / "edge.pem", directory / "edge.key"
    cert_file.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    key_file.write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    return cert_file, key_file


@pytest.fixture
def edge(tmp_path: Path) -> Iterator[Edge]:
    Site.posts, Site.shown, Site.last, Site.delegations = [], {}, "", 0
    Site.account = PERSON
    Site.referrer_policy, Site.grants = "same-origin", []
    cert, key = _certificate(tmp_path)
    server = ThreadingHTTPServer(("127.0.0.1", 0), Site)
    serving = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    serving.load_cert_chain(cert, key)
    server.socket = serving.wrap_socket(server.socket, server_side=True)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    client = ssl.create_default_context(cafile=str(cert))
    yield Edge(f"https://localhost:{server.server_address[1]}", client)
    server.shutdown()
    server.server_close()
    thread.join(timeout=5)


def session(edge: Edge, password: str = PASSWORD) -> Any:
    browser = sign_in.Browser(edge.context, {})
    return smoke_flow.Session(edge.console, browser, PERSON, password)


def delegation_redirect(edge: Edge, browser: Any) -> str:
    """Where the grant page of the console sends the browser."""
    form = urlencode({"action": "grant"}).encode()
    headers = {"Content-Type": "application/x-www-form-urlencoded", "Origin": edge.console}
    status, location, _ = browser.send("POST", edge.console + "/delegation", form, headers)
    assert status == 303  # noqa: PLR2004
    return str(location)


def through(edge: Edge, browser: Any, location: str, user: str = PERSON) -> str:
    callback = edge.console + "/auth/delegation/callback"
    return str(sign_in.through_issuer(browser, location, callback, user, PASSWORD))


# -- the session of a check person --------------------------------------------------


def test_a_session_of_a_named_account_is_the_check_persons_own(edge: Edge) -> None:
    """The session is told by its account name: the display name of an
    account of the platform realm is not the user name."""
    person = session(edge)
    person.start()
    assert person.csrf == "csrf-1"


def test_a_session_of_another_account_is_refused(edge: Edge) -> None:
    Site.account = "flow-check-2"
    person = session(edge)
    with pytest.raises(smoke_flow.StepError) as raised:
        person.start()
    assert raised.value.detail == f"{PERSON}: Sitzung / session user"


# -- the recorded pages -------------------------------------------------------------


def test_the_recorded_pages_are_the_two_forms_of_the_bundled_provider() -> None:
    def asked(name: str) -> list[tuple[str, str]]:
        form = sign_in._login_form(page(name))
        assert form is not None
        return sorted((k, n) for k, n, _ in form.fields if k not in sign_in._QUIET)

    assert asked("login") == [("password", "password"), ("text", "username")]
    assert asked("login-wrong-password") == [("password", "password"), ("text", "username")]
    assert asked("reauthentication") == [("password", "password")]
    assert asked("reauthentication-wrong-password") == [("password", "password")]


# -- unit: which form the helper answers ----------------------------------------------


def test_the_password_only_form_after_prompt_login_passes(
    edge: Edge, capsys: pytest.CaptureFixture[str]
) -> None:
    person = session(edge)
    person.start()
    location = through(edge, person.browser, delegation_redirect(edge, person.browser))
    assert location.startswith(edge.console + "/auth/delegation/callback?")
    # One post for the first sign-in, one for the re-authentication: the
    # password only, the user name is not posted again.
    assert len(Site.posts) == 2  # noqa: PLR2004
    assert set(Site.posts[1]) == {"password", "credentialId"}
    out = capsys.readouterr()
    assert PASSWORD not in out.out + out.err


def test_max_age_alone_also_asks_for_a_re_authentication(edge: Edge) -> None:
    person = session(edge)
    person.start()
    redirect = delegation_redirect(edge, person.browser)
    parts = urlsplit(redirect)
    query = {k: v[0] for k, v in parse_qs(parts.query).items()}
    del query["prompt"]
    location = through(edge, person.browser, parts._replace(query=urlencode(query)).geturl())
    assert location.startswith(edge.console + "/auth/delegation/callback?")


def test_the_password_only_form_on_a_first_sign_in_ends_in_more_steps(edge: Edge) -> None:
    Site.shown = {"login": page("reauthentication")}
    browser = sign_in.Browser(edge.context, {})
    with pytest.raises(sign_in.SignInError) as error:
        sign_in.sign_in(edge.console, browser, PERSON, PASSWORD)
    assert (error.value.code, error.value.word) == (sign_in.EX_MORE, "more-steps")
    assert Site.posts == []


def test_prompt_login_without_an_earlier_sign_in_of_the_person_ends_in_more_steps(
    edge: Edge,
) -> None:
    """The authorization asks for a re-authentication, but this helper never
    signed the person in at the issuer: the form is not answered."""
    Site.shown = {"login": page("reauthentication")}
    browser = sign_in.Browser(edge.context, {})
    with pytest.raises(sign_in.SignInError) as error:
        through(edge, browser, delegation_redirect(edge, browser))
    assert (error.value.code, error.value.word) == (sign_in.EX_MORE, "more-steps")
    assert Site.posts == []


def test_a_re_authentication_of_another_person_gets_no_password(edge: Edge) -> None:
    person = session(edge)
    person.start()
    redirect = delegation_redirect(edge, person.browser)
    with pytest.raises(sign_in.SignInError) as error:
        through(edge, person.browser, redirect, user="flow-check-2")
    assert error.value.word == "more-steps"
    assert len(Site.posts) == 1


def test_a_page_naming_another_person_gets_no_password(edge: Edge) -> None:
    person = session(edge)
    person.start()
    Site.shown = {
        "reauthentication": page("reauthentication").replace(
            'id="kc-attempted-username" value="flow-check-1"',
            'id="kc-attempted-username" value="flow-check-2"',
        )
    }
    with pytest.raises(sign_in.SignInError) as error:
        through(edge, person.browser, delegation_redirect(edge, person.browser))
    assert (error.value.code, error.value.word) == (sign_in.EX_FAILED, "other-person")
    assert len(Site.posts) == 1


def test_a_re_authentication_form_with_an_extra_required_field_ends_in_more_steps(
    edge: Edge,
) -> None:
    person = session(edge)
    person.start()
    recorded = page("reauthentication")
    hidden = '<input type="hidden" id="id-hidden-input" name="credentialId" />'
    assert hidden in recorded
    Site.shown = {"reauthentication": recorded.replace(hidden, OTP_FIELD)}
    with pytest.raises(sign_in.SignInError) as error:
        through(edge, person.browser, delegation_redirect(edge, person.browser))
    assert (error.value.code, error.value.word) == (sign_in.EX_MORE, "more-steps")
    assert len(Site.posts) == 1


def test_a_wrong_password_at_the_re_authentication_is_named_and_not_tried_again(
    edge: Edge, capsys: pytest.CaptureFixture[str]
) -> None:
    person = session(edge)
    person.start()
    redirect = delegation_redirect(edge, person.browser)
    with pytest.raises(sign_in.SignInError) as error:
        sign_in.through_issuer(
            person.browser,
            redirect,
            edge.console + "/auth/delegation/callback",
            PERSON,
            "not-the-password",
        )
    assert (error.value.code, error.value.word) == (sign_in.EX_WRONG, "wrong-password")
    assert len(Site.posts) == 2  # noqa: PLR2004
    out = capsys.readouterr()
    assert "not-the-password" not in out.out + out.err


def test_the_first_sign_in_with_the_recorded_login_form_still_passes(edge: Edge) -> None:
    browser = sign_in.Browser(edge.context, {})
    sign_in.sign_in(edge.console, browser, PERSON, PASSWORD)
    assert Site.posts[0]["username"] == PERSON
    assert browser.cookies[edge.console]["__Host-flow_session"] == "session-1"


def test_a_wrong_password_at_the_recorded_login_form_is_named(edge: Edge) -> None:
    browser = sign_in.Browser(edge.context, {})
    with pytest.raises(sign_in.SignInError) as error:
        sign_in.sign_in(edge.console, browser, PERSON, "not-the-password")
    assert error.value.word == "wrong-password"


# -- the delegation step of the smoke example ---------------------------------


def test_the_delegation_step_of_the_smoke_example_passes(edge: Edge) -> None:
    """``Session.delegate`` is the grant of ``flow.run`` in the checkpoint
    ``example``: against the recorded pages it passes the re-authentication."""
    person = session(edge)
    person.start()
    person.delegate()
    assert Site.delegations == 1


def test_the_delegation_step_posts_the_form_of_the_page_as_a_browser(edge: Edge) -> None:
    """The grant step reads the page and posts its form with the headers a
    browser sends for it: no Origin of its own (FLOW-107)."""
    person = session(edge)
    person.start()
    person.delegate()
    assert Site.grants == [(edge.console, "same-origin")]
    assert Site.delegations == 1


@pytest.mark.parametrize(
    "policy", ["no-referrer", "same-origin, no-referrer", "unknown, no-referrer"]
)
def test_the_delegation_step_fails_against_a_page_served_with_no_referrer(
    edge: Edge, policy: str
) -> None:
    """With ``Referrer-Policy: no-referrer`` a browser posts the grant with
    ``Origin: null`` and the holder refuses it: so does the smoke test."""
    Site.referrer_policy = policy
    person = session(edge)
    person.start()
    with pytest.raises(smoke_flow.StepError) as raised:
        person.delegate()
    assert raised.value.detail == f"{PERSON}: Vollmacht / delegation 403 (no-referrer)"
    assert Site.grants == [("null", "same-origin")]
    assert Site.delegations == 0


@pytest.mark.parametrize(
    ("policy", "page", "action", "origin"),
    [
        # https://fetch.spec.whatwg.org/#serializing-a-request-origin
        ("no-referrer", "https://a.test/p", "https://a.test/x", "null"),
        ("same-origin", "https://a.test/p", "https://a.test/x", "https://a.test"),
        ("same-origin", "https://a.test/p", "https://b.test/x", "null"),
        ("strict-origin", "https://a.test/p", "https://b.test/x", "https://a.test"),
        ("strict-origin", "https://a.test/p", "http://a.test/x", "null"),
        ("strict-origin-when-cross-origin", "https://a.test/p", "http://b.test/x", "null"),
        ("no-referrer-when-downgrade", "https://a.test/p", "http://a.test/x", "null"),
        ("origin", "https://a.test/p", "http://b.test/x", "https://a.test"),
        ("unsafe-url", "https://a.test/p", "https://b.test/x", "https://a.test"),
        ("origin-when-cross-origin", "https://a.test:8443/p", "https://a.test:8443/x",
         "https://a.test:8443"),
        # The last known token counts; none: strict-origin-when-cross-origin.
        ("no-referrer, same-origin", "https://a.test/p", "https://a.test/x", "https://a.test"),
        ("same-origin, bogus", "https://a.test/p", "https://b.test/x", "null"),
        ("", "https://a.test/p", "https://a.test/x", "https://a.test"),
        ("bogus", "https://a.test/p", "http://a.test/x", "null"),
    ],
)  # fmt: skip
def test_the_origin_of_a_form_follows_the_referrer_policy_of_its_page(
    policy: str, page: str, action: str, origin: str
) -> None:
    assert smoke_flow.form_origin(policy, page, action) == origin


def test_the_delegation_step_names_a_wrong_password(edge: Edge) -> None:
    person = session(edge)
    person.start()
    person.password = "not-the-password"  # noqa: S105 - value of the test only
    with pytest.raises(sign_in.SignInError) as error:
        person.delegate()
    assert error.value.word == "wrong-password"
    assert Site.delegations == 0
