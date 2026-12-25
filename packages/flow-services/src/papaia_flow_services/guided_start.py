"""Guided start and the template gallery of the console (FL-02, FLO-11).

Two ways lead a newcomer to a first draft without the editor:

* the **gallery** (``/templates``): at least five templates of everyday
  work. A template that needs a block this installation does not have (a
  standalone installation has no archive link, a language-model step needs
  a model gateway) is listed locked with the reason in plain words. A
  template that needs a connection names it by a placeholder; the author
  chooses one of the connections of the folder when taking it. The groups
  of a template are placeholders as well: the author says who decides and
  who is told, so that a draft can be submitted as it is;
* the **guided start** (``/start``): four questions (when it starts, what
  the form asks, who decides, who hears of the result) answered with fixed
  choices. "When something new arrives in <integration>" offers the event
  triggers of the add-on links in the person's catalogue; their required
  settings are asked with closed, typed fields of the trigger's schema.

Both only *write a definition*. The draft is stored by the same path as any
other draft (``POST /workflows`` with ``state: draft``): planned against
this installation, with the rights of the caller on the folder and on the
service account, and with its entry in the governance chain. Every answer
is checked here first with closed fields and bounded lengths; values become
YAML through the dumper, never through string templates.
"""

from __future__ import annotations

import copy
import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

from papaia_flow_definition.walk import iter_steps, iter_triggers
from papaia_flow_engine.run_identity import is_service_account

INVALID = "FLOW-API-INVALID-REQUEST"
SCHEDULE_NO_SA = "FLOW-SCHEDULE-NO-SA"
EVENT_NO_SA = "FLOW-EVENT-NO-SA"
NAME = re.compile(r"[a-z][a-z0-9-]{0,62}")
FOLDER = re.compile(r"[a-z][a-z0-9-]{0,62}(/[a-z][a-z0-9-]{0,62}){0,3}")
CONNECTION = re.compile(r"[a-z][a-z0-9-]{0,62}")
FIELD_KEY = re.compile(r"[a-z][a-z0-9_]{0,31}")
# A person id or a group/role name as the IdP writes it.
SUBJECT = re.compile(r"[A-Za-z0-9][A-Za-z0-9._@-]{0,127}")
TITLE_MAX = 120
LABEL_MAX = 80
FIELDS_MAX = 10
FIELD_TYPES = ("text", "date", "number")
TRIGGERS = ("form", "schedule", "event", "manual")
# A setting of an event trigger the guided start asks for: a plain value.
SETTING_MAX = 500
SCHEDULES: dict[str, str] = {
    "daily": "0 7 * * *",
    "weekly": "0 7 * * 1",
    "monthly": "0 7 1 * *",
}
APPROVERS = ("none", "person", "group")
RECIPIENTS = ("person", "group")
_START_FIELDS = frozenset({"name", "folder", "title", "service_account"})
_TEMPLATE_FIELDS = _START_FIELDS | {"connections", "who"}
_GUIDED_FIELDS = frozenset({"trigger", "fields", "schedule", "event", "approver", "result"})


class StartError(Exception):
    """A refused answer; ``code`` is a code of the catalogue."""

    def __init__(self, code: str, detail: str = "") -> None:
        super().__init__(f"{code}: {detail}" if detail else code)
        self.code = code
        self.detail = detail


@dataclass(frozen=True)
class GalleryTemplate:
    ident: str
    title: tuple[str, str]  # German, English
    description: tuple[str, str]
    # Titles of the blocks that do not come with Flow, for the reason of a
    # lock while this installation does not have them.
    blocks: Mapping[str, tuple[str, str]]
    definition: Mapping[str, Any]
    # Placeholder of a connection -> its provider and titles (German, English).
    connections: Mapping[str, tuple[str, tuple[str, str]]]
    # Placeholder group -> the question who takes its place (German, English).
    who: Mapping[str, tuple[str, str]]
    # Identity mode: ``caller`` starts as the person, service blocks and
    # everything that waits run under the service account.
    mode: str


TEMPLATES = Path(__file__).parent / "templates"


