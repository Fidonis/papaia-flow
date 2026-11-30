"""The sign-in helper of the smoke: the code flow with PKCE S256 at the
console client, by posting the issuer's login form, against a throw-away
realm of a local stand-in of console and issuer over TLS (FLO-20-A1)."""

from __future__ import annotations

import datetime as dt
import importlib.util
import ipaddress
import re
import ssl
import subprocess
import sys
import threading
from collections.abc import Iterator
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, ClassVar
from urllib.parse import parse_qs, urlencode, urlsplit

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

HELPERS = Path(__file__).resolve().parents[1] / "flow-smoke"
HELPER = HELPERS / "sign_in.py"
PASSWORD = "check-password-of-the-test-0123456"  # noqa: S105 - value of the test only
PUBLIC = "flow.example.com"
AUTHORIZE = "/idp/realms/flow/protocol/openid-connect/auth"
ACTION = "/idp/realms/flow/login-actions/authenticate"
REQUIRED = "/idp/realms/flow/login-actions/required-action"
# The page of the required action VERIFY_PROFILE of Keycloak 26.8.2, as the
# bundled identity provider shows it after the password to a person without
# email, first and last name (fixtures/idp-26.8.2/README.md).
VERIFY_PROFILE_PAGE = (
    Path(__file__).resolve().parent / "fixtures" / "idp-26.8.2" / "verify-profile.html"
).read_text("utf-8")

LOGIN_FORM = """<!doctype html><html><body>
<form id="kc-form-login" action="{action}" method="post">
<input id="username" name="username" type="text" autofocus>
<input id="password" name="password" type="password">
{extra}
<input type="hidden" id="id-hidden-input" name="credentialId">
<input name="login" id="kc-login" type="submit" value="Anmelden">
</form>{error}</body></html>"""

OTP_FORM = """<!doctype html><html><body>
<form id="kc-otp-login-form" action="{action}" method="post">
<input id="otp" name="otp" type="text" autocomplete="off">
<input name="login" type="submit" value="Anmelden">
</form></body></html>"""


