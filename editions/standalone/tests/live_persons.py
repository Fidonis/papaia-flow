"""Live check of ``flowctl persons`` on a way a installation (FLO-17, FLO-01-A3).

Not collected by pytest: it needs a running installation. It runs in flow-api
next to the sign-in helper of the smoke test::

    docker compose -p <project> exec -T flow-api python3 - < live_persons.py

and reads one JSON object on standard input:

* ``console`` (the public origin), ``via`` (the edge by its inner name) and
  ``trust`` (CA files);
* ``user``, ``password`` and ``new_password``: a person signs in at the
  console with the code flow and PKCE ``S256``; a first password is changed
  on the page of the identity provider that asks for it;
* or ``cookie``: an earlier session of the console is used instead;
* ``calls``: requests through the console after the sign-in (method, path,
  JSON body, optional ``fields``: top-level fields of the answer to return
  in full, optional ``lang``: ``de`` asks for German texts), writes with the
  synchronizer token and the console's origin.

It prints one JSON object: the result of the sign-in (``signed-in``,
``refused`` or ``failed``), the answer of ``/auth/session`` (status, roles,
whether the page says "kein Zugang"), the status of the start page, the
status and a short body of every call, and the session cookie for a later
call, and the steps the identity provider asked for after the password
(``asked``: the name of each required action, from the fixed list of the
sign-in helper, and the fields of each page). No password is printed.
"""

from __future__ import annotations

import json
import ssl
import sys
import urllib.parse
import uuid
from typing import Any

sys.path.insert(0, "/opt/flow-smoke")
import sign_in as helper  # noqa: E402 - the helper of the smoke test in flow-api

REDIRECTS = (302, 303)
COOKIE = "__Host-flow_session"
OK = 200


def _form_with(body: str, field: str) -> helper.Form | None:
    parser = helper.Forms()
    parser.feed(body)
    return next((f for f in parser.forms if any(n == field for _, n, _ in f.fields)), None)


def _all_forms(body: str) -> list[helper.Form]:
    parser = helper.Forms()
    parser.feed(body)
    return parser.forms


def _hidden(form: helper.Form) -> dict[str, str]:
    return {name: value for kind, name, value in form.fields if kind == "hidden" and name}


ASKED: list[dict[str, Any]] = []


def _note_step(location: str, body: str) -> None:
    """One step the issuer asked for after the password: the required action
    it names and the fields its page asks."""
    fields = sorted({n for f in _all_forms(body) for k, n, _ in f.fields if k != "hidden" and n})
    # The page names the step it asks for; the address may still name the
    # step before it (the issuer answers a posted step with the next page).
    named = helper._page_action(location, body) or helper._named_action(location)
    ASKED.append({"action": named, "fields": fields})


def sign_in(console: str, browser: helper.Browser, user: str, password: str, new: str) -> str:
    """Code flow with PKCE S256 through the issuer's pages; a required new
    password is set. ``signed-in``, ``refused`` or ``failed``."""
    status, location, _ = browser.request(f"{console}/auth/login")
    query = urllib.parse.parse_qs(urllib.parse.urlsplit(location).query)
    if status not in REDIRECTS or query.get("code_challenge_method") != ["S256"]:
        return "failed"
    callback = f"{console}/auth/callback"
    body = ""
    for _ in range(10):
        status, following, body = browser.request(location)
        if status not in REDIRECTS:
            break
        location = following
    form = _form_with(body, "password")
    if form is None:
        return "failed"
    action = urllib.parse.urljoin(location, form.action)
    fields = _hidden(form) | {"username": user, "password": password}
    status, location, body = browser.request(action, fields)
    for _ in range(4):
        # Required actions of a first sign-in: a new password, the profile.
        if status in REDIRECTS and "/login-actions/" in location:
            action = location
            status, location, body = browser.request(location)
            continue
        if status != OK:
            break
        _note_step(action, body)
        update = _form_with(body, "password-new")
        profile = _form_with(body, "firstName")
        if update is not None and new:
            action = urllib.parse.urljoin(action, update.action)
            fields = _hidden(update) | {"password-new": new, "password-confirm": new}
        elif profile is not None:
            action = urllib.parse.urljoin(action, profile.action)
            fields = _hidden(profile) | {
                "email": f"{user}@example.test",
                "firstName": user.title(),
                "lastName": "Test",
            }
        else:
            fields_seen = [sorted(n for _, n, _ in f.fields) for f in _all_forms(body)]
            return f"refused: {status} forms {fields_seen}"
        status, location, body = browser.request(action, fields)
    if status not in REDIRECTS or not location.startswith(callback + "?"):
        seen = [sorted(n for _, n, _ in f.fields) for f in _all_forms(body)]
        return f"refused at end: {status} {location[:80]} forms {seen}"
    status, _, _ = browser.request(location)
    return "signed-in" if browser.cookies.get(console, {}).get(COOKIE) else "failed"


