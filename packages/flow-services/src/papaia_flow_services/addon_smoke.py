"""``flow-smoke``: the smoke test of the add-on bundle (FLO-20, FLO-44-A1, BE-33).

The core runs it as the maintenance action ``smoke`` of the bundle
(``papaia-ctl addon run papaia-flow smoke``), with fixed arguments, in the
service ``flow-smoke`` of the profile ``actions``. It is the list of
``flowctl smoke`` of the standalone edition against the addresses of the
stack, in the same order, with the same titles, the same line on the
terminal, the same protocol line (JSON) and the same exit code:

* ``services``: flow-api answers on its listener, the database and the link
  to the identity provider accept a connection;
* ``readiness``: ``/readyz`` of flow-api is 200 (its probes named when not)
  and the issuer of the platform names itself in its discovery document;
* ``api-without-token``: the API refuses a call without a token (401);
* ``check-persons``: the three check accounts of the platform realm the
  installer asked for (``PAPAIA_FLOW_CHECK_ACCOUNTS``, A, B and C) and their
  passwords in the file the action alone mounts, read-only;
* ``code-sign-in``: each check account signs in at the console with the code
  flow (``sign_in.py``);
* ``example``, ``webhook-without-token``, ``schedule-without-sa``,
  ``self-approval``, ``inventory``: the functional checkpoints of
  ``smoke_flow.py`` as A, B and C in the check folder;
* ``chain``: the governance chain and its anchors verify, read with a
  read-only session and the public half of the anchor key.

A checkpoint whose prerequisite did not pass is "nicht geprüft" and counts as a
failure. The action has no Docker socket and creates no person: the check
accounts are persons of the platform realm, which get the check grant from
the directory reconciliation of flow-control (``FLOW_CHECK_ACCOUNTS``); the
action adds no client, scope or role to the realm.

The helpers are those of ``flowctl smoke`` (``deploy/flow-smoke``), which the
image carries under ``/opt/flow-smoke``; the action imports them and calls them in its own
process, so the passwords stay in its memory and never reach an argument. No
output, protocol line or detail carries a password, a token, a cookie or an
answer body. The protocol lines go to standard error, the container log of
the action.
"""

from __future__ import annotations

import contextlib
import functools
import io
import json
import os
import re
import socket
import ssl
import stat
import sys
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Final, Protocol

from papaia_flow_services import chain_doctor
from papaia_flow_services.check_identity import ACCOUNTS, CHECK_GROUP, accounts_in_order

EX_OK, EX_FAILED, EX_USAGE = 0, 1, 2
PASSED, FAILED, UNCHECKED = 0, 1, 2
ACCOUNTS_PROMPT: Final = "PAPAIA_FLOW_CHECK_ACCOUNTS"
ACCOUNTS_FILE: Final = "/run/flow-check/accounts"
HELPERS: Final = "/opt/flow-smoke"
MAX_FILE: Final = 4096
MAX_PASSWORD: Final = 256
MAX_DETAIL: Final = 300
# The word of a failed sign-in as the helper prints it (sign_in.REASONS).
_WORD: Final = re.compile(r"^[a-z][a-z-]{0,31}$")
# The required action the helper names after more-steps (sign_in.REQUIRED_ACTIONS).
_REQUIRED: Final = re.compile(r"^more-steps ([A-Za-z_-]{1,40})$")
TIMEOUT_S: Final = 10.0
# The functional checkpoints of smoke_flow.py and its results.
FLOW_CHECKPOINTS: Final = (
    "example",
    "webhook-without-token",
    "schedule-without-sa",
    "self-approval",
    "inventory",
)
FLOW_RESULTS: Final = frozenset({"passed", "failed", "skipped"})
SHOWN: Final = {
    PASSED: ("bestanden", "bestanden       "),
    FAILED: ("nicht bestanden", "nicht bestanden "),
    UNCHECKED: ("nicht geprüft", "nicht geprüft   "),
}