class Site(BaseHTTPRequestHandler):
    """Console and issuer of one installation behind one TLS edge."""

    extra_field: ClassVar[str] = ""
    # Origin the login form posts to; empty for the issuer's own page.
    action_origin: ClassVar[str] = ""
    otp_for: ClassVar[set[str]] = set()
    posts: ClassVar[list[dict[str, str]]] = []
    hosts: ClassVar[set[str]] = set()
    challenge: ClassVar[dict[str, str]] = {}
    # Origin of the issuer when it is not the console's own (the platform's).
    issuer_origin: ClassVar[str] = ""
    console_origin: ClassVar[str] = ""
    # The answer of flow-api to the session's first request (--check-group).
    api_answer: ClassVar[tuple[int, str]] = (200, '{"open": 0, "overdue": 0}')
    api_calls: ClassVar[list[str]] = []
    # Faults of console and issuer that end a sign-in with the word of its reason.
    pkce: ClassVar[bool] = True
    authorize_status: ClassVar[int] = 200
    session_cookie: ClassVar[bool] = True
    # After the password: the issuer sends the person to a required action
    # ("redirect": 302 to its address, the page served there; "page": the
    # page as the answer of the post), with the query of that address.
    required: ClassVar[tuple[str, str]] = ("", "")
    required_page: ClassVar[str] = VERIFY_PROFILE_PAGE
    required_seen: ClassVar[list[str]] = []
    required_origin: ClassVar[str] = ""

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

    def do_GET(self) -> None:  # noqa: N802 - name of the base class
        cls = type(self)
        cls.hosts.add(self.headers.get("Host", ""))
        url = urlsplit(self.path)
        query = {k: v[0] for k, v in parse_qs(url.query).items()}
        if url.path == "/auth/login":
            params = {
                "response_type": "code",
                "client_id": "flow-console",
                "redirect_uri": f"{self._origin()}/auth/callback",
                "state": "state-1",
                "code_challenge": "c" * 43,
                "code_challenge_method": "S256" if cls.pkce else "plain",
            }
            self._send(
                302,
                headers={
                    "Location": f"{cls.issuer_origin or self._origin()}{AUTHORIZE}"
                    f"?{urlencode(params)}",
                    "Set-Cookie": "__Host-flow_login=binding-1; Path=/; Secure; HttpOnly",
                },
            )
        elif url.path == AUTHORIZE:
            cls.challenge = query
            self._send(
                cls.authorize_status,
                LOGIN_FORM.format(
                    action=f"{cls.action_origin}{ACTION}?session_code=s1",
                    extra=cls.extra_field,
                    error="",
                ),
                {"Set-Cookie": "AUTH_SESSION_ID=a1; Path=/idp/realms/flow/; Secure; HttpOnly"},
            )
        elif url.path == REQUIRED:
            cls.required_seen.append(self.path)
            self._send(200, cls.required_page)
        elif url.path == "/api/v1/me/tasks/summary":
            cls.api_calls.append(self.headers.get("Cookie", ""))
            if "__Host-flow_session=session-1" not in self.headers.get("Cookie", ""):
                self._send(401, '{"code": "FLOW-API-UNAUTHENTICATED"}')
            else:
                self._send(cls.api_answer[0], cls.api_answer[1])
        elif url.path == "/auth/callback":
            if "__Host-flow_login=binding-1" not in self.headers.get("Cookie", ""):
                self._send(400, "Die Anmeldung ist fehlgeschlagen. Sign-in failed.\n")
                return
            session = "__Host-flow_session=session-1; Path=/; Secure; HttpOnly"
            self._send(
                303,
                headers={"Location": "/"} | ({"Set-Cookie": session} if cls.session_cookie else {}),
            )
        else:
            self._send(404)

    def do_POST(self) -> None:  # noqa: N802 - name of the base class
        cls = type(self)
        cls.hosts.add(self.headers.get("Host", ""))
        raw = self.rfile.read(int(self.headers.get("Content-Length", "0"))).decode()
        form = {k: v[0] for k, v in parse_qs(raw, keep_blank_values=True).items()}
        cls.posts.append(form)
        if urlsplit(self.path).path != ACTION or "AUTH_SESSION_ID=a1" not in self.headers.get(
            "Cookie", ""
        ):
            self._send(400)
        elif form.get("password") != PASSWORD:
            error = '<span id="input-error">Ungültiger Benutzername oder Passwort.</span>'
            self._send(
                200, LOGIN_FORM.format(action=f"{ACTION}?session_code=s2", extra="", error=error)
            )
        elif form.get("username") in cls.otp_for:
            self._send(200, OTP_FORM.format(action=f"{ACTION}?session_code=s3"))
        elif cls.required[0] == "redirect":
            origin = cls.required_origin or self._origin()
            self._send(302, headers={"Location": f"{origin}{REQUIRED}?{cls.required[1]}"})
        elif cls.required[0] == "page":
            self._send(200, cls.required_page)
        else:
            back = cls.console_origin or self._origin()
            self._send(302, headers={"Location": f"{back}/auth/callback?code=c1&state=state-1"})


@dataclass
class Edge:
    port: int
    trust: Path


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
    Site.extra_field, Site.otp_for, Site.posts, Site.hosts, Site.challenge = (
        "",
        set(),
        [],
        set(),
        {},
    )
    Site.action_origin = Site.issuer_origin = Site.console_origin = ""
    Site.api_answer, Site.api_calls = (200, '{"open": 0, "overdue": 0}'), []
    Site.pkce, Site.authorize_status, Site.session_cookie = True, 200, True
    Site.required, Site.required_page, Site.required_seen = ("", ""), VERIFY_PROFILE_PAGE, []
    Site.required_origin = ""
    cert, key = _certificate(tmp_path)
    server = ThreadingHTTPServer(("127.0.0.1", 0), Site)
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(cert, key)
    server.socket = context.wrap_socket(server.socket, server_side=True)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield Edge(server.server_address[1], cert)
    server.shutdown()
    server.server_close()
    thread.join(timeout=5)


def sign_in(
    edge: Edge,
    user: str,
    password: str,
    *,
    via: bool = False,
    group: bool = False,
    trust: Path | None = None,
) -> subprocess.CompletedProcess[str]:
    console = f"https://{PUBLIC}:{edge.port}" if via else f"https://localhost:{edge.port}"
    more = ["--via", f"https://127.0.0.1:{edge.port}"] if via else []
    more += ["--check-group"] if group else []
    return subprocess.run(  # noqa: S603 - the helper under test with fixed arguments
        [
            sys.executable,
            "-I",
            str(HELPER),
            "--console",
            console,
            "--trust",
            str(trust or edge.trust),
            *more,
        ],
        input=f"{user}\n{password}\n",
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )


ISSUER = "auth.example.com"