def _template(path: Path) -> GalleryTemplate:
    data: dict[str, Any] = yaml.safe_load(path.read_text("utf-8"))
    about = data.pop("gallery")
    return GalleryTemplate(
        ident=path.stem.split("-", 1)[1],
        title=(about["title"]["de"], about["title"]["en"]),
        description=(about["description"]["de"], about["description"]["en"]),
        blocks={k: (v["de"], v["en"]) for k, v in about.get("blocks", {}).items()},
        definition=data,
        connections={
            k: (v["provider"], (v["title"]["de"], v["title"]["en"]))
            for k, v in about.get("connections", {}).items()
        },
        who={k: (v["de"], v["en"]) for k, v in about.get("who", {}).items()},
        mode=about.get("run_as", "service"),
    )


# Files ``<n>-<template>.yaml``: the number orders the gallery.
GALLERY: tuple[GalleryTemplate, ...] = tuple(
    _template(p)
    for p in sorted(TEMPLATES.glob("*.yaml"), key=lambda p: int(p.name.split("-", 1)[0]))
)


def blocks_of(data: Mapping[str, Any]) -> list[str]:
    """Every trigger and step type a definition uses, in document order."""
    seen: dict[str, None] = {}
    for trigger, _pointer in iter_triggers(data):
        seen.setdefault(str(trigger.get("type", "")), None)
    for ref in iter_steps(data):
        seen.setdefault(ref.type, None)
    return [t for t in seen if t]


def _lock(
    template: GalleryTemplate, catalogue: Mapping[str, Mapping[str, Any]]
) -> dict[str, Any] | None:
    """The first block of ``template`` this installation does not offer."""
    for block in blocks_of({"spec": template.definition["spec"]}):
        entry = catalogue.get(block)
        if entry is None:
            de, en = template.blocks.get(block, (block, block))
            return {
                "block": block,
                "reason": {
                    "de": f"Nicht verfügbar: {de} ist in dieser Installation nicht vorhanden.",
                    "en": f"Not available: {en} is not present in this installation.",
                },
            }
        locked = entry.get("locked")
        if isinstance(locked, Mapping):
            return {"block": block, "reason": dict(locked["reason"])}
    return None


