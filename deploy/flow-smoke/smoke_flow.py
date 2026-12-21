"""The functional checkpoints of the smoke test, as three check persons (FLO-20-A1, A3).

Runs in flow-api during the smoke test: ``python3 /opt/flow-smoke/smoke_flow.py
--console ORIGIN [--via ORIGIN] [--via-issuer ORIGIN=ORIGIN] [--trust FILE]...
[--definitions DIR]`` (``--via-issuer`` as in ``sign_in.py``; the smoke action
of the add-on bundle runs it the same way).
User names and passwords of check persons A, B and C come on standard input,
two lines each, never as an argument. Each signs in at the console with the
code flow (``sign_in.py``) and acts through its session, as a browser does:
the API with the session cookie and ``X-Flow-CSRF``, a decision of an
approval step at ``/auth/decision``, the delegation ``flow.run`` at the grant
page (the page read and its form posted as a browser sends it: ``Origin`` as
the page's ``Referrer-Policy`` lets a browser send it, never set by hand). No
service account and no token of the helper's own is used.

In the check folder („Prüfordner“), with the workflows of ``--definitions``:

* ``example``: the example workflow (webhook, one local step, one approval
  step) is submitted by A, the reviewer slot approved by B, the data owner
  slot by C (the designated data owner of the check folder) and activated by
  A; a repeated smoke finds it active (the same digest gives no new
  version). A grants the delegation ``flow.run``, A's webhook call starts a
  run as A, A tries the approval task first: while four eyes are off A's
  vote decides it (a self-approval, ADR 0205), else B decides it; the run
  ends ``succeeded``;
* ``webhook-without-token``: the webhook without a session or token is 401;
* ``schedule-without-sa``: a schedule without a service account is refused
  at submission with ``FLOW-SCHEDULE-NO-SA``;
* ``self-approval``: A approving A's own submission in the data owner slot
  of a version of level H is refused, with ``FLOW-ACCESS-OWN-WORK`` while
  four eyes are on and with ``FLOW-RELEASE-NOT-DESIGNATED`` while they are
  off (A is no data owner of the check folder; ADR 0205), and B rejects it;
  A deciding the approval task of A's own run is refused while four eyes are
  on (``FLOW-APPROVAL-SELF``) and accepted flagged ``selbstfreigabe`` while
  they are off (ADR 0205);
* ``inventory``: persons, workflows and connections count the same before
  the first and after the last checkpoint (``/api/v1/inventory/counts``).

Prints one line per checkpoint, in this order, with three fields separated
by a tab: the checkpoint, the result (``passed``, ``failed`` or ``skipped``
when a checkpoint it depends on did not pass) and the detail (a fixed text,
error codes and counts; never a password, token, cookie or answer body).
``flowctl smoke`` writes them into its protocol. Exit 0 when all passed, 1
otherwise, 2 for a wrong call. Standard library only.
"""

from __future__ import annotations

import json
import re
import ssl
import sys
import time
import urllib.parse
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol

from sign_in import (
    _MAX_PASSWORD,
    _ORIGIN,
    _USER,
    EX_USAGE,
    Browser,
    Forms,
    SignInError,
    issuer_route,
    sign_in,
    through_issuer,
)

EX_OK, EX_FAILED = 0, 1
CHECKPOINTS = (
    "example",
    "webhook-without-token",
    "schedule-without-sa",
    "self-approval",
    "inventory",
)
DEFINITIONS = "/opt/flow-smoke/smoke"
EXAMPLE = "smoke-example"
API = "/api/v1"
WAIT_S = 90.0
POLL_S = 2.0
COUNTED = ("persons", "workflows", "connections")
_CODE = re.compile(r"^[A-Z][A-Z0-9-]{2,63}$")
_DONE = {"succeeded"}
_ENDED = {"succeeded", "failed", "cancelled", "halted"}
# Fixed details of an id the API does not give as it defines it: run,
# release and the status of a decision are integers (FLOW-095).
BAD_RUN_ID = "Webhook 201: Lauf-Kennung / run id"
BAD_RELEASE_ID = "Freigabe / release: Kennung / id"
# Refusals of A's decision on A's own level-H version: the own work while four
# eyes are on, no designation as data owner while they are off (ADR 0205).
_OWN_REFUSALS = frozenset({"FLOW-ACCESS-OWN-WORK", "FLOW-RELEASE-NOT-DESIGNATED"})
BAD_DECISION = "Entscheidung / decision: Status"
# The flag of a decision of a person who caused the run, made while four eyes
# are off (ADR 0205); the detail of the checkpoint names it in this case.
SELF_APPROVAL_FLAG = "selbstfreigabe"