def _sign_in_with_issuer(
    edge: Edge, user: str, password: str, routes: list[str]
) -> subprocess.CompletedProcess[str]:
    """The console and the issuer of the platform on origins of their own,
    both reached at the inner address (the smoke action of the bundle)."""
    Site.issuer_origin = f"https://{ISSUER}:{edge.port}"
    Site.console_origin = f"https://{PUBLIC}:{edge.port}"
    return subprocess.run(  # noqa: S603 - the helper under test with fixed arguments
        [
            sys.executable,
            "-I",
            str(HELPER),
            "--console",
            Site.console_origin,
            "--via",
            f"https://127.0.0.1:{edge.port}",
            "--trust",
            str(edge.trust),
            *routes,
        ],
        input=f"{user}\n{password}\n",
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )


def test_an_issuer_of_its_own_origin_is_reached_at_its_inner_address(edge: Edge) -> None:
    route = f"https://{ISSUER}:{edge.port}=https://127.0.0.1:{edge.port}"
    done = _sign_in_with_issuer(edge, "flow-check-1", PASSWORD, ["--via-issuer", route])
    assert done.returncode == 0, done.stderr
    assert done.stdout.strip() == "signed-in"
    # The issuer was asked under its public name, the console under its own.
    assert {f"{ISSUER}:{edge.port}", f"{PUBLIC}:{edge.port}"} <= Site.hosts
    assert Site.posts[0]["username"] == "flow-check-1"
    assert PASSWORD not in done.stdout + done.stderr


def test_without_the_route_the_public_issuer_is_not_reached(edge: Edge) -> None:
    done = _sign_in_with_issuer(edge, "flow-check-1", PASSWORD, [])
    assert done.returncode == 1
    assert done.stdout.strip() == "unreachable"
    assert Site.posts == []


def test_a_check_person_signs_in_with_the_code_flow_and_pkce(edge: Edge) -> None:
    done = sign_in(edge, "flow-check-1", PASSWORD)
    assert done.returncode == 0, done.stderr
    assert done.stdout.strip() == "signed-in"
    assert Site.challenge["code_challenge_method"] == "S256"
    assert Site.challenge["client_id"] == "flow-console"
    assert len(Site.posts) == 1
    assert Site.posts[0]["username"] == "flow-check-1"
    assert PASSWORD not in done.stdout + done.stderr


def test_without_check_group_the_session_asks_flow_api_nothing(edge: Edge) -> None:
    done = sign_in(edge, "flow-check-1", PASSWORD)
    assert done.returncode == 0, done.stderr
    assert Site.api_calls == []


def test_check_group_asks_flow_api_once_with_the_new_session(edge: Edge) -> None:
    done = sign_in(edge, "flow-check-2", PASSWORD, group=True)
    assert done.returncode == 0, done.stderr
    assert done.stdout.strip() == "signed-in"
    assert len(Site.api_calls) == 1
    assert "__Host-flow_session=session-1" in Site.api_calls[0]


def test_a_token_without_the_check_group_is_named(edge: Edge) -> None:
    """Way b: flow-api refuses a check account whose token does not name
    /flow-check (FLOW-097); the helper names it in one word."""
    Site.api_answer = (403, '{"code": "FLOW-CHECK-GROUP-MISSING", "title": "x"}')
    done = sign_in(edge, "flow-check-2", PASSWORD, group=True)
    assert done.returncode == 5  # noqa: PLR2004
    assert done.stdout.strip() == "group-missing"
    assert PASSWORD not in done.stdout + done.stderr


@pytest.mark.parametrize(
    "answer",
    [
        (403, '{"code": "FLOW-API-FORBIDDEN"}'),
        (500, "not json"),
        (403, '["FLOW-CHECK-GROUP-MISSING"]'),
    ],
)
def test_any_other_answer_of_flow_api_fails_the_sign_in(
    edge: Edge, answer: tuple[int, str]
) -> None:
    Site.api_answer = answer
    done = sign_in(edge, "flow-check-2", PASSWORD, group=True)
    assert done.returncode == 1
    assert done.stdout.strip() == "check-refused"


def test_the_edge_is_reached_by_its_inner_name_with_the_public_host(edge: Edge) -> None:
    done = sign_in(edge, "flow-check-1", PASSWORD, via=True)
    assert done.returncode == 0, done.stderr
    assert Site.hosts == {f"{PUBLIC}:{edge.port}"}