class Net(Protocol):
    """What the checkpoints ask of the network."""

    def get(self, url: str, trust: str | None, host: str | None = None) -> tuple[int, str]:
        """Status and body (at most 64 KiB) of a GET; 0 when nothing answered."""
        ...

    def connect(self, host: str, port: int) -> bool:
        """Whether a TCP connection is accepted."""
        ...


class Helpers(Protocol):
    """``sign_in.py`` and ``smoke_flow.py`` of the image, in this process."""

    def sign_in(self, user: str, password: str) -> tuple[int, str]:
        """Exit code and word of one sign-in (0 ``signed-in``, 3, 4, 1)."""
        ...

    def flow(self, accounts: Sequence[tuple[str, str]]) -> dict[str, tuple[str, str]]:
        """Result and detail per functional checkpoint."""
        ...


Chain = Callable[[Mapping[str, str]], tuple[int, list[str]]]


class _Stay(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args: object, **kwargs: object) -> None:
        return None


class Http:
    """Reads only (GET), follows no redirect, verifies TLS."""

    def get(self, url: str, trust: str | None, host: str | None = None) -> tuple[int, str]:
        context = ssl.create_default_context(cafile=trust) if trust else None
        handlers: list[urllib.request.BaseHandler] = [_Stay()]
        handlers.append(
            urllib.request.HTTPSHandler(context=context or ssl.create_default_context())
        )
        headers = {"Accept": "application/json"} | ({"Host": host} if host else {})
        request = urllib.request.Request(url, headers=headers)  # noqa: S310 - fixed https addresses
        try:
            with urllib.request.build_opener(*handlers).open(request, timeout=TIMEOUT_S) as answer:
                return int(answer.status), answer.read(65536).decode("utf-8", "replace")
        except urllib.error.HTTPError as error:
            try:
                body = error.read(65536).decode("utf-8", "replace")
            except (OSError, ValueError, AttributeError):
                body = ""
            return int(error.code), body
        except (urllib.error.URLError, OSError, ValueError):
            return 0, ""

    def connect(self, host: str, port: int) -> bool:
        try:
            with socket.create_connection((host, port), timeout=TIMEOUT_S):
                return True
        except OSError:
            return False


def verify_chain(env: Mapping[str, str]) -> tuple[int, list[str]]:  # pragma: no cover - database
    """``chain_doctor`` in this process: exit code and its lines."""
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        code = chain_doctor.main(dict(env))
    return code, out.getvalue().splitlines()


@dataclass(frozen=True)
class Settings:
    """The addresses of the stack, fixed in the bundle's compose file."""

    api: str
    api_trust: str
    console: str
    issuer: str
    idp: str
    database: tuple[str, int]
    accounts_file: str
    helpers: str
    chain_env: dict[str, str]

    @classmethod
    def from_env(cls, env: Mapping[str, str]) -> Settings:
        """Raises ``ValueError`` naming the setting that is missing or malformed."""
        values = {
            name: env.get(name, "").strip()
            for name in (
                "FLOW_SMOKE_API",
                "FLOW_SMOKE_API_TRUST",
                "FLOW_CONSOLE_URL",
                "FLOW_OIDC_ISSUER",
                "FLOW_SMOKE_IDP",
                "FLOW_DSN",
            )
        }
        for name, value in values.items():
            if not value:
                raise ValueError(name)
        for name in ("FLOW_SMOKE_API", "FLOW_CONSOLE_URL", "FLOW_SMOKE_IDP"):
            if _origin(values[name]) != values[name]:
                raise ValueError(name)
        issuer = urllib.parse.urlsplit(values["FLOW_OIDC_ISSUER"])
        if issuer.scheme != "https" or not issuer.hostname or issuer.query or issuer.fragment:
            raise ValueError("FLOW_OIDC_ISSUER")
        dsn = urllib.parse.urlsplit(values["FLOW_DSN"])
        if not dsn.hostname:
            raise ValueError("FLOW_DSN")
        chain_env = {
            k: env[k]
            for k in ("FLOW_DSN", "FLOW_DSN_PASSWORD_FILE", "FLOW_GOVERNANCE_PUBLIC_KEY")
            if env.get(k)
        }
        return cls(
            api=values["FLOW_SMOKE_API"],
            api_trust=values["FLOW_SMOKE_API_TRUST"],
            console=values["FLOW_CONSOLE_URL"],
            issuer=values["FLOW_OIDC_ISSUER"].rstrip("/"),
            idp=values["FLOW_SMOKE_IDP"],
            database=(dsn.hostname, dsn.port or 5432),
            accounts_file=env.get("FLOW_CHECK_ACCOUNTS_FILE") or ACCOUNTS_FILE,
            helpers=env.get("FLOW_SMOKE_HELPERS") or HELPERS,
            chain_env=chain_env,
        )