GRANT_PAGE = "/delegation"
# The policies of the Referrer-Policy header (W3C Referrer Policy); the last
# known token of the header counts, none at all is the default.
REFERRER_POLICIES = frozenset(
    {
        "no-referrer",
        "no-referrer-when-downgrade",
        "same-origin",
        "origin",
        "strict-origin",
        "origin-when-cross-origin",
        "strict-origin-when-cross-origin",
        "unsafe-url",
    }
)
DEFAULT_REFERRER_POLICY = "strict-origin-when-cross-origin"
_DOWNGRADE_NULL = frozenset(
    {"no-referrer-when-downgrade", "strict-origin", "strict-origin-when-cross-origin"}
)


def referrer_policy(header: str) -> str:
    """The policy of a ``Referrer-Policy`` header: its last known token."""
    found = [t.strip().lower() for t in header.split(",") if t.strip().lower() in REFERRER_POLICIES]
    return found[-1] if found else DEFAULT_REFERRER_POLICY


def _origin_of(url: str) -> str:
    parts = urllib.parse.urlsplit(url)
    return f"{parts.scheme}://{parts.netloc}".lower()


def form_origin(policy: str, page: str, action: str) -> str:
    """The ``Origin`` a browser sends with the POST of a form of ``page`` to
    ``action`` under the page's ``Referrer-Policy`` (Fetch, "serializing a
    request origin"): ``null`` where the policy withholds it."""
    named = referrer_policy(policy)
    origin = _origin_of(page)
    if named == "no-referrer":
        return "null"
    if named in _DOWNGRADE_NULL and page.startswith("https:") and not action.startswith("https:"):
        return "null"
    if named == "same-origin" and _origin_of(action) != origin:
        return "null"
    return origin


def grant_form(body: str) -> tuple[str, list[tuple[str, str]]] | None:
    """Action and fields of the grant page's form as a click on "Vollmacht
    erteilen" sends them: the hidden fields and the button ``action=grant``."""
    parser = Forms()
    parser.feed(body)
    for form in parser.forms:
        buttons = [(n, v) for k, n, v in form.fields if k == "submit" and n == "action"]
        if ("action", "grant") in buttons:
            hidden = [(n, v) for k, n, v in form.fields if k == "hidden" and n]
            return form.action, [*hidden, ("action", "grant")]
    return None


class StepError(Exception):
    """A step of a checkpoint did not give what it must; ``detail`` names it."""

    def __init__(self, detail: str) -> None:
        super().__init__(detail)
        self.detail = detail


class Person(Protocol):
    """A signed-in check person, as the checkpoints use it."""

    user: str

    def api(self, method: str, path: str, body: Any = None) -> tuple[int, Any]: ...

    def delegate(self) -> None: ...

    def decide(self, task: int, outcome: str, digest: str) -> tuple[int, Any]: ...


def _self_approved(status: int, answer: Any) -> bool:
    """A's decision on A's own run was accepted as a self-approval: four eyes
    are off (ADR 0205)."""
    return (
        status == 200  # noqa: PLR2004
        and isinstance(answer, dict)
        and answer.get("decided") is True
        and answer.get(SELF_APPROVAL_FLAG) is True
    )


