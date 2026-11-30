"""Signs one check person in at the console with the code flow (FLO-20-A1).

Runs in flow-api during the smoke test: ``python3 /opt/flow-smoke/sign_in.py
--console ORIGIN [--via ORIGIN] [--via-issuer ORIGIN=ORIGIN] [--trust FILE]...
[--check-group]``
(the smoke action of the add-on bundle runs it the same way). User name and password
come on standard input, one line each, never as an argument. The helper
asks the console for a sign-in (``/auth/login``: code flow, PKCE ``S256``
at the client ``flow-console``), follows it to the issuer, posts the
issuer's login form with user name and password and hands the answer back
to the console, which must start a session. ``--via`` reaches the console's
origin (and an issuer on the same origin) at another address, the edge by
its inner name, with the public host in the ``Host`` header.
``--via-issuer PUBLIC=INNER`` does the same for an issuer on an origin of its
own: the bundle reaches the public issuer of the platform at the link to
Keycloak inside its network. The password still goes to the origin of the
login page only.

A login page that asks for more than user name and password, or a page
after the password that asks for anything (a second factor, a new
password, terms), ends the sign-in without a retry. The form with the
password field only is answered on a re-authentication alone (see
:func:`through_issuer`): the delegation's fresh sign-in of a person this
helper already signed in at that issuer. Prints one word and never a
password:

* ``signed-in`` (exit 0)
* ``wrong-password`` (exit 3): the issuer showed its login form again
* ``more-steps`` (exit 4): the sign-in asks for more steps; when the
  issuer sends the person to one of its required actions after the password
  (for example ``VERIFY_PROFILE``, a profile without email or name), the word
  is followed by the name of that action from the fixed list
  :data:`REQUIRED_ACTIONS` (``more-steps VERIFY_PROFILE``), else it stands
  alone; never a page body, cookie or password
* ``group-missing`` (exit 5): with ``--check-group``, flow-api refused the
  new session because the token does not name the check group
  (``FLOW-CHECK-GROUP-MISSING``: way b without the group in the token)
* exit 1 with the word of the reason (:data:`REASONS`), so that a failed
  sign-in names its cause: ``unreachable`` (no connection to an address),
  ``tls`` (the certificate of an address is not trusted or the handshake
  failed), ``console-start`` (the console did not send the browser to the
  issuer with PKCE ``S256``), ``issuer-refused`` (the issuer answered
  neither with a page nor with a redirect, or after the password with
  neither), ``form-origin`` (the login form posts to another origin: no
  password for it), ``other-person`` (the issuer re-authenticates another
  person), ``no-session`` (the console started no session from the
  issuer's answer), ``check-refused`` (with ``--check-group``, flow-api
  refused the new session for another reason) and ``failed`` for anything
  else; exit 2 for a wrong call.

``--check-group`` asks flow-api once with the new session
(``GET /api/v1/me/tasks/summary``): a check account acts only when its token
names ``/flow-check``, and the operator learns that at ``flowctl
check-accounts`` instead of from an empty task list.

Standard library only.
"""

from __future__ import annotations

import json
import re
import ssl
import sys
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from email.message import Message
from html.parser import HTMLParser
from http.client import HTTPResponse