def _origin(url: str) -> str:
    """``scheme://host[:port]`` of an https address without path; empty otherwise."""
    parts = urllib.parse.urlsplit(url)
    try:
        parts.port  # noqa: B018 - raises for an invalid port
    except ValueError:
        return ""
    if parts.scheme != "https" or not parts.hostname or parts.path not in ("", "/"):
        return ""
    if parts.query or parts.fragment or parts.username or parts.password:
        return ""
    return f"https://{parts.netloc}"


@dataclass
class ImageHelpers:
    """The helpers the image carries under ``/opt/flow-smoke`` (the files the
    standalone edition runs in flow-api as well), imported from there and called in this
    process: the passwords stay in its memory and never reach an argument.
    The console is reached at flow-api, the public issuer at the link to
    Keycloak; each under its public name."""

    settings: Settings
    _modules: tuple[Any, Any] | None = None

    def _load(self) -> tuple[Any, Any]:
        if self._modules is None:
            if self.settings.helpers not in sys.path:
                sys.path.insert(0, self.settings.helpers)
            import sign_in  # type: ignore[import-not-found]  # noqa: PLC0415 - helper of the image
            import smoke_flow  # type: ignore[import-not-found]  # noqa: PLC0415 - helper of the image

            self._modules = (sign_in, smoke_flow)
        return self._modules

    def _context(self) -> ssl.SSLContext:
        context = ssl.create_default_context()
        context.load_verify_locations(cafile=self.settings.api_trust)
        return context

    def _via(self) -> dict[str, str]:
        issuer = urllib.parse.urlsplit(self.settings.issuer)
        return {
            f"https://{issuer.netloc}": self.settings.idp,
            self.settings.console: self.settings.api,
        }

    def sign_in(self, user: str, password: str) -> tuple[int, str]:
        try:
            sign_in, _ = self._load()
            context = self._context()
        except (ImportError, OSError, ssl.SSLError):
            return EX_FAILED, "failed"
        # The check accounts belong to the platform realm: the sign-in asks
        # flow-api once whether the token names the check group (ADR 0176).
        code, word = sign_in.attempt(
            context, self.settings.console, self._via(), user, password, group=True
        )
        # Only a word of the helper's own list leaves it: the reason of a
        # failed sign-in (sign_in.REASONS) or the word of its exit code.
        known = sign_in.REASONS | {"signed-in", "wrong-password", "more-steps", "group-missing"}
        # "more-steps NAME": the required action of the issuer, by its fixed list.
        actions: frozenset[str] = getattr(sign_in, "REQUIRED_ACTIONS", frozenset())
        known |= {f"more-steps {action}" for action in actions}
        return int(code), str(word) if word in known else "failed"

    def flow(self, accounts: Sequence[tuple[str, str]]) -> dict[str, tuple[str, str]]:
        try:
            _, smoke_flow = self._load()
            context = self._context()
            definitions = smoke_flow.read_definitions(Path(self.settings.helpers) / "smoke")
        except (ImportError, OSError, ssl.SSLError, UnicodeDecodeError):
            return {}
        results = smoke_flow.checkpoints(
            context, self.settings.console, self._via(), list(accounts), definitions
        )
        return {str(k): (str(r), str(d)) for k, (r, d) in results.items()}