def _code(answer: Any) -> str:
    """The error code of an answer, or a dash: never more of the body."""
    found = answer.get("code") if isinstance(answer, dict) else None
    return found if isinstance(found, str) and _CODE.fullmatch(found) else "-"


def _id(value: Any) -> int | None:
    """An id as the API gives it: a positive integer, never text, a boolean
    or a number with a fraction; ``None`` for anything else."""
    return value if type(value) is int and value > 0 else None


def decision_result(result: Any) -> tuple[int, Any]:
    """Status and body of a decision as ``GET /auth/decision/<id>`` gives
    them; a status that is not an integer is not an answer."""
    status = result.get("status") if isinstance(result, dict) else None
    if type(status) is not int:
        raise StepError(BAD_DECISION)
    return status, result.get("body")


@dataclass
class Session:
    """One check person signed in at the console; the API through its session."""

    console: str
    browser: Browser
    user: str
    password: str
    csrf: str = ""

    def start(self) -> None:
        sign_in(self.console, self.browser, self.user, self.password)
        status, answer = self._json("GET", "/auth/session")
        # The session is the check person's own: the console names its
        # account (``user``); ``name`` is the display name of the account.
        if status != 200 or not isinstance(answer, dict):  # noqa: PLR2004
            raise StepError(f"{self.user}: Sitzung / session {status}")
        if answer.get("user") != self.user:
            raise StepError(f"{self.user}: Sitzung / session user")
        csrf = answer.get("csrf")
        if not isinstance(csrf, str) or not csrf:
            raise StepError(f"{self.user}: Sitzung / session csrf")
        self.csrf = csrf

    def _json(self, method: str, path: str, body: Any = None) -> tuple[int, Any]:
        headers = {"Accept": "application/json", "Origin": self.console}
        data = None
        if method != "GET":
            headers |= {"X-Flow-CSRF": self.csrf, "Idempotency-Key": str(uuid.uuid4())}
            data = json.dumps({} if body is None else body).encode()
            headers["Content-Type"] = "application/json"
        status, _, text = self.browser.send(method, self.console + path, data, headers)
        try:
            return status, json.loads(text) if text else None
        except ValueError:
            return status, None

    def api(self, method: str, path: str, body: Any = None) -> tuple[int, Any]:
        return self._json(method, API + path, body)

    def delegate(self) -> None:
        """The delegation ``flow.run`` at the grant page: a fresh sign-in
        (``prompt=login``) with the password, once.

        The page is read and its form posted with the headers a browser
        sends for it: ``Origin`` as the page's ``Referrer-Policy`` lets a
        browser send it (``null`` under ``no-referrer``), never set by hand
        (FLOW-107)."""
        page = self.console + GRANT_PAGE
        status, _, body, answer = self.browser.exchange("GET", page)
        card = grant_form(body) if status == 200 else None  # noqa: PLR2004
        if card is None:
            raise StepError(f"{self.user}: Vollmacht / delegation {status}")
        action, fields = card
        policy = ", ".join(answer.get_all("Referrer-Policy") or [])
        target = urllib.parse.urljoin(page, action)
        origin = form_origin(policy, page, target)
        site = "same-origin" if _origin_of(target) == _origin_of(page) else "cross-site"
        headers = {
            "Content-Type": "application/x-www-form-urlencoded",
            "Origin": origin,
            "Sec-Fetch-Site": site,
        }
        form = urllib.parse.urlencode(fields).encode()
        status, location, _ = self.browser.send("POST", target, form, headers)
        if status not in (302, 303):
            named = referrer_policy(policy)
            said = f" ({named})" if origin == "null" else ""
            raise StepError(f"{self.user}: Vollmacht / delegation {status}{said}")
        callback = self.console + "/auth/delegation/callback"
        location = through_issuer(self.browser, location, callback, self.user, self.password)
        status, _, page = self.browser.request(location)
        if status != 200 or 'role="status"' not in page:  # noqa: PLR2004
            raise StepError(f"{self.user}: Vollmacht / delegation {status}")

    def decide(self, task: int, outcome: str, digest: str) -> tuple[int, Any]:
        """A decision of an approval step as the console page makes it: kept
        by the console, a token with the decision scope, the answer read once."""
        body = {"task": task, "outcome": outcome, "parameter_hash": digest}
        status, answer = self._json("POST", "/auth/decision", body)
        redirect = answer.get("redirect") if isinstance(answer, dict) else None
        if status != 200 or not isinstance(redirect, str):  # noqa: PLR2004
            return status, answer
        callback = self.console + "/auth/callback"
        location = through_issuer(self.browser, redirect, callback, self.user, self.password)
        status, back, _ = self.browser.request(location)
        rid = urllib.parse.parse_qs(urllib.parse.urlsplit(back).query).get("decision", [""])[0]
        if status not in (302, 303) or not re.fullmatch(r"[A-Za-z0-9_-]{8,64}", rid):
            raise StepError(f"{self.user}: Entscheidung / decision {status}")
        status, result = self._json("GET", f"/auth/decision/{rid}")
        if status != 200 or not isinstance(result, dict):  # noqa: PLR2004
            raise StepError(f"{self.user}: Entscheidung / decision {status}")
        return decision_result(result)


