"""Plain words for ``flow login``, ``flow provider ...`` and ``flow link ...``
(ADR 0233): what an administrator reads who sets up an add-on and does not
know Flow's terms. German and English; the JSON of the API stays for programs.

Names, titles and reasons come from add-ons and persons. They are printed
without control characters, so no text can hide a line or draw one of its own.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from papaia_flow_services.login import DeviceCode

_TEXTS: dict[str, tuple[str, str]] = {
    "login.open": (
        "1. Öffnen Sie diese Adresse in einem Browser, auch auf einem anderen Gerät:",
        "1. Open this address in a browser, also on another device:",
    ),
    "login.code": (
        "2. Geben Sie dort diesen Code ein und melden Sie sich mit Ihrem Konto an:",
        "2. Enter this code there and sign in with your account:",
    ),
    "login.only": (
        "Bestätigen Sie nur einen Code, den Sie selbst angefordert haben. Er gilt {minutes}"
        " Minuten.",
        "Confirm only a code you asked for yourself. It is valid for {minutes} minutes.",
    ),
    "login.wait": (
        "Warte auf Ihre Bestätigung. Abbrechen mit Strg+C.",
        "Waiting for your confirmation. Stop with Ctrl+C.",
    ),
    "login.done": (
        "Angemeldet als {name}. Melden Sie sich mit „flow logout“ ab, wenn Sie fertig sind.",
        'Signed in as {name}. Sign out with "flow logout" when you are done.',
    ),
    "login.stopped": ("Anmeldung abgebrochen.", "Sign-in stopped."),
    "login.DeniedError": (
        "Die Anmeldung wurde im Browser abgelehnt.",
        "The sign-in was refused in the browser.",
    ),
    "login.ExpiredError": (
        "Der Code ist abgelaufen. Rufen Sie „flow login“ noch einmal auf.",
        'The code has expired. Run "flow login" again.',
    ),
    "login.NoAccessError": (
        "Die Anmeldung gelang, gilt aber nicht für papaia Flow: Dem Client flow-cli fehlt der Scope"
        " aud-flow. Ihn legt der Kern ab 1.16.2 an. Aktualisieren Sie den Kern und starten Sie ihn"
        " neu.",
        "You signed in, but not for papaia Flow: the client flow-cli lacks the scope aud-flow. The"
        " core creates it from 1.16.2 on. Update the core and start it again.",
    ),
    "login.NotSignedInError": (
        "Sie sind nicht angemeldet. Rufen Sie zuerst „flow login“ auf.",
        'not signed in: run "flow login" first',
    ),
    "login.SessionEndedError": (
        "Ihre Anmeldung ist abgelaufen. Rufen Sie „flow login“ noch einmal auf.",
        'session expired: run "flow login" again',
    ),
    "acting": ("Angemeldet als {name}.", "Signed in as {name}."),
    "login.replaced": (
        "Hier war {name} angemeldet. Diese Anmeldung ist jetzt ersetzt.",
        "{name} was signed in here. That sign-in is replaced now.",
    ),
    "logout.kept": (
        "Der Anmeldedienst hat das Abmelden nicht bestätigt. Hier ist die Anmeldung gelöscht,"
        " dort endet sie erst mit ihrer Sitzung.",
        "The identity provider did not confirm the sign-out. The sign-in is deleted here; there"
        " it ends only with its session.",
    ),
    "logout": ("Abgemeldet.", "signed out"),
    "logout.none": ("Sie waren nicht angemeldet.", "not signed in"),
    "none.providers": ("Es ist kein Anbieter eingetragen.", "No provider is entered."),
    "none.links": (
        "Kein Add-on bietet papaia Flow eine Anbindung an.",
        "No add-on offers a link to Flow.",
    ),
    "provider": ("Anbieter {name}, Version {version}", "Provider {name}, version {version}"),
    "link": ("Anbindung {name}, Version {version}", "Link {name}, version {version}"),
    "state": ("Stand", "State"),
    "state.proposed": ("wartet auf Freigabe", "waits for approval"),
    "state.accepted": ("freigegeben", "approved"),
    "state.active": ("freigegeben", "approved"),
    "state.suspended": ("angehalten", "suspended"),
    "state.rejected": ("abgelehnt", "rejected"),
    "state.pending": (
        "freigegeben, eine Änderung wartet auf Freigabe",
        "approved, a change waits for approval",
    ),
    "state.asked": (
        "eine Person hat freigegeben, eine zweite fehlt",
        "one person approved, a second one is missing",
    ),
    "address": ("Adresse", "Address"),
    "entered": ("Eingetragen", "Entered"),
    "why": ("Begründung", "Reason"),
    "steps": ("Abläufe können damit", "With it workflows can"),
    "starts": ("Abläufe können starten bei", "Workflows can start on"),
    "nothing": ("nichts angeboten", "nothing offered"),
    "read": ("liest nur", "reads only"),
    "write": ("ändert Daten", "changes data"),
    "send": ("schickt etwas hinaus", "sends something out"),
    "unknown": ("Wirkung unbekannt", "effect unknown"),
    "class": ("Daten bis: {value}", "data up to: {value}"),
    "context": (
        "Der Anbieter erfährt bei jedem Aufruf, welcher Ablauf ihn ruft und in wessen Namen.",
        "With every call the provider learns which workflow calls it and on whose behalf.",
    ),
    "next.provider": (
        "Zum Freigeben:\n"
        '  flow provider approve {name} --reason "geprüft"\n'
        "Zum Ablehnen:\n"
        '  flow provider reject {name} --reason "Grund"\n'
        "Dazu braucht es die Rolle flow-reviewer. Bei eingeschaltetem Vier-Augen-Prinzip\n"
        "muss es eine andere Person sein als die, die den Anbieter eingetragen hat.",
        "To approve:\n"
        '  flow provider approve {name} --reason "checked"\n'
        "To reject:\n"
        '  flow provider reject {name} --reason "why"\n'
        "This takes the role flow-reviewer. With the four-eyes rule on it has to be\n"
        "another person than the one who entered the provider.",
    ),
    "next.link": (
        "Zum Freigeben:\n"
        '  flow link approve {name} --reason "geprüft" \\\n    --digest {digest}\n'
        "Dazu braucht es die Rolle flow-reviewer. Bei eingeschaltetem Vier-Augen-Prinzip\n"
        "müssen das zwei Personen tun, jede mit eigener Anmeldung.",
        "To approve:\n"
        '  flow link approve {name} --reason "checked" \\\n    --digest {digest}\n'
        "This takes the role flow-reviewer. With the four-eyes rule on two persons have\n"
        "to do it, each with their own sign-in.",
    ),
    "stop.link": (
        "Zum Anhalten genügt eine Person mit der Rolle flow-admin:\n"
        '  flow link suspend {name} --reason "Grund"',
        "To suspend it one person with the role flow-admin is enough:\n"
        '  flow link suspend {name} --reason "why"',
    ),
    "more.provider": (
        "Einzelheiten: flow provider show NAME",
        "Details: flow provider show NAME",
    ),
    "more.link": ("Einzelheiten: flow link show NAME", "Details: flow link show NAME"),
    "decided": ("{name}: {state}.", "{name}: {state}."),
    "bound": (
        "Recht {id} vergeben: {subject} ist {role} in {folder}, Umgebung {environment}.",
        "Right {id} given: {subject} is {role} in {folder}, environment {environment}.",
    ),
    "elsewhere": (
        "Achtung: Diese Installation läuft in der Umgebung {running}. Rechte der Umgebung"
        " {environment} wirken hier nicht.\nFür diese Installation: --environment {running}",
        "Warning: this installation runs in the environment {running}. Rights of the environment"
        " {environment} have no effect here.\nFor this installation: --environment {running}",
    ),
}
_CLASSES = {
    "public": ("öffentlich", "public"),
    "internal": ("intern", "internal"),
    "partner_contact": ("Kontaktdaten von Partnern", "contact data of partners"),
    "personal": ("personenbezogen", "personal"),
    "employee": ("Beschäftigtendaten", "employee data"),
    "confidential": ("vertraulich", "confidential"),
    "special": ("besondere Kategorien", "special categories"),
    "professional_secret": ("Berufsgeheimnis", "professional secret"),
}


def speaker(texts: Mapping[str, tuple[str, str]]) -> Callable[..., str]:
    """``say(lang, key, **values)`` over ``texts`` (German, English)."""

    def spoken(lang: str, key: str, **values: object) -> str:
        german, english = texts[key]
        return (german if lang == "de" else english).format(**values)

    return spoken


say = speaker(_TEXTS)


TEXT_MAX = 200


def printable(line: str) -> str:
    """``line`` without characters that steer a terminal or turn the reading
    direction."""
    return "".join(c if c.isprintable() else " " for c in line)


def clean(value: object) -> str:
    """Foreign text for one place in a line: printable, blanks collapsed so
    that it cannot push the rest of the line out of sight, and not too long."""
    text = " ".join(printable(str(value if value is not None else "-")).split())
    return text if len(text) <= TEXT_MAX else text[: TEXT_MAX - 1] + "…"


def _title(entry: Mapping[str, Any], lang: str) -> str:
    title = entry.get("title")
    if isinstance(title, Mapping):
        title = title.get(lang) or title.get("en") or title.get("de")
    return clean(title or entry.get("name"))


def _state(lang: str, state: object) -> str:
    key = f"state.{state}"
    return say(lang, key) if key in _TEXTS else clean(state)


def _line(lang: str, key: str, value: object) -> str:
    return f"  {say(lang, key)}: {clean(value)}\n"


def _entries(lang: str, key: str, entries: Iterable[Mapping[str, Any]]) -> str:
    out = []
    for entry in entries:
        effect = entry.get("effect")
        facts = [say(lang, str(effect))] if effect in _EFFECTS else []
        if not facts and key == "steps":
            facts = [say(lang, "unknown")]  # never silent about what a step may do
        if entry.get("data_class_max") in _CLASSES:
            named = _CLASSES[str(entry["data_class_max"])][lang != "de"]
            facts.append(say(lang, "class", value=named))
        if entry.get("state") in ("proposed", "requested"):
            facts.append(_state(lang, "proposed"))
        out.append(f"    - {_title(entry, lang)}" + (f" ({', '.join(facts)})" if facts else ""))
    return f"  {say(lang, key)}:\n" + "\n".join(out) + "\n" if out else ""


_EFFECTS = ("read", "write", "send")


def sign_in(code: DeviceCode, lang: str) -> str:
    return (
        f"{say(lang, 'login.open')}\n\n   {code.address}\n\n"
        f"{say(lang, 'login.code')}\n\n   {code.code}\n\n"
        f"{say(lang, 'login.only', minutes=code.minutes)}\n{say(lang, 'login.wait')}\n"
    )


def signed_in(name: str, lang: str) -> str:
    return "\n" + say(lang, "login.done", name=clean(name or None)) + "\n"


def providers(data: Any, lang: str) -> str:
    # What waits for a decision first, then by name.
    rows = sorted(data["providers"], key=lambda r: (r["state"] != "proposed", r["name"]))
    if not rows:
        return say(lang, "none.providers") + "\n"
    lines = [f"  {clean(r['name'])}: {_state(lang, r['state'])}" for r in rows]
    return "\n".join([*lines, "", say(lang, "more.provider")]) + "\n"


def provider(data: Any, lang: str) -> str:
    spec = data["manifest"].get("spec") or {}
    name = clean(data["name"])
    out = say(lang, "provider", name=name, version=clean(data.get("version"))) + "\n"
    out += _line(lang, "state", _state(lang, data["state"]))
    out += _line(lang, "address", data.get("endpoint"))
    entered = str(data.get("registered_at"))[:16].replace("T", " ")
    out += _line(lang, "entered", f"{entered} UTC")
    if data.get("decision"):
        out += _line(lang, "why", data["decision"].get("reason"))
    can = _entries(lang, "steps", spec.get("actions") or [])
    can += _entries(lang, "starts", spec.get("triggers") or [])
    out += can or f"  {say(lang, 'nothing')}\n"
    if spec.get("run_context") is True:
        out += f"  {say(lang, 'context')}\n"
    if data["state"] == "proposed":
        out += "\n" + say(lang, "next.provider", name=name) + "\n"
    return out


def provider_decided(data: Any, lang: str) -> str:
    shown = _state(lang, data["state"])
    return say(lang, "decided", name=clean(data["name"]), state=shown) + "\n"


def _link_state(data: Mapping[str, Any]) -> str:
    state, pending = str(data["state"]), data.get("pending")
    if data.get("release_requested_by") or data.get("awaiting") == "second_person":
        return "asked"
    if state == "proposed" and pending is False:
        return "rejected"  # decided, and nothing is in force
    return "pending" if state == "active" and pending else state


def links(data: Any, lang: str) -> str:
    rows = [r for r in data["links"] if not r.get("retired_at")]
    if not rows:
        return say(lang, "none.links") + "\n"
    lines = [f"  {clean(r['addon'])}: {_state(lang, _link_state(r))}" for r in rows]
    return "\n".join([*lines, "", say(lang, "more.link")]) + "\n"


def link(data: Any, lang: str) -> str:
    name = clean(data["addon"])
    out = say(lang, "link", name=name, version=clean(data.get("addon_version"))) + "\n"
    out += _line(lang, "state", _state(lang, _link_state(data)))
    reason = data.get("suspended_reason") if data["state"] == "suspended" else None
    if reason or data.get("decision_reason"):
        out += _line(lang, "why", reason or data["decision_reason"])
    declared = data.get("declaration") or {}
    can = _entries(lang, "steps", data.get("functions") or [])
    can += _entries(lang, "starts", declared.get("events") or [])
    out += can or f"  {say(lang, 'nothing')}\n"
    if data.get("decision_digest"):
        out += "\n" + say(lang, "next.link", name=name, digest=data["decision_digest"]) + "\n"
    if data["state"] == "active":
        out += "\n" + say(lang, "stop.link", name=name) + "\n"
    return out


def link_decided(data: Any, lang: str) -> str:
    state = _link_state(data)
    return say(lang, "decided", name=clean(data["addon"]), state=_state(lang, state)) + "\n"


def bound(data: Any, lang: str) -> str:
    named = {k: clean(data.get(k)) for k in ("id", "subject", "role", "folder", "environment")}
    return say(lang, "bound", **named) + "\n"


def elsewhere(data: Any, lang: str) -> str:
    """A warning when rights of another environment than the running one were
    given or listed: they have no effect in this installation."""
    if not isinstance(data, Mapping):
        return ""
    environment, running = data.get("environment"), data.get("running_environment")
    if not environment or not running or environment == running:
        return ""
    named = {"environment": clean(environment), "running": clean(running)}
    return say(lang, "elsewhere", **named) + "\n"