def test_a_wrong_password_is_named_and_not_tried_again(edge: Edge) -> None:
    done = sign_in(edge, "flow-check-1", "not-the-password")
    assert done.returncode == 3  # noqa: PLR2004
    assert done.stdout.strip() == "wrong-password"
    assert len(Site.posts) == 1
    assert "not-the-password" not in done.stdout + done.stderr


def test_an_extra_step_after_the_password_ends_the_sign_in(edge: Edge) -> None:
    Site.otp_for = {"flow-check-2"}
    done = sign_in(edge, "flow-check-2", PASSWORD)
    assert done.returncode == 4  # noqa: PLR2004
    assert done.stdout.strip() == "more-steps"
    assert len(Site.posts) == 1


def test_a_login_page_asking_for_more_is_not_posted(edge: Edge) -> None:
    Site.extra_field = '<input id="customer" name="customer" type="text">'
    done = sign_in(edge, "flow-check-1", PASSWORD)
    assert done.returncode == 4  # noqa: PLR2004
    assert done.stdout.strip() == "more-steps"
    assert Site.posts == []


def test_a_login_form_posting_to_another_origin_gets_no_password(edge: Edge) -> None:
    """The form of the login page points to another origin (here the same
    server under its address instead of its name): nothing is posted."""
    Site.action_origin = f"https://127.0.0.1:{edge.port}"
    done = sign_in(edge, "flow-check-1", PASSWORD)
    assert done.returncode == 1
    assert done.stdout.strip() == "form-origin"
    assert Site.posts == []
    assert PASSWORD not in done.stdout + done.stderr


def test_a_login_form_with_an_absolute_action_on_the_same_origin_is_posted(edge: Edge) -> None:
    Site.action_origin = f"https://localhost:{edge.port}"
    done = sign_in(edge, "flow-check-1", PASSWORD)
    assert done.returncode == 0, done.stderr
    assert len(Site.posts) == 1