@dataclass
class Smoke:
    """The checkpoints over three signed-in check persons."""

    a: Person
    b: Person
    c: Person
    anonymous: Callable[[str, str, Any], int]
    definitions: dict[str, str]
    sleep: Callable[[float], None] = time.sleep
    clock: Callable[[], float] = time.monotonic
    results: dict[str, tuple[str, str]] = field(default_factory=dict)
    own_task: tuple[int, Any] | None = None

    # -- steps ----------------------------------------------------------------------

    def _counts(self) -> dict[str, int]:
        status, answer = self.a.api("GET", "/inventory/counts")
        if status != 200 or not isinstance(answer, dict):  # noqa: PLR2004
            raise StepError(f"Zählung / counts {status} {_code(answer)}")
        counts = {k: answer.get(k) for k in COUNTED}
        if not all(type(v) is int for v in counts.values()):
            raise StepError("Zählung / counts")
        return counts  # type: ignore[return-value]

    def _submit(self, person: Person, name: str) -> tuple[int, Any]:
        return person.api("POST", "/releases", {"definition": self.definitions[name]})

    def _decision(self, person: Person, release: int, slot: str, decision: str) -> tuple[int, Any]:
        body = {"slot": slot, "decision": decision}
        if decision == "reject":
            body["reason"] = "Rauchtest / smoke test"
        return person.api("POST", f"/releases/{release}/decision", body)

    def _open_release(self) -> dict[str, Any] | None:
        """The newest release of the example that is not decided to the end."""
        status, answer = self.a.api("GET", f"/releases?workflow={EXAMPLE}")
        if status != 200 or not isinstance(answer, dict):  # noqa: PLR2004
            raise StepError(f"Freigaben / releases {status} {_code(answer)}")
        for release in answer.get("releases") or []:
            if isinstance(release, dict) and release.get("workflow") == EXAMPLE:
                return release if release.get("state") in ("submitted", "approved") else None
        return None

    def _example_active(self) -> None:
        """Submitted by A, approved by B (reviewer) and C (data owner),
        activated by A; a release a crashed smoke left open is carried on; an
        active example of the same digest needs nothing (409 NOT-NEEDED)."""
        release = self._open_release()
        if release is None:
            status, answer = self._submit(self.a, "example")
            if status == 409 and _code(answer) == "FLOW-RELEASE-NOT-NEEDED":  # noqa: PLR2004
                return
            if status != 201 or not isinstance(answer, dict):  # noqa: PLR2004
                raise StepError(f"Einreichen / submit {status} {_code(answer)}")
            release = answer
        rid = _id(release.get("id"))
        if rid is None:
            raise StepError(BAD_RELEASE_ID)
        if release.get("state") == "submitted":
            for person, slot in ((self.b, "reviewer"), (self.c, "data_owner")):
                status, answer = self._decision(person, rid, slot, "approve")
                if status != 200 and _code(answer) != "FLOW-RELEASE-SLOT-TAKEN":  # noqa: PLR2004
                    raise StepError(f"{slot} {person.user}: {status} {_code(answer)}")
        status, answer = self.a.api("POST", f"/releases/{rid}/activate", {})
        if status != 201:  # noqa: PLR2004
            raise StepError(f"Aktivieren / activate {status} {_code(answer)}")

    def _wait(self, what: str, found: Callable[[], Any]) -> Any:
        ends = self.clock() + WAIT_S
        while True:
            value = found()
            if value is not None:
                return value
            if self.clock() >= ends:
                raise StepError(f"{what}: Zeit abgelaufen / timed out")
            self.sleep(POLL_S)

    def _task_of(self, run_id: int) -> int | None:
        status, answer = self.b.api("GET", "/me/tasks")
        if status != 200 or not isinstance(answer, dict):  # noqa: PLR2004
            raise StepError(f"Aufgaben / tasks {status} {_code(answer)}")
        for item in answer.get("tasks") or []:
            ref = item.get("ref") if isinstance(item, dict) else None
            if isinstance(ref, dict) and _id(ref.get("run_id")) == run_id:
                task = _id(ref.get("task"))
                if task is not None:
                    return task
        return None

    def _state_of(self, run_id: int) -> str | None:
        # An integer checked by _id: nothing else goes into the address.
        status, answer = self.a.api("GET", f"/runs/{run_id}")
        if status != 200 or not isinstance(answer, dict):  # noqa: PLR2004
            raise StepError(f"Lauf / run {status} {_code(answer)}")
        state = answer.get("state")
        return str(state) if state in _ENDED else None

    def example(self) -> str:
        self._example_active()
        self.a.delegate()
        status, answer = self.a.api("POST", f"/webhooks/{EXAMPLE}", {"input": {}})
        if status != 201 or not isinstance(answer, dict):  # noqa: PLR2004
            raise StepError(f"Webhook {status} {_code(answer)}")
        run_id = _id(answer.get("run_id"))
        if run_id is None:
            raise StepError(BAD_RUN_ID)
        task = self._wait("Freigabeaufgabe / approval task", lambda: self._task_of(run_id))
        status, shown = self.b.api("GET", f"/approvals/{task}")
        digest = shown.get("parameter_hash") if isinstance(shown, dict) else None
        if status != 200 or not isinstance(digest, str):  # noqa: PLR2004
            raise StepError(f"Freigabeaufgabe / approval task {status} {_code(shown)}")
        # A on the task of A's own run first (checkpoint self-approval):
        # refused while four eyes are on, then B decides; while they are off
        # A's vote decides it (ADR 0205).
        self.own_task = self.a.decide(task, "approved", digest)
        if not _self_approved(*self.own_task):
            status, answer = self.b.decide(task, "approved", digest)
            if status != 200 or not (isinstance(answer, dict) and answer.get("decided") is True):  # noqa: PLR2004
                raise StepError(f"Entscheidung / decision {self.b.user}: {status} {_code(answer)}")
        state = self._wait("Abschluss / completion", lambda: self._state_of(run_id))
        if state not in _DONE:
            raise StepError(f"Lauf / run {state}")
        return f"run {run_id}"

    def webhook_without_token(self) -> str:
        status = self.anonymous("POST", f"{API}/webhooks/{EXAMPLE}", {"input": {}})
        if status != 401:  # noqa: PLR2004
            raise StepError(f"Status {status}")
        return "401"

    def schedule_without_sa(self) -> str:
        status, answer = self._submit(self.a, "schedule")
        issues = answer.get("issues") if isinstance(answer, dict) else None
        codes = {_code(i) for i in issues or []}
        if status != 422 or "FLOW-SCHEDULE-NO-SA" not in codes:  # noqa: PLR2004
            raise StepError(f"{status} {_code(answer)}")
        return "FLOW-SCHEDULE-NO-SA"

    def self_approval(self) -> str:
        status, answer = self._submit(self.a, "self-approval")
        if status != 201 or not isinstance(answer, dict):  # noqa: PLR2004
            raise StepError(f"Einreichen / submit {status} {_code(answer)}")
        rid = _id(answer.get("id"))
        if rid is None:
            raise StepError(BAD_RELEASE_ID)
        status, own = self._decision(self.a, rid, "data_owner", "approve")
        status_b, rejected = self._decision(self.b, rid, "reviewer", "reject")
        # Four eyes on: the own work; off: A holds no designation (ADR 0205).
        if status != 403 or _code(own) not in _OWN_REFUSALS:  # noqa: PLR2004
            raise StepError(f"Freigabe / release {status} {_code(own)}")
        if status_b != 200:  # noqa: PLR2004
            raise StepError(f"{self.b.user}: {status_b} {_code(rejected)}")
        if self.own_task is None:
            raise StepError("Freigabeaufgabe / approval task")
        status, answer = self.own_task
        if _self_approved(status, answer):
            return f"{_code(own)}, {SELF_APPROVAL_FLAG}"
        if status != 403 or _code(answer) != "FLOW-APPROVAL-SELF":  # noqa: PLR2004
            raise StepError(f"Freigabeaufgabe / approval task {status} {_code(answer)}")
        return f"{_code(own)}, FLOW-APPROVAL-SELF"

    # -- the list ---------------------------------------------------------------------

    def _check(self, name: str, step: Callable[[], str], needs: tuple[str, ...] = ()) -> None:
        missing = [n for n in needs if self.results.get(n, ("", ""))[0] != "passed"]
        if missing:
            self.results[name] = ("skipped", ", ".join(missing))
            return
        try:
            self.results[name] = ("passed", step())
        except StepError as error:
            self.results[name] = ("failed", error.detail)
        except SignInError as error:
            self.results[name] = ("failed", f"Anmeldung / sign-in: {error.said}")
        except (KeyError, TypeError, ValueError, OSError):
            # An answer of an unexpected shape or a broken connection: named
            # by its kind only, never by its content.
            self.results[name] = ("failed", "unerwartete Antwort / unexpected answer")

    def run(self) -> dict[str, tuple[str, str]]:
        before: dict[str, int] | None = None
        counted = ""
        try:
            before = self._counts()
        except StepError as error:
            counted = error.detail
        self._check("example", self.example)
        self._check("webhook-without-token", self.webhook_without_token)
        self._check("schedule-without-sa", self.schedule_without_sa)
        if self.results["example"][0] == "passed" or self.own_task is not None:
            self._check("self-approval", self.self_approval)
        else:
            self.results["self-approval"] = ("skipped", "example")
        if before is None:
            self.results["inventory"] = ("failed", counted)
            return self.results
        try:
            after = self._counts()
        except StepError as error:
            self.results["inventory"] = ("failed", error.detail)
            return self.results
        shown = ", ".join(f"{k} {before[k]}→{after[k]}" for k in COUNTED)
        self.results["inventory"] = ("passed" if before == after else "failed", shown)
        return self.results