class AccountsError(Exception):
    """The check accounts cannot be used; ``detail`` names why, never a password."""

    def __init__(self, detail: str) -> None:
        super().__init__(detail)
        self.detail = detail


def read_accounts(path: str, names: Sequence[str]) -> list[tuple[str, str]]:
    """The passwords of ``names`` (A, B, C) from the file of the check accounts:
    three lines ``user:password`` in that order, a regular file of the
    action's own user that no group or other may read."""
    file = Path(path)
    try:
        info = file.lstat()
    except FileNotFoundError:
        raise AccountsError(f"Datei der Prüfkonten fehlt ({path})") from None
    except OSError:
        raise AccountsError(f"Datei der Prüfkonten nicht lesbar ({path})") from None
    if not stat.S_ISREG(info.st_mode):
        raise AccountsError(f"Datei der Prüfkonten ist keine Datei ({path})")
    if info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise AccountsError(
            f"Datei der Prüfkonten muss dem Benutzer {os.getuid()} gehören, Rechte 0600 ({path})"
        )
    if info.st_size > MAX_FILE:
        raise AccountsError(f"Datei der Prüfkonten ist größer als {MAX_FILE} Bytes")
    try:
        text = file.read_bytes().decode("utf-8")
    except OSError:
        raise AccountsError(f"Datei der Prüfkonten nicht lesbar ({path})") from None
    except UnicodeDecodeError:
        raise AccountsError("Datei der Prüfkonten ist kein UTF-8") from None
    found: dict[str, str] = {}
    lines = text.removesuffix("\n").split("\n") if text else []
    for number, line in enumerate(lines, 1):
        user, colon, password = line.partition(":")
        if not colon or user not in names or user in found:
            raise AccountsError(f"Zeile {number} der Prüfkonten ist nicht benutzer:kennwort")
        if not (1 <= len(password) <= MAX_PASSWORD and password.isprintable()):
            raise AccountsError(f"Kennwort von {user}: 1 bis {MAX_PASSWORD} druckbare Zeichen")
        found[user] = password
    missing = [n for n in names if n not in found]
    if missing:
        raise AccountsError("Kennwort fehlt für: " + ", ".join(missing))
    return [(n, found[n]) for n in names]


def _clean(text: str) -> str:
    return " ".join(text.split())[:MAX_DETAIL]