def decide(
    browser: helper.Browser, console: str, csrf: str, item: dict[str, Any]
) -> dict[str, Any]:
    """A decision as the console's page makes it: ``POST /auth/decision``,
    then the browser goes once more to the identity provider for the
    decision scope and back, and the page reads the answer of flow-api once
    (``GET /auth/decision/<id>``)."""
    headers = {
        "Accept": "application/json",
        "Content-Type": "application/json",
        "X-Flow-CSRF": csrf,
        "Origin": console,
        "Idempotency-Key": uuid.uuid4().hex,
    }
    data = json.dumps(item.get("body", {})).encode()
    status, _, body = browser.send("POST", console + "/auth/decision", data, headers)
    out: dict[str, Any] = {"path": "/auth/decision", "status": status, "body": body[:400]}
    try:
        url = str(json.loads(body).get("redirect", ""))
    except (ValueError, AttributeError):
        url = ""
    for _ in range(8):
        if not url:
            return out
        status, location, page = browser.request(url)
        if status not in REDIRECTS:
            out |= {"status": status, "body": f"stopped at {urllib.parse.urlsplit(url).path}"}
            return out
        url = urllib.parse.urljoin(url, location)
        if url.startswith(console + "/tasks/approvals/"):
            break
    found = urllib.parse.parse_qs(urllib.parse.urlsplit(url).query).get("decision", [""])[0]
    status, _, body = browser.send(
        "GET", f"{console}/auth/decision/{found}", None, {"Accept": "application/json"}
    )
    return {"path": "/auth/decision", "status": status, "body": body[:400]}


def call(browser: helper.Browser, console: str, csrf: str, item: dict[str, Any]) -> dict[str, Any]:
    if item.get("decide"):
        return decide(browser, console, csrf, item)
    method = item["method"]
    headers = {"Accept": "application/json"}
    if item.get("lang") == "de":
        headers["Accept-Language"] = "de"
    data = None
    if method != "GET":
        headers |= {
            "Content-Type": "application/json",
            "X-Flow-CSRF": csrf,
            "Origin": console,
            "Idempotency-Key": uuid.uuid4().hex,
        }
        data = json.dumps(item.get("body", {})).encode()
    status, _, body = browser.send(method, console + item["path"], data, headers)
    out: dict[str, Any] = {"path": item["path"], "status": status, "body": body[:400]}
    if item.get("fields"):
        # Named top-level fields of a JSON answer, which the short body may cut off.
        try:
            answer = json.loads(body)
        except ValueError:
            answer = {}
        if isinstance(answer, dict):
            out["fields"] = {k: answer.get(k) for k in item["fields"] if isinstance(k, str)}
    return out


def main() -> int:
    given = json.loads(sys.stdin.read(1 << 16))
    console = given["console"]
    context = ssl.create_default_context()
    for path in given.get("trust", []):
        context.load_verify_locations(cafile=path)
    browser = helper.Browser(context, {console: given["via"]})
    out: dict[str, Any] = {}
    if "cookie" in given:
        browser.cookies[console] = {COOKIE: given["cookie"]}
        out["result"] = "cookie"
    else:
        out["result"] = sign_in(
            console, browser, given["user"], given["password"], given.get("new_password", "")
        )
    status, _, body = browser.send(
        "GET", f"{console}/auth/session", None, {"Accept": "application/json"}
    )
    session: dict[str, Any] = {"status": status}
    try:
        answer = json.loads(body)
    except ValueError:
        answer = {}
    session["roles"] = answer.get("roles")
    session["detail"] = answer.get("detail") or answer.get("title")
    out["session"] = session
    start, _, page = browser.send("GET", f"{console}/", None, {"Accept": "text/html"})
    out["start_page"] = {"status": start, "kein_zugang": "Kein Zugang" in page}
    csrf = str(answer.get("csrf", ""))
    out["calls"] = [call(browser, console, csrf, item) for item in given.get("calls", [])]
    out["cookie"] = browser.cookies.get(console, {}).get(COOKIE, "")
    out["asked"] = ASKED
    print(json.dumps(out))
    return 0


if __name__ == "__main__":
    sys.exit(main())