def _anonymous(browser: Browser, console: str) -> Callable[[str, str, Any], int]:
    def call(method: str, path: str, body: Any) -> int:
        data = json.dumps(body).encode()
        headers = {"Content-Type": "application/json", "Accept": "application/json"}
        status, _, _ = browser.send(method, console + path, data, headers)
        return status

    return call


def _arguments(argv: list[str]) -> tuple[str, dict[str, str], list[str], Path]:
    console, via, trust, definitions = "", "", [], DEFINITIONS
    routes: dict[str, str] = {}
    words = list(argv)
    flags = ("--console", "--via", "--via-issuer", "--trust", "--definitions")
    while words:
        flag = words.pop(0)
        if flag not in flags or not words:
            raise SignInError(EX_USAGE, "usage")
        value = words.pop(0)
        if flag == "--console":
            console = value
        elif flag == "--via":
            via = value
        elif flag == "--via-issuer":
            public, inner = issuer_route(value)
            routes[public] = inner
        elif flag == "--trust":
            trust.append(value)
        else:
            definitions = value
    if not _ORIGIN.match(console) or (via and not _ORIGIN.match(via)) or len(trust) > 2:  # noqa: PLR2004
        raise SignInError(EX_USAGE, "usage")
    if console in routes:
        raise SignInError(EX_USAGE, "usage")
    return console, routes | ({console: via} if via else {}), trust, Path(definitions)