@dataclass
class Smoke:
    """The list of the bundle; ``run`` returns the exit code."""

    settings: Settings | None
    names: list[str] | None
    names_error: str
    net: Net
    helpers: Helpers | None
    chain: Chain
    out: Callable[[str], None]
    log: Callable[[str], None]
    now: Callable[[], str] = lambda: datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    failures: int = 0
    not_passed: set[str] = field(default_factory=set)
    accounts: list[tuple[str, str]] = field(default_factory=list)
    flow_lines: dict[str, tuple[str, str]] = field(default_factory=dict)

    # -- the checkpoints ----------------------------------------------------------------

    def _ready(self) -> Settings:
        if self.settings is None:
            raise AccountsError("Einstellungen")
        return self.settings

    def services(self) -> tuple[int, str]:
        s = self._ready()
        bad = []
        if self.net.get(f"{s.api}/healthz", s.api_trust)[0] != 200:  # noqa: PLR2004
            bad.append("flow-api")
        if not self.net.connect(*s.database):
            bad.append(s.database[0])
        idp = urllib.parse.urlsplit(s.idp)
        if not self.net.connect(idp.hostname or "", idp.port or 443):
            bad.append(idp.hostname or "keycloak")
        return (FAILED if bad else PASSED), " ".join(bad)

    def readiness(self) -> tuple[int, str]:
        s = self._ready()
        bad = []
        status, body = self.net.get(f"{s.api}/readyz", s.api_trust)
        if status != 200:  # noqa: PLR2004
            failed = []
            with contextlib.suppress(ValueError, AttributeError):
                checks = json.loads(body).get("checks") or {}
                failed = sorted(str(k) for k, v in checks.items() if v != "ok")
            bad.append(f"flow-api ({', '.join(failed)})" if failed else "flow-api")
        issuer = urllib.parse.urlsplit(s.issuer)
        status, body = self.net.get(
            f"{s.idp}{issuer.path}/.well-known/openid-configuration", None, issuer.netloc
        )
        named = ""
        with contextlib.suppress(ValueError, AttributeError):
            named = str(json.loads(body).get("issuer", ""))
        if status != 200 or named.rstrip("/") != s.issuer:  # noqa: PLR2004
            bad.append("issuer")
        return (FAILED if bad else PASSED), " ".join(bad)

    def api_without_token(self) -> tuple[int, str]:
        s = self._ready()
        status, _ = self.net.get(f"{s.api}/api/v1/workflows", s.api_trust)
        return (PASSED, "") if status == 401 else (FAILED, "/api/v1/workflows")  # noqa: PLR2004

    def check_persons(self) -> tuple[int, str]:
        s = self._ready()
        if self.names is None:
            return FAILED, f"{ACCOUNTS_PROMPT}: {self.names_error}"
        if not self.names:
            return FAILED, f"Prüfkonten fehlen: {ACCOUNTS_PROMPT} nennt A, B und C nicht"
        try:
            self.accounts = read_accounts(s.accounts_file, self.names)
        except AccountsError as error:
            return FAILED, error.detail
        return PASSED, ", ".join(self.names)

    def _helpers(self) -> Helpers:
        if self.helpers is None:
            raise AccountsError("Einstellungen")
        return self.helpers

    def code_sign_in(self) -> tuple[int, str]:
        if len(self.accounts) != ACCOUNTS:
            return FAILED, "keine Prüfkonten"
        for user, password in self.accounts:
            code, word = self._helpers().sign_in(user, password)
            if code == 0 and word == "signed-in":
                continue
            step = _REQUIRED.match(word)
            reason = {
                3: "Kennwort abgelehnt",
                4: "Anmeldung verlangt weitere Schritte" + (f" ({step[1]})" if step else ""),
                5: f"Token ohne Prüfgruppe {CHECK_GROUP}",
            }
            # Any other code: the helper's word names the cause (sign_in.py).
            failed = "Anmeldung fehlgeschlagen"
            if _WORD.match(word):
                failed += f" ({word})"
            return FAILED, f"{user}: {reason.get(code, failed)}"
        return PASSED, ""

    def _run_flow(self) -> None:
        try:
            found = self._helpers().flow(self.accounts)
        except AccountsError:
            return
        for name, (result, detail) in found.items():
            if name in FLOW_CHECKPOINTS and result in FLOW_RESULTS:
                self.flow_lines[name] = (result, _clean(detail))

    def _flow(self, name: str) -> tuple[int, str]:
        result, detail = self.flow_lines.get(name, ("", ""))
        if result == "passed":
            return PASSED, detail
        if result == "failed":
            return FAILED, detail
        if result == "skipped":
            return UNCHECKED, f"hängt ab von {detail}"
        return UNCHECKED, "kein Ergebnis"

    def chain_check(self) -> tuple[int, str]:
        code, lines = self.chain(self._ready().chain_env)
        for line in lines:
            self.log(json.dumps({"chain": _clean(line)}, ensure_ascii=False))
        if code == 0:
            return PASSED, ""
        if code == chain_doctor.EX_FINDINGS:
            return FAILED, "Befunde, siehe Protokoll"
        return FAILED, f"nicht prüfbar (Rückgabewert {code})"

    # -- the list -------------------------------------------------------------------------

    def checkpoint(
        self,
        name: str,
        title: str,
        step: Callable[[], tuple[int, str]],
        needs: Sequence[str] = (),
    ) -> None:
        missing = [n for n in needs if n in self.not_passed]
        if missing:
            status, detail = UNCHECKED, "hängt ab von " + ", ".join(missing)
        else:
            try:
                status, detail = step()
            except AccountsError as error:
                status, detail = FAILED, error.detail
        detail = _clean(detail)
        result, shown = SHOWN[status]
        if status != PASSED:
            self.not_passed.add(name)
            self.failures += 1
        self.out(f"{shown} {title}{': ' + detail if detail else ''}")
        self.log(
            json.dumps(
                {
                    "checkpoint": name,
                    "title": title,
                    "result": result,
                    "detail": detail,
                    "time": self.now(),
                },
                ensure_ascii=False,
            )
        )

    def run(self, version: str) -> int:
        self.log(json.dumps({"smoke": "papaia-flow-addon", "version": version, "time": self.now()}))
        self.out(f"Rauchtest papaia Flow {version}")
        self.checkpoint("services", "Dienste bereit", self.services)
        self.checkpoint("readiness", "Bereitschafts-Endpunkte 200", self.readiness)
        self.checkpoint("api-without-token", "API ohne Token 401", self.api_without_token)
        self.checkpoint(
            "check-persons", "Prüfkonten eingetragen", self.check_persons, ("services", "readiness")
        )
        self.checkpoint(
            "code-sign-in",
            "Anmeldung einer Person über den Code-Weg",
            self.code_sign_in,
            ("check-persons",),
        )
        if "code-sign-in" not in self.not_passed:
            self._run_flow()
        functional = (
            (
                "example",
                "Beispielablauf Webhook → Schritt → Freigabe durch zweite Person → Abschluss",
            ),
            ("webhook-without-token", "Webhook ohne Token 401"),
            ("schedule-without-sa", "Zeitplan ohne Dienstkonto abgelehnt"),
            ("self-approval", "Selbstfreigabe abgelehnt"),
        )
        for name, title in functional:
            self.checkpoint(name, title, functools.partial(self._flow, name), ("code-sign-in",))
        self.checkpoint(
            "chain", "Prüfkette verifiziert", self.chain_check, ("services", "readiness")
        )
        self.checkpoint(
            "inventory",
            "Bestand unverändert",
            lambda: self._flow("inventory"),
            ("code-sign-in",),
        )
        self.accounts = []
        if self.failures:
            self.out(f"Rauchtest nicht bestanden: {self.failures} Prüfpunkt(e).")
            return EX_FAILED
        self.out("Rauchtest bestanden.")
        return EX_OK