EX_OK, EX_FAILED, EX_USAGE, EX_WRONG, EX_MORE, EX_GROUP = 0, 1, 2, 3, 4, 5
_ORIGIN = re.compile(r"^https://[A-Za-z0-9.-]{1,253}(:[0-9]{1,5})?$")
_USER = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._@-]{0,63}$")
_MAX_PASSWORD = 256
_MAX_PAGE = 1 << 20
_MAX_HOPS = 10
_SESSION_COOKIE = "__Host-flow_session"
_PROBE = "/api/v1/me/tasks/summary"
_GROUP_MISSING = "FLOW-CHECK-GROUP-MISSING"
_REDIRECTS = (302, 303)
# The words of exit 1: the reason of a failed sign-in, never more.
REASONS = frozenset(
    {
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
)
# The required actions of the identity provider a sign-in may be sent to after
# the password, by the name its address or page gives them (``execution``):
# only a name of this list is ever printed.
REQUIRED_ACTIONS = frozenset(
    {
        "VERIFY_PROFILE",
        "UPDATE_PROFILE",
        "UPDATE_PASSWORD",
        "CONFIGURE_TOTP",
        "CONFIGURE_RECOVERY_AUTHN_CODES",
        "VERIFY_EMAIL",
        "TERMS_AND_CONDITIONS",
        "webauthn-register",
        "webauthn-register-passwordless",
        "update_user_locale",
        "delete_account",
        "delete_credential",
    }
)
_REQUIRED_PATH = "/login-actions/required-action"
# What a login form may ask: the user name (as text or mail address) and the password.
_LOGIN_FIELDS = (
    [("password", "password"), ("text", "username")],
    [("email", "username"), ("password", "password")],
)
# What a re-authentication form may ask: the password only; the issuer keeps
# the user name from its session.
_REAUTH_FIELDS = ([("password", "password")],)
# Fields of a login form besides user name and password that ask nothing of
# the person: the hidden ones, the button and the remember-me box.
_QUIET = {"hidden", "submit", "button", "checkbox", "image", "reset"}


class SignInError(Exception):
    def __init__(self, code: int, word: str, action: str = "") -> None:
        super().__init__(word)
        self.code, self.word = code, word
        # A name of REQUIRED_ACTIONS, or empty.
        self.action = action if action in REQUIRED_ACTIONS else ""

    @property
    def said(self) -> str:
        """The word as the helper prints it: with the required action, if named."""
        return f"{self.word} {self.action}" if self.action else self.word


@dataclass
class Form:
    action: str = ""
    fields: list[tuple[str, str, str]] = field(default_factory=list)  # type, name, value


class Forms(HTMLParser):
    """Every form of a page with its input fields, and the user names the
    page shows read-only (the person an issuer re-authenticates)."""

    def __init__(self) -> None:
        super().__init__()
        self.forms: list[Form] = []
        self.named: set[str] = set()
        self._open: Form | None = None

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        values = {k: v or "" for k, v in attrs}
        if tag == "input" and "readonly" in values and "username" in values.get("id", "").lower():
            self.named.add(values.get("value", ""))
        if tag == "form":
            self._open = Form(values.get("action", ""))
            self.forms.append(self._open)
        elif tag in ("input", "select", "textarea") and self._open is not None:
            kind = values.get("type", "text").lower() if tag == "input" else tag
            self._open.fields.append((kind, values.get("name", ""), values.get("value", "")))
        elif tag == "button" and self._open is not None:
            # A button submits by default; its name and value go with the form.
            kind = values.get("type", "submit").lower()
            self._open.fields.append((kind, values.get("name", ""), values.get("value", "")))

    def handle_endtag(self, tag: str) -> None:
        if tag == "form":
            self._open = None


@dataclass
class Browser:
    """Requests without automatic redirects, cookies per origin, ``--via`` applied."""

    context: ssl.SSLContext
    via: dict[str, str]
    cookies: dict[str, dict[str, str]] = field(default_factory=dict)
    # Per issuer origin, the person this browser signed in there with user
    # name and password: the only one it re-authenticates there.
    signed_in: dict[tuple[str, str, int], str] = field(default_factory=dict)

    def request(self, url: str, form: dict[str, str] | None = None) -> tuple[int, str, str]:
        """(status, Location, body) of one request: GET, or POST of ``form``."""
        if form is None:
            return self.send("GET", url)
        data = urllib.parse.urlencode(form).encode()
        return self.send("POST", url, data, {"Content-Type": "application/x-www-form-urlencoded"})

    def send(
        self,
        method: str,
        url: str,
        data: bytes | None = None,
        extra: dict[str, str] | None = None,
    ) -> tuple[int, str, str]:
        """(status, Location, body) of one request with the cookies of its
        origin and ``extra`` headers; https only, no redirect followed."""
        status, location, body, _ = self.exchange(method, url, data, extra)
        return status, location, body

    def exchange(
        self,
        method: str,
        url: str,
        data: bytes | None = None,
        extra: dict[str, str] | None = None,
    ) -> tuple[int, str, str, Message]:
        """:meth:`send` with the headers of the answer."""
        parts = urllib.parse.urlsplit(url)
        origin = f"{parts.scheme}://{parts.netloc}"
        if parts.scheme != "https":
            raise SignInError(EX_FAILED, "failed")
        headers = {"Accept": "text/html"} | (extra or {})
        target = url
        if origin in self.via:
            target = self.via[origin] + url[len(origin) :]
            headers["Host"] = parts.netloc
        jar = self.cookies.setdefault(origin, {})
        if jar:
            headers["Cookie"] = "; ".join(f"{k}={v}" for k, v in jar.items())
        https = urllib.request.HTTPSHandler(context=self.context)
        opener = urllib.request.build_opener(_Stay(), https)
        request = urllib.request.Request(  # noqa: S310 - https only
            target, data=data, headers=headers, method=method
        )
        try:
            answer: HTTPResponse = opener.open(request, timeout=20)
        except urllib.error.HTTPError as error:
            answer = error  # type: ignore[assignment]
        except (urllib.error.URLError, OSError) as error:
            raise SignInError(EX_FAILED, _transport(error)) from error
        with answer:
            for value in answer.headers.get_all("Set-Cookie") or []:
                name, _, rest = value.partition("=")
                jar[name.strip()] = rest.split(";", 1)[0].strip()
            body = answer.read(_MAX_PAGE).decode("utf-8", "replace")
            location = urllib.parse.urljoin(url, answer.headers.get("Location", ""))
            return answer.status, location, body, answer.headers


def _transport(error: BaseException) -> str:
    """The word of a request that got no answer: ``tls`` when the TLS
    handshake failed (an untrusted certificate among them), else
    ``unreachable``."""
    reason = error.reason if isinstance(error, urllib.error.URLError) else error
    return "tls" if isinstance(reason, ssl.SSLError) else "unreachable"


class _Stay(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args: object, **kwargs: object) -> None:
        return None


def _page(body: str) -> Forms:
    parser = Forms()
    parser.feed(body)
    return parser


def _password_form(page: Forms) -> Form | None:
    """The form of ``page`` with a password field, or None."""
    return next((f for f in page.forms if any(k == "password" for k, _, _ in f.fields)), None)


def _login_form(body: str) -> Form | None:
    """The form with a password field, or None."""
    return _password_form(_page(body))


def _asked(form: Form) -> list[tuple[str, str]]:
    return sorted((kind, name) for kind, name, _ in form.fields if kind not in _QUIET)


def _asks_more(form: Form, again: bool = False) -> bool:
    """Whether the form asks for anything but user name and password; with
    ``again`` (a re-authentication), the password-only form asks no more."""
    asked = _asked(form)
    return asked not in _LOGIN_FIELDS and not (again and asked in _REAUTH_FIELDS)


def _fresh(url: str) -> bool:
    """Whether an authorization request asks for a fresh sign-in: ``prompt``
    names ``login``, or ``max_age`` is given."""
    query = urllib.parse.parse_qs(urllib.parse.urlsplit(url).query, keep_blank_values=True)
    prompts = " ".join(query.get("prompt", [])).split()
    return "login" in prompts or "max_age" in query


def _origin(url: str) -> tuple[str, str, int] | None:
    """Scheme, host and port of ``url``, lower case, the default port named;
    None for an address without a host or with an invalid port."""
    parts = urllib.parse.urlsplit(url)
    scheme = parts.scheme.lower()
    try:
        port = parts.port or {"https": 443, "http": 80}.get(scheme)
    except ValueError:
        return None
    if not parts.hostname or port is None:
        return None
    return (scheme, parts.hostname.lower(), port)


def _named_action(url: str) -> str:
    """The required action an address of the issuer names (``execution``),
    when it is one of :data:`REQUIRED_ACTIONS`; else empty."""
    parts = urllib.parse.urlsplit(url)
    if not parts.path.endswith(_REQUIRED_PATH):
        return ""
    named = urllib.parse.parse_qs(parts.query).get("execution", [])
    return named[0] if len(named) == 1 and named[0] in REQUIRED_ACTIONS else ""


def _page_action(url: str, body: str) -> str:
    """The required action a page of the issuer at ``url`` asks for, by the
    address its form posts to; else empty."""
    for form in _page(body).forms:
        named = _named_action(urllib.parse.urljoin(url, form.action))
        if named:
            return named
    return ""


def _step_action(browser: Browser, page: tuple[str, str, int] | None, location: str) -> str:
    """The required action the issuer sends the person to after the password:
    by its address, else by its page, read once with GET on the origin of
    the login page only. Nothing is posted there."""
    named = _named_action(location)
    if named or page is None or _origin(location) != page:
        return named
    try:
        status, _, body = browser.request(location)
    except (SignInError, OSError, ValueError):
        return ""
    return _page_action(location, body) if status == 200 else ""  # noqa: PLR2004


def through_issuer(browser: Browser, location: str, callback: str, user: str, password: str) -> str:
    """Follows ``location`` to the issuer and back to ``callback``; posts the
    login form with user name and password when the issuer shows one. The
    address of ``callback`` with the issuer's answer, not yet requested.

    The form with the password field only is a re-authentication: it is
    answered with the password alone when the authorization request asked
    for a fresh sign-in (``prompt=login`` or ``max_age``), this browser
    already signed ``user`` in at that issuer with user name and password,
    and the page names no other person. On a first sign-in it is a further
    step (``more-steps``)."""
    body = ""
    status = 0
    asked: list[str] = []
    for _ in range(_MAX_HOPS):
        asked.append(location)
        status, next_url, body = browser.request(location)
        if status not in _REDIRECTS:
            break
        location = next_url
        if location.startswith(callback + "?"):
            return location
    page = _origin(location)
    again = (
        page is not None
        and browser.signed_in.get(page) == user
        and any(_origin(url) == page and _fresh(url) for url in asked)
    )
    if status != 200:  # noqa: PLR2004
        raise SignInError(EX_FAILED, "issuer-refused")
    shown = _page(body)
    form = _password_form(shown)
    if form is None or _asks_more(form, again):
        raise SignInError(EX_MORE, "more-steps")
    action = urllib.parse.urljoin(location, form.action)
    if page is None or _origin(action) != page:
        # The password goes to the origin of the login page only.
        raise SignInError(EX_FAILED, "form-origin")
    password_only = _asked(form) in _REAUTH_FIELDS
    if password_only and shown.named - {user}:
        # The issuer re-authenticates another person: no password for it.
        raise SignInError(EX_FAILED, "other-person")
    fields = {name: value for kind, name, value in form.fields if kind == "hidden" and name}
    fields |= {"password": password} if password_only else {"username": user, "password": password}
    status, location, body = browser.request(action, fields)
    if status == 200:  # noqa: PLR2004
        retry = _login_form(body)
        same = _REAUTH_FIELDS if password_only else _LOGIN_FIELDS
        if retry is not None and _asked(retry) in same:
            raise SignInError(EX_WRONG, "wrong-password")
        raise SignInError(EX_MORE, "more-steps", _page_action(action, body))
    if status not in _REDIRECTS:
        raise SignInError(EX_FAILED, "issuer-refused")
    if not location.startswith(callback + "?"):
        # Sent on to another page of the issuer: a further step, named when
        # it is a required action of the list.
        raise SignInError(EX_MORE, "more-steps", _step_action(browser, page, location))
    if not password_only:
        browser.signed_in[page] = user
    return location


def sign_in(console: str, browser: Browser, user: str, password: str) -> None:
    status, location, _ = browser.request(f"{console}/auth/login")
    query = urllib.parse.parse_qs(urllib.parse.urlsplit(location).query)
    # The console asks for the code flow with PKCE S256 (ADR 0147).
    pkce = query.get("code_challenge_method") == ["S256"] and bool(query.get("code_challenge"))
    if status not in _REDIRECTS or not pkce:
        raise SignInError(EX_FAILED, "console-start")
    location = through_issuer(browser, location, f"{console}/auth/callback", user, password)
    status, _, _ = browser.request(location)
    if status not in _REDIRECTS or not browser.cookies.get(console, {}).get(_SESSION_COOKIE):
        raise SignInError(EX_FAILED, "no-session")


def check_group(console: str, browser: Browser) -> None:
    """One request of the new session to flow-api: it must be answered, and
    a refusal for a token without the check group is named."""
    headers = {"Accept": "application/json", "Origin": console}
    status, _, body = browser.send("GET", console + _PROBE, None, headers)
    if status == 200:  # noqa: PLR2004
        return
    try:
        answer = json.loads(body)
    except ValueError:
        answer = None
    code = answer.get("code") if isinstance(answer, dict) else None
    if status == 403 and code == _GROUP_MISSING:  # noqa: PLR2004
        raise SignInError(EX_GROUP, "group-missing")
    raise SignInError(EX_FAILED, "check-refused")


def issuer_route(value: str) -> tuple[str, str]:
    """``PUBLIC=INNER`` of ``--via-issuer``: two origins, https each."""
    public, _, inner = value.partition("=")
    if not (_ORIGIN.match(public) and _ORIGIN.match(inner)):
        raise SignInError(EX_USAGE, "usage")
    return public, inner


def _arguments(argv: list[str]) -> tuple[str, dict[str, str], list[str], bool]:
    console, via, trust, group = "", "", [], False
    routes: dict[str, str] = {}
    words = list(argv)
    while words:
        flag = words.pop(0)
        if flag == "--check-group" and not group:
            group = True
            continue
        if flag not in ("--console", "--via", "--via-issuer", "--trust") or not words:
            raise SignInError(EX_USAGE, "usage")
        value = words.pop(0)
        if flag == "--console":
            console = value
        elif flag == "--via":
            via = value
        elif flag == "--via-issuer":
            public, inner = issuer_route(value)
            routes[public] = inner
        else:
            trust.append(value)
    if not _ORIGIN.match(console) or (via and not _ORIGIN.match(via)) or len(trust) > 2:  # noqa: PLR2004
        raise SignInError(EX_USAGE, "usage")
    if console in routes:
        raise SignInError(EX_USAGE, "usage")
    return console, routes | ({console: via} if via else {}), trust, group


def _credentials(text: str) -> tuple[str, str]:
    lines = text.split("\n")
    if len(lines) < 2 or any(lines[2:]):  # noqa: PLR2004
        raise SignInError(EX_USAGE, "usage")
    user, password = lines[0], lines[1]
    if not (_USER.match(user) and 1 <= len(password) <= _MAX_PASSWORD and password.isprintable()):
        raise SignInError(EX_USAGE, "usage")
    return user, password


def attempt(  # noqa: PLR0913, PLR0917 - the parts of one sign-in
    context: ssl.SSLContext,
    console: str,
    via: dict[str, str],
    user: str,
    password: str,
    group: bool = False,
) -> tuple[int, str]:
    """One sign-in: exit code and word as :func:`main` prints them. The smoke
    action of the add-on bundle calls it in its own process."""
    try:
        browser = Browser(context, via)
        sign_in(console, browser, user, password)
        if group:
            check_group(console, browser)
    except SignInError as error:
        return error.code, error.said
    except ssl.SSLError:
        return EX_FAILED, "tls"
    except (OSError, ValueError):
        return EX_FAILED, "failed"
    return EX_OK, "signed-in"


def main(argv: list[str]) -> int:
    try:
        console, via, trust, group = _arguments(argv)
        user, password = _credentials(sys.stdin.read(1024))
        context = ssl.create_default_context()
        for path in trust:
            context.load_verify_locations(cafile=path)
    except SignInError as error:
        print(error.word)
        return error.code
    except (OSError, ValueError, ssl.SSLError):
        print("failed")
        return EX_FAILED
    code, word = attempt(context, console, via, user, password, group)
    print(word)
    return code


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