def _persons(text: str) -> list[tuple[str, str]]:
    lines = text.split("\n")
    if len(lines) < 6 or any(lines[6:]):  # noqa: PLR2004
        raise SignInError(EX_USAGE, "usage")
    pairs = [(lines[i], lines[i + 1]) for i in (0, 2, 4)]
    for user, password in pairs:
        if not (
            _USER.match(user) and 1 <= len(password) <= _MAX_PASSWORD and password.isprintable()
        ):
            raise SignInError(EX_USAGE, "usage")
    if len({u for u, _ in pairs}) != 3:  # noqa: PLR2004
        raise SignInError(EX_USAGE, "usage")
    return pairs


def _definitions(directory: Path) -> dict[str, str]:
    return {
        name: (directory / f"{name}.yaml").read_text("utf-8")
        for name in ("example", "schedule", "self-approval")
    }


def _print(results: dict[str, tuple[str, str]]) -> None:
    for name in CHECKPOINTS:
        result, detail = results.get(name, ("skipped", ""))
        shown = " ".join(detail.split())[:300]
        print(f"{name}\t{result}\t{shown}")


def checkpoints(
    context: ssl.SSLContext,
    console: str,
    via: dict[str, str],
    persons: list[tuple[str, str]],
    definitions: dict[str, str],
) -> dict[str, tuple[str, str]]:
    """Signs A, B and C in and runs the checkpoints: result and detail per
    checkpoint, as :func:`main` prints them. The smoke action of the add-on
    bundle calls it in its own process."""
    sessions = [Session(console, Browser(context, via), u, p) for u, p in persons]
    try:
        for session in sessions:
            session.start()
    except (StepError, SignInError) as error:
        detail = (
            error.detail if isinstance(error, StepError) else f"Anmeldung / sign-in: {error.said}"
        )
        skipped = {n: ("skipped", "sign-in") for n in CHECKPOINTS[1:]}
        return {"example": ("failed", detail)} | skipped
    first, second, third = sessions
    smoke = Smoke(
        first,
        second,
        third,
        anonymous=_anonymous(Browser(context, via), console),
        definitions=definitions,
    )
    try:
        return smoke.run()
    except (OSError, ValueError, ssl.SSLError):
        return smoke.results


def read_definitions(directory: Path) -> dict[str, str]:
    """The workflows of the check folder the checkpoints submit."""
    return _definitions(directory)


def main(argv: list[str]) -> int:
    try:
        console, via, trust, directory = _arguments(argv)
        persons = _persons(sys.stdin.read(4096))
        definitions = _definitions(directory)
    except (SignInError, OSError, UnicodeDecodeError):
        print("usage", file=sys.stderr)
        return EX_USAGE
    context = ssl.create_default_context()
    try:
        for path in trust:
            context.load_verify_locations(cafile=path)
    except (OSError, ssl.SSLError):
        return EX_USAGE
    results = checkpoints(context, console, via, persons, definitions)
    _print(results)
    return (
        EX_OK
        if all(r == "passed" for r, _ in results.values()) and len(results) == len(CHECKPOINTS)
        else EX_FAILED
    )


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