@pytest.mark.parametrize(
    "stdin",
    ["", "flow-check-1\n", "bad user\nx\n", "flow-check-1\n" + "x" * 300 + "\n"],
)
def test_the_input_is_checked(edge: Edge, stdin: str) -> None:
    done = subprocess.run(  # noqa: S603 - the helper under test with fixed arguments
        [
            sys.executable,
            "-I",
            str(HELPER),
            "--console",
            f"https://localhost:{edge.port}",
            "--trust",
            str(edge.trust),
        ],
        input=stdin,
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert done.returncode == 2  # noqa: PLR2004
    assert Site.posts == []


@pytest.mark.parametrize(
    "args",
    [
        ["--console", "http://localhost:1"],
        ["--console", "https://localhost:1/path"],
        ["--console", "https://localhost:1", "--via", "https://x:1/y"],
        ["--console", "https://localhost:1", "--via-issuer", "https://a.example"],
        ["--console", "https://localhost:1", "--via-issuer", "http://a.example=https://k:8443"],
        ["--console", "https://localhost:1", "--via-issuer", "https://localhost:1=https://k:1"],
        ["--console", "https://localhost:1", "--unknown"],
        ["--console", "https://localhost:1", "--check-group", "yes"],
    ],
)
def test_the_arguments_are_checked(args: list[str]) -> None:
    done = subprocess.run(  # noqa: S603 - the helper under test with fixed arguments
        [sys.executable, "-I", str(HELPER), *args],
        input=f"flow-check-1\n{PASSWORD}\n",
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert done.returncode == 2  # noqa: PLR2004


def _reasons() -> frozenset[str]:
    spec = importlib.util.spec_from_file_location("sign_in_words", HELPER)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    # The helper's dataclasses look their module up while it loads.
    sys.modules[spec.name] = module
    try:
        spec.loader.exec_module(module)
    finally:
        del sys.modules[spec.name]
    return frozenset(module.REASONS)


@pytest.mark.parametrize(
    ("fault", "word"),
    [
        ({"pkce": False}, "console-start"),
        ({"authorize_status": 400}, "issuer-refused"),
        ({"authorize_status": 503}, "issuer-refused"),
        ({"session_cookie": False}, "no-session"),
    ],
)
def test_a_failed_sign_in_names_its_reason(edge: Edge, fault: dict[str, Any], word: str) -> None:
    """Exit 1 with the word of the reason, so that the smoke names the cause
    of a failed sign-in; never the password."""
    for name, value in fault.items():
        setattr(Site, name, value)
    done = sign_in(edge, "flow-check-1", PASSWORD)
    assert (done.returncode, done.stdout.strip()) == (1, word)
    assert word in _reasons()
    assert PASSWORD not in done.stdout + done.stderr


def test_an_untrusted_certificate_is_named(edge: Edge, tmp_path: Path) -> None:
    """TLS verification stays on: another CA than the edge's is refused as ``tls``."""
    other = tmp_path / "other"
    other.mkdir()
    foreign, _ = _certificate(other)
    done = sign_in(edge, "flow-check-1", PASSWORD, trust=foreign)
    assert (done.returncode, done.stdout.strip()) == (1, "tls")
    assert Site.posts == []
    assert PASSWORD not in done.stdout + done.stderr


def test_every_word_of_exit_one_is_a_reason() -> None:
    assert _reasons() == {
        "unreachable",
        "tls",
        "console-start",
        "issuer-refused",
        "form-origin",
        "other-person",
        "no-session",
        "check-refused",
        "failed",
    }


RECORDED_QUERY = "execution=VERIFY_PROFILE&client_id=flow-console&tab_id=recorded-tab"


@pytest.mark.parametrize(
    "required",
    [
        # Keycloak 26.8.2: 302 to the required action, its name in the address.
        ("redirect", RECORDED_QUERY),
        # The address names no action: the page of the issuer does.
        ("redirect", "client_id=flow-console&tab_id=recorded-tab"),
        # The answer of the post is the page itself.
        ("page", ""),
    ],
)
def test_a_required_action_after_the_password_is_named(
    edge: Edge, required: tuple[str, str]
) -> None:
    """A person without email, first and last name is sent to the profile step
    of the identity provider (FLOW-105): the sign-in ends with more-steps and
    names the required action from the fixed list, never a page body, cookie
    or password; the form of the step is not posted."""
    Site.required = required
    done = sign_in(edge, "flow-check-1", PASSWORD)
    assert done.returncode == 4  # noqa: PLR2004
    assert done.stdout.strip() == "more-steps VERIFY_PROFILE"
    assert len(Site.posts) == 1
    assert PASSWORD not in done.stdout + done.stderr
    assert "recorded" not in done.stdout + done.stderr


@pytest.mark.parametrize(
    "query",
    [
        "execution=OWN_STEP_OF_THE_ISSUER&client_id=flow-console",
        "execution=00000000-0000-4000-8000-000000000001&client_id=flow-console",
        "execution=VERIFY_PROFILE&execution=UPDATE_PASSWORD",
        "client_id=flow-console",
    ],
)
def test_an_unknown_required_action_is_named_more_steps_only(edge: Edge, query: str) -> None:
    Site.required = ("redirect", query)
    Site.required_page = VERIFY_PROFILE_PAGE.replace("execution=VERIFY_PROFILE", f"{query}")
    done = sign_in(edge, "flow-check-1", PASSWORD)
    assert done.returncode == 4  # noqa: PLR2004
    assert done.stdout.strip() == "more-steps"
    assert len(Site.posts) == 1


def test_the_page_of_a_required_action_is_read_on_the_issuer_origin_only(edge: Edge) -> None:
    """The helper reads the page of the step at the origin of the login page
    only (one GET, no form posted): a redirect to another origin is not
    followed."""
    Site.required = ("redirect", "client_id=flow-console")
    done = sign_in(edge, "flow-check-1", PASSWORD)
    assert done.stdout.strip() == "more-steps VERIFY_PROFILE"
    assert len(Site.required_seen) == 1
    assert len(Site.posts) == 1
    # The same server under another origin (its address instead of its name).
    Site.required_seen, Site.posts = [], []
    Site.required_origin = f"https://127.0.0.1:{edge.port}"
    done = sign_in(edge, "flow-check-1", PASSWORD)
    assert (done.returncode, done.stdout.strip()) == (4, "more-steps")
    assert Site.required_seen == []


def test_the_list_of_required_actions_is_fixed() -> None:
    spec = importlib.util.spec_from_file_location("sign_in_actions", HELPER)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    try:
        spec.loader.exec_module(module)
    finally:
        del sys.modules[spec.name]
    actions = module.REQUIRED_ACTIONS
    assert isinstance(actions, frozenset)
    assert {"VERIFY_PROFILE", "UPDATE_PROFILE", "UPDATE_PASSWORD", "CONFIGURE_TOTP",
            "VERIFY_EMAIL", "TERMS_AND_CONDITIONS"} <= actions  # fmt: skip
    assert all(re.fullmatch(r"[A-Za-z_-]{1,40}", a) for a in actions)