def gallery(entries: Iterable[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """The gallery against ``entries`` of the catalogue of usable types."""
    catalogue = {str(e["type"]): e for e in entries}
    out = []
    for t in GALLERY:
        item: dict[str, Any] = {
            "template": t.ident,
            "title": {"de": t.title[0], "en": t.title[1]},
            "description": {"de": t.description[0], "en": t.description[1]},
            "blocks": blocks_of({"spec": t.definition["spec"]}),
        }
        if t.connections:
            item["connections"] = [
                {"name": name, "provider": provider, "title": {"de": de, "en": en}}
                for name, (provider, (de, en)) in t.connections.items()
            ]
        if t.who:
            item["who"] = [
                {"name": k, "title": {"de": de, "en": en}} for k, (de, en) in t.who.items()
            ]
        locked = _lock(t, catalogue)
        if locked is not None:
            item["locked"] = locked
        out.append(item)
    return out


# -- answers ----------------------------------------------------------------------


def _text(value: Any, name: str, limit: int) -> str:
    if not isinstance(value, str) or not value.strip() or len(value) > limit:
        raise StartError(INVALID, f"{name} is text of 1 to {limit} characters")
    if not value.isprintable():
        raise StartError(INVALID, f"{name} holds a control character")
    if "${" in value:
        # Text is shown as written; an expression is the editor's business.
        raise StartError(INVALID, f"{name} holds an expression")
    return value.strip()


def _pattern(value: Any, name: str, pattern: re.Pattern[str]) -> str:
    if not isinstance(value, str) or not pattern.fullmatch(value):
        raise StartError(INVALID, f"{name} does not match {pattern.pattern}")
    return value


def _closed(body: Any, allowed: frozenset[str], name: str) -> Mapping[str, Any]:
    if not isinstance(body, Mapping):
        raise StartError(INVALID, f"{name} must be an object")
    unknown = sorted(set(body) - allowed)
    if unknown:
        raise StartError(INVALID, f"unknown fields {unknown} in {name}")
    return body


def _metadata(body: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "name": _pattern(body.get("name"), "name", NAME),
        "folder": _pattern(body.get("folder"), "folder", FOLDER),
        "title": _text(body.get("title"), "title", TITLE_MAX),
    }


def placement(body: Mapping[str, Any]) -> dict[str, Any]:
    """Name, folder and title of a new draft, checked as for a template."""
    return _metadata(body)


def _account(body: Mapping[str, Any]) -> str | None:
    account = body.get("service_account")
    if account is None:
        return None
    if not is_service_account(account):
        raise StartError(INVALID, "service_account is svc-flow-<purpose>")
    return str(account)


def _document(metadata: Mapping[str, Any], spec: Mapping[str, Any]) -> str:
    data = {
        "apiVersion": "flow.papaia/v1beta1",
        "kind": "Workflow",
        "metadata": dict(metadata),
        "spec": dict(spec),
    }
    return yaml.safe_dump(data, sort_keys=False, allow_unicode=True, width=1000)


def _connect(template: GalleryTemplate, spec: Mapping[str, Any], raw: Any) -> None:
    """Put the chosen connections in place of the placeholders of the
    template. Whether the person may use one is checked with the draft."""
    wanted = frozenset(template.connections)
    given = _closed(raw, wanted, "connections")
    missing = sorted(wanted - set(given))
    if missing:
        raise StartError(INVALID, f"connections needs {missing}")
    chosen = {k: _pattern(v, f"connections.{k}", CONNECTION) for k, v in given.items()}
    for ref in iter_steps({"spec": spec}):
        if ref.step.get("connection") in chosen:
            ref.step["connection"] = chosen[ref.step["connection"]]


def _name_who(template: GalleryTemplate, spec: Mapping[str, Any], raw: Any) -> None:
    """Put the chosen persons and groups in place of the placeholder groups
    in every approval and notification of the template."""
    given = _closed(raw, frozenset(template.who), "who")
    missing = sorted(set(template.who) - set(given))
    if missing:
        raise StartError(INVALID, f"who needs {missing}")
    chosen = {k: _to(*_who(v, f"who.{k}", RECIPIENTS)) for k, v in given.items()}
    for ref in iter_steps({"spec": spec}):
        for field in ("assignees", "to"):
            names = ref.step.get(field)
            if not isinstance(names, dict) or not set(names.get("groups", ())) & set(chosen):
                continue
            merged: dict[str, list[str]] = {k: list(v) for k, v in names.items() if k != "groups"}
            for group in names["groups"]:
                for kind, subjects in chosen.get(group, {"groups": [group]}).items():
                    into = merged.setdefault(kind, [])
                    into += [s for s in subjects if s not in into]
            ref.step[field] = merged


def from_template(ident: Any, body: Mapping[str, Any]) -> str:
    """The definition of the gallery template ``ident`` for the answers in
    ``body`` (name, folder, title, the service account it runs under, the
    connections it asks for and who decides and is told)."""
    _closed(body, _TEMPLATE_FIELDS, "the request")
    found = next((t for t in GALLERY if t.ident == ident), None)
    if found is None:
        raise StartError("FLOW-API-NOT-FOUND", "no such template")
    metadata = _metadata(body)
    account = _account(body)
    if account is None:
        # Every template waits for a decision or starts by itself.
        code = SCHEDULE_NO_SA if found.ident == "weekly-overview" else INVALID
        raise StartError(code, "the template runs under a service account")
    spec = copy.deepcopy(dict(found.definition["spec"]))
    _connect(found, spec, body.get("connections", {}))
    _name_who(found, spec, body.get("who", {}))
    spec = {
        "data_class": spec.pop("data_class"),
        "run_as": {"mode": found.mode, "identity": account},
        **spec,
    }
    return _document(metadata, spec)


def _form_schema(raw: Any) -> dict[str, Any]:
    if not isinstance(raw, list) or not 0 < len(raw) <= FIELDS_MAX:
        raise StartError(INVALID, f"fields is a list of 1 to {FIELDS_MAX} fields")
    properties: dict[str, Any] = {}
    required: list[str] = []
    for item in raw:
        field = _closed(item, frozenset({"key", "label", "type", "required"}), "a field")
        key = _pattern(field.get("key"), "key", FIELD_KEY)
        if key in properties:
            raise StartError(INVALID, f"field {key} twice")
        kind = field.get("type")
        if kind not in FIELD_TYPES:
            raise StartError(INVALID, f"type is one of {list(FIELD_TYPES)}")
        label = _text(field.get("label"), "label", LABEL_MAX)
        prop: dict[str, Any] = {"title": label}
        if kind == "number":
            prop["type"] = "number"
        elif kind == "date":
            prop |= {"type": "string", "format": "date"}
        else:
            prop |= {"type": "string", "maxLength": 2000}
        properties[key] = prop
        need = field.get("required", False)
        if not isinstance(need, bool):
            raise StartError(INVALID, "required is true or false")
        if need:
            required.append(key)
    schema: dict[str, Any] = {"type": "object", "additionalProperties": False}
    if required:
        schema["required"] = required
    schema["properties"] = properties
    return schema


def _who(raw: Any, name: str, kinds: tuple[str, ...]) -> tuple[str, str]:
    who = _closed(raw, frozenset({"kind", "subject"}), name)
    kind = who.get("kind")
    if kind not in kinds:
        raise StartError(INVALID, f"{name}.kind is one of {list(kinds)}")
    if kind == "none":
        if "subject" in who:
            raise StartError(INVALID, f"{name} names nobody")
        return "none", ""
    return str(kind), _pattern(who.get("subject"), f"{name}.subject", SUBJECT)


def _to(kind: str, subject: str) -> dict[str, list[str]]:
    """A person by id, or "Eine Person aus einer Gruppe": a group of the
    directory, never a role (FL-02, FLO-30)."""
    return {"persons": [subject]} if kind == "person" else {"groups": [subject]}


def event_triggers(entries: Iterable[Mapping[str, Any]]) -> dict[str, Mapping[str, Any]]:
    """The event triggers the guided start offers: those of the add-on links
    in the person's catalogue that are not locked. A provider trigger needs a
    connection the guided start does not ask for; the editor offers it."""
    return {
        str(e["type"]): e
        for e in entries
        if e.get("kind") == "trigger" and e.get("origin") == "link" and "locked" not in e
    }


def _setting(value: Any, name: str, prop: Mapping[str, Any]) -> Any:
    """One setting of an event trigger, checked against its property."""
    enum = prop.get("enum")
    if isinstance(enum, list):
        if value not in enum or not isinstance(value, str):
            raise StartError(INVALID, f"{name} is one of the listed values")
        return value
    kind = prop.get("type")
    if kind == "boolean" and isinstance(value, bool):
        return value
    if (
        kind in ("integer", "number")
        and isinstance(value, int | float)
        and not isinstance(value, bool)
    ):
        if kind == "integer" and not float(value).is_integer():
            raise StartError(INVALID, f"{name} is a whole number")
        low, high = prop.get("minimum"), prop.get("maximum")
        if (isinstance(low, int | float) and value < low) or (
            isinstance(high, int | float) and value > high
        ):
            raise StartError(INVALID, f"{name} is out of range")
        return int(value) if kind == "integer" else value
    if kind == "string":
        limit = prop.get("maxLength")
        return _text(
            value, name, min(limit, SETTING_MAX) if isinstance(limit, int) else SETTING_MAX
        )
    raise StartError(INVALID, f"{name} is not a plain value")


def _event(raw: Any, events: Mapping[str, Mapping[str, Any]]) -> dict[str, Any]:
    given = _closed(raw, frozenset({"type", "config"}), "event")
    kind = given.get("type")
    entry = events.get(kind) if isinstance(kind, str) else None
    if entry is None:
        raise StartError(INVALID, "event is a trigger of an integration you may use")
    schema = entry.get("config_schema")
    props = schema.get("properties", {}) if isinstance(schema, Mapping) else {}
    props = props if isinstance(props, Mapping) else {}
    config = _closed(given.get("config", {}), frozenset(props), "event.config")
    out = {
        name: _setting(value, f"event.config.{name}", props[name])
        for name, value in config.items()
        if isinstance(props[name], Mapping)
    }
    required = schema.get("required", []) if isinstance(schema, Mapping) else []
    missing = sorted(n for n in required if isinstance(n, str) and n not in out)
    if missing:
        raise StartError(INVALID, f"event.config needs {missing}")
    trigger: dict[str, Any] = {"id": "start", "type": kind}
    if out:
        trigger["config"] = out
    return trigger


def _trigger(
    given: Mapping[str, Any], title: str, events: Mapping[str, Mapping[str, Any]]
) -> dict[str, Any]:
    """The first answer: a form with its fields, fixed times, an event of an
    integration or by hand."""
    trigger = given.get("trigger")
    if trigger not in TRIGGERS:
        raise StartError(INVALID, f"trigger is one of {list(TRIGGERS)}")
    if trigger != "form" and "fields" in given:
        raise StartError(INVALID, "fields belong to a form")
    if trigger != "schedule" and "schedule" in given:
        raise StartError(INVALID, "schedule belongs to fixed times")
    if trigger != "event" and "event" in given:
        raise StartError(INVALID, "event belongs to an event of an integration")
    if trigger == "event":
        return _event(given.get("event"), events)
    if trigger == "form":
        schema = _form_schema(given.get("fields"))
        return {"id": "start", "type": "form@1", "title": title, "input_schema": schema}
    if trigger == "schedule":
        every = given.get("schedule")
        if every not in SCHEDULES:
            raise StartError(INVALID, f"schedule is one of {list(SCHEDULES)}")
        config = {"cron": SCHEDULES[str(every)], "timezone": "Europe/Berlin"}
        return {"id": "start", "type": "schedule/cron@1", "config": config}
    return {"id": "start", "type": "manual@1"}


def _details(trigger: Mapping[str, Any]) -> dict[str, str]:
    """What the deciding person sees in the task (round 2 of the probe
    installation, no. 7): every field of the form under its label, so the
    decision is not made blind. Other triggers carry no fields to name."""
    if trigger.get("type") != "form@1":
        return {}
    rows: dict[str, str] = {}
    for key, prop in trigger["input_schema"]["properties"].items():
        label = str(prop.get("title") or key)
        if label in rows:  # two fields of one label: the key tells them apart
            label = f"{label[: LABEL_MAX - len(key) - 3]} ({key})"
        rows[label if label not in rows else key] = "${trigger.data." + key + "}"
    return rows


def _run_as(account: str | None, *, starts_alone: str | None, waits: bool) -> dict[str, Any]:
    """``starts_alone``: the code to refuse a workflow that starts by itself
    without a service account, None when a person starts it."""
    if account is not None:
        return {"mode": "service", "identity": account}
    if starts_alone is not None:
        raise StartError(starts_alone, "workflows that start by themselves")
    if waits:
        raise StartError(INVALID, "a workflow that waits for a decision needs one")
    return {"mode": "caller"}


def guided(answers: Any, body: Mapping[str, Any], entries: Iterable[Mapping[str, Any]] = ()) -> str:
    """The definition of the guided start: a trigger, the approval of a
    person or a group when one decides, and the notification of the result.
    ``entries``: the catalogue as the person sees it, for an event trigger."""
    _closed(body, _START_FIELDS, "the request")
    given = _closed(answers, _GUIDED_FIELDS, "guided")
    metadata = _metadata(body)
    account = _account(body)
    first = _trigger(given, metadata["title"], event_triggers(entries))
    approver, decider = _who(given.get("approver"), "approver", APPROVERS)
    recipient, reader = _who(given.get("result"), "result", RECIPIENTS)
    steps: list[dict[str, Any]] = []
    message = "erledigt"
    if approver != "none":
        steps.append(
            {
                "id": "decide",
                "type": "approval@1",
                "title": metadata["title"],
                "assignees": _to(approver, decider),
                "outcomes": ["approve", "reject"],
            }
        )
        if details := _details(first):
            steps[-1]["details"] = details
        message = "${steps.decide.output.decision}"
    steps.append(
        {
            "id": "tell",
            "type": "notify@1",
            "to": _to(recipient, reader),
            "text": f"{metadata['title']}: {message}",
        }
    )
    alone = {"schedule": SCHEDULE_NO_SA, "event": EVENT_NO_SA}.get(str(given["trigger"]))
    run_as = _run_as(account, starts_alone=alone, waits=approver != "none")
    spec = {"data_class": "internal", "run_as": run_as, "triggers": [first], "steps": steps}
    return _document(metadata, spec)


def definition(body: Mapping[str, Any], entries: Iterable[Mapping[str, Any]] = ()) -> str:
    """``POST /start/drafts``: exactly one of ``template`` and ``guided``;
    ``entries`` is the person's catalogue."""
    if not isinstance(body, Mapping):
        raise StartError(INVALID, "body must be an object")
    rest = {k: v for k, v in body.items() if k not in ("template", "guided")}
    if ("template" in body) == ("guided" in body):
        raise StartError(INVALID, "either template or guided")
    if "template" in body:
        return from_template(body["template"], rest)
    return guided(body["guided"], rest, entries)