def _version() -> str:
    from importlib.metadata import PackageNotFoundError, version  # noqa: PLC0415

    try:
        return version("papaia-flow-services")
    except PackageNotFoundError:  # pragma: no cover - always installed
        return "0.0.0"


def main(
    argv: Sequence[str] | None = None,
    env: Mapping[str, str] | None = None,
    *,
    net: Net | None = None,
    helpers: Helpers | None = None,
    chain: Chain | None = None,
) -> int:
    """Runs the list; no argument is taken (the action's arguments are fixed)."""
    args = list(sys.argv[1:] if argv is None else argv)
    if args:
        print("flow-smoke takes no arguments", file=sys.stderr)
        return EX_USAGE
    environment = dict(os.environ if env is None else env)
    if env is None and os.environ.get("SSL_CERT_FILE") == "":
        # Empty in the compose file without a CA file of the operator: the
        # trust store of the image applies, here and in the helpers.
        del os.environ["SSL_CERT_FILE"]
    settings: Settings | None
    try:
        settings = Settings.from_env(environment)
    except ValueError as error:
        print(f"flow-smoke: setting {error} is missing or malformed", file=sys.stderr)
        settings = None
    names: list[str] | None
    names_error = ""
    try:
        names = accounts_in_order(
            {"FLOW_CHECK_ACCOUNTS": environment.get("FLOW_CHECK_ACCOUNTS", "")}
        )
    except ValueError:
        names, names_error = (
            None,
            f"genau {ACCOUNTS} verschiedene Benutzernamen, durch Komma getrennt",
        )
    smoke = Smoke(
        settings,
        names,
        names_error,
        net or Http(),
        helpers or (ImageHelpers(settings) if settings is not None else None),
        chain or verify_chain,
        out=lambda line: print(line, flush=True),
        log=lambda line: print(line, file=sys.stderr, flush=True),
    )
    return smoke.run(_version())


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
