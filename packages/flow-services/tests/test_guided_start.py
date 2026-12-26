"""Guided start and template gallery (FL-02; FLO-11-A2, FLO-11-A3).

Every template of the gallery, taken with its blocks present, and every
answer of the guided start give a definition that passes the check of this
installation: a valid draft. A template whose block is missing is locked
with the reason. Needs no database; the API part is in ``test_start_api``.
"""

from __future__ import annotations

import io
import zipfile
from pathlib import Path
from typing import Any

import pytest
from test_event_identity import PAPERLESS

from papaia_flow_contract import link
from papaia_flow_definition.compliance import Codetermination
from papaia_flow_definition.strict_yaml import load
from papaia_flow_definition.validator import ValidatorSettings, validate_text
from papaia_flow_definition.walk import iter_steps
from papaia_flow_interpreter.evaluator import Evaluator
from papaia_flow_interpreter.planner import Interpreter
from papaia_flow_interpreter.regression import CaseResult, replay
from papaia_flow_providers import docs, files, schedule, standins
from papaia_flow_providers.cited_text import cite
from papaia_flow_providers.docx_template import fields, fill
from papaia_flow_release.environment import ConnectionBinding, Environment
from papaia_flow_release.routes import policy_from
from papaia_flow_services import block_catalogue, forms, guided_start, workflows
from papaia_flow_services.assignee_check import FLOW_ROLES
from papaia_flow_services.guided_start import StartError

ROUTES = {
    "preset": "midsize",
    "models": [{"alias": "local-small", "location": "local", "max_class": "professional_secret"}],
}
ENV = Environment(
    "dev",
    values={"default_model": "local-small"},
    model_routes=policy_from(ROUTES),
    connections={"vertrieb": ConnectionBinding("vertrieb", "files@1")},
)
# The archive under the link name the platform gives it: catalog entry
# `paperless.documents` (papaia-addons paperless) is the link
# `paperless-documents`, its types are `paperless_documents/...`.
ARCHIVE = link.manifest_of("paperless-documents", "2.1.0", PAPERLESS)
# The search of the platform, called as the person (platform catalog).
SEARCH = link.manifest_of(
    "qdrant-collections",
    "1.16.0",
    {
        "api": 1,
        "source": "urn:papaia:core:qdrant-collections",
        "actions": [
            {
                "name": "search_my_collections",
                "version": 1,
                "title": {"de": "In eigenen Sammlungen suchen", "en": "Search own collections"},
                "via": "tools",
                "server": "qdrant-collections-mcp",
                "tool": "search_my_collections",
                "identity": "person",
                "audience": "qdrant-collections",
                "effect": "read",
                "retry": "safe",
                "input_schema": {
                    "type": "object",
                    "required": ["query"],
                    "additionalProperties": False,
                    "properties": {
                        "query": {"type": "string"},
                        "limit": {"type": "integer", "minimum": 1, "maximum": 50},
                    },
                },
                "output_schema": {"type": "object"},
                "data_class_max": "professional_secret",
                "timeout": "60s",
            }
        ],
    },
)
# Every block a template may use: the shipped providers and the two links.
FULL = workflows.registry_of(
    [files.MANIFEST, docs.MANIFEST, schedule.MANIFEST, standins.MANIFEST, ARCHIVE, SEARCH]
)
EXAMPLES = Path(__file__).parents[3] / "docs" / "examples"
START = {"name": "first-flow", "folder": "demo", "title": "Erster Ablauf"}
ACCOUNT = {"service_account": "svc-flow-demo"}


def answers(template: str) -> dict[str, Any]:
    """The answers of an author, with every connection the template asks for."""
    (found,) = (t for t in guided_start.GALLERY if t.ident == template)
    chosen = {name: "vertrieb" for name in found.connections}
    who = {name: {"kind": "group", "subject": f"our-{name}"} for name in found.who}
    out: dict[str, Any] = START | ACCOUNT
    return out | ({"connections": chosen} if chosen else {}) | ({"who": who} if who else {})


def planned(text: str, env: Environment = ENV) -> dict[str, Any]:
    plan = workflows.plan(text, FULL, env)
    assert plan["ok"], plan["issues"]
    return plan


def _accepted(manifest: dict[str, Any]) -> dict[str, Any]:
    # With an endpoint: the bridge of a link is deployed (actions are offered).
    return {
        "name": manifest["metadata"]["name"],
        "state": "accepted",
        "manifest": manifest,
        "endpoint": "https://bridge:8443",
    }


# -- gallery (FLO-11-A3) ----------------------------------------------------------------


def test_the_gallery_offers_at_least_five_templates_with_the_named_ones() -> None:
    titles = [e["title"]["de"] for e in guided_start.gallery([])]
    assert len(titles) >= 5  # noqa: PLR2004 - FLO-11-A3
    for wanted in (
        "Antrag mit Freigabe und Ablage",
        "Neues Dokument verschlagworten",
        "Wöchentliche Übersicht per Benachrichtigung",
        "Urlaubsantrag",
        "Rechnungseingang prüfen",
        "Angebot aus einer Word-Vorlage",
        "Angebot aus der Wissensbasis mit Quellen",
    ):
        assert wanted in titles
    for entry in guided_start.gallery([]):
        assert entry["title"]["en"] and entry["description"]["de"] and entry["description"]["en"]


@pytest.mark.parametrize("template", [t.ident for t in guided_start.GALLERY])
def test_template_creates_valid_draft(template: str) -> None:
    """Ticket test: every template, taken, is a valid draft with its blocks present."""
    text = guided_start.from_template(template, answers(template))
    planned(text)
    meta = load(text).data["metadata"]
    assert (meta["name"], meta["folder"], meta["title"]) == ("first-flow", "demo", "Erster Ablauf")
    # The search of the knowledge base is the person's, the rest the account's.
    mode = "caller" if template == "offer-with-sources" else "service"
    assert load(text).data["spec"]["run_as"] == {"mode": mode, "identity": "svc-flow-demo"}


def _named(text: str) -> list[dict[str, list[str]]]:
    """Everybody a definition names, in document order."""
    steps = [ref.step for ref in iter_steps(load(text).data)]
    return [step[k] for step in steps for k in ("assignees", "to") if k in step]


@pytest.mark.parametrize("template", [t.ident for t in guided_start.GALLERY])
def test_a_template_leaves_no_placeholder_group(template: str) -> None:
    """A draft names nobody the author did not name: it can be submitted as it is."""
    named = _named(guided_start.from_template(template, answers(template)))
    assert named
    for who in named:
        assert set(who) <= {"groups", "roles"}
        assert all(g.startswith("our-") for g in who.get("groups", []))
        assert all(r in FLOW_ROLES for r in who.get("roles", []))


@pytest.mark.parametrize("works_council", [False, True])
@pytest.mark.parametrize("template", [t.ident for t in guided_start.GALLERY])
def test_a_draft_of_a_template_passes_the_check_of_a_release(
    template: str, works_council: bool
) -> None:
    """The author can submit it as it is: statements on personal data are there
    and every model step has the cases a release runs."""
    text = guided_start.from_template(template, answers(template))
    policy = Codetermination(enabled=works_council)
    report = validate_text(text, ValidatorSettings(codetermination=policy, release=True))
    assert report.ok, report.issues
    for ref in iter_steps(load(text).data):
        if ref.type == "llm@1":
            assert len(ref.step["tests"]["cases"]) >= 2, ref.id  # noqa: PLR2004
            assert "${" not in str(ref.step.get("system")) + str(ref.step.get("prompt")), ref.id


def test_the_author_says_who_decides_and_who_is_told() -> None:
    (entry,) = (e for e in guided_start.gallery([]) if e["template"] == "offer-from-word")
    assert [w["name"] for w in entry["who"]] == ["sales-lead", "sales"]
    body = answers("offer-from-word") | {
        "who": {
            "sales-lead": {"kind": "person", "subject": "P-ben"},
            "sales": {"kind": "group", "subject": "vertrieb"},
        }
    }
    text = guided_start.from_template("offer-from-word", body)
    planned(text)
    named = _named(text)
    assert named[0] == {"persons": ["P-ben"]}
    # The notice to both names the person and the group.
    assert {"groups": ["vertrieb"], "persons": ["P-ben"]} in named
    # One group for both questions is named once.
    same = {"kind": "group", "subject": "vertrieb"}
    text = guided_start.from_template(
        "offer-from-word", body | {"who": {"sales-lead": same, "sales": same}}
    )
    assert all(who == {"groups": ["vertrieb"]} for who in _named(text))
    for wrong in (None, {}, {"sales": same}, {"sales": same, "sales-lead": {"kind": "none"}}):
        with pytest.raises(StartError) as caught:
            guided_start.from_template("offer-from-word", body | {"who": wrong})
        assert caught.value.code == guided_start.INVALID, wrong


@pytest.mark.parametrize("template", ["offer-from-word", "offer-with-sources"])
def test_a_template_asks_for_the_connection_it_needs(template: str) -> None:
    (entry,) = (e for e in guided_start.gallery([]) if e["template"] == template)
    assert entry["connections"] == [
        {
            "name": "ablage",
            "provider": "files",
            "title": {"de": "Dateiablage", "en": "File storage"},
        }
    ]
    text = guided_start.from_template(template, answers(template))
    assert "connection: ablage" not in text
    # Every step of the files; the offer with sources has a second file.
    assert text.count("connection: vertrieb") == (4 if template == "offer-from-word" else 7)
    for wrong in (None, {}, {"ablage": "Bad Name"}, {"ablage": "${env.x}"}, {"other": "vertrieb"}):
        with pytest.raises(StartError) as caught:
            guided_start.from_template(template, answers(template) | {"connections": wrong})
        assert caught.value.code == guided_start.INVALID, wrong
    # A template without a placeholder takes none.
    with pytest.raises(StartError):
        guided_start.from_template(
            "leave-request", answers("leave-request") | {"connections": {"ablage": "vertrieb"}}
        )


# -- the two Word templates, with the examples of docs/examples ------------------------

DOCX = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"


def _file(ref: str, digest: str) -> dict[str, Any]:
    return {"ref": ref, "sha256": f"sha256:{digest}", "size": 9000, "media_type": DOCX}


def _replayed(template: str, data: dict[str, Any], results: dict[str, Any]) -> CaseResult:
    """A run of the draft an author gets, answered with these results."""
    evaluator = Evaluator()
    try:
        interp = Interpreter(evaluator, env={"default_model": "local-small"})
        workflow = interp.load(guided_start.from_template(template, answers(template)))
        event = {"id": "r-1", "data": data}
        done = replay(interp, workflow, {"trigger": "request", "event": event, "results": results})
    finally:
        evaluator.close()
    assert done.problems == []
    return done


def _text(filled: bytes) -> str:
    with zipfile.ZipFile(io.BytesIO(filled)) as archive:
        return archive.read("word/document.xml").decode("utf-8")


def _wanted(template: bytes) -> set[str]:
    return set(fields(template)["properties"])


ORDER = {
    "nummer": "A-2026-17",
    "kunde": "Muster & Söhne GmbH",
    "datum": "2026-12-24",
    "leistung_1": "Beratung",
    "preis_1": 1250,
}
RELEASED = {
    "template": {"output": {"artifact": _file("art_1", "t")}},
    "fill": {"output": {"artifact": _file("art_2", "d"), "missing": []}},
    "draft": {
        "output": {
            "path": "entwuerfe/angebot-A-2026-17.docx",
            "link": "entwuerfe/angebot-A-2026-17.docx",
        }
    },
    "release": {"output": {"decision": "approve", "decided_by": ["anna"], "form": {}}},
    "presented": {"output": {"artifact": _file("art_3", "d")}},
    "file": {"output": {"path": "freigegeben/angebot-A-2026-17.docx"}},
    "released": {"output": {}},
}


def test_the_offer_fills_the_example_with_its_items_and_the_total() -> None:
    more = ORDER | {"leistung_3": "Schulung", "preis_3": 890.5, "anmerkung": "Lieferung im Mai."}
    done = _replayed("offer-from-word", more, RELEASED)
    assert done.outcome == "succeeded"
    assert done.steps[-2:] == ["route[0]/same[0]/file", "route[0]/same[0]/released"]
    # Whoever decides sees what it is about, not a file name alone.
    details = done.configs["release"]["details"]
    assert (details["Angebot"], details["Kunde"]) == ("A-2026-17", "Muster & Söhne GmbH")
    given = done.configs["fill"]["input"]
    assert given["data"]["positionen"] == [
        {"leistung": "Beratung", "preis": 1250.0},
        {"leistung": "Schulung", "preis": 890.5},
    ]
    example = (EXAMPLES / "angebot.docx").read_bytes()
    assert _wanted(example) == set(given["data"])
    filled, missing = fill(example, given["data"], language=given["language"])
    text = _text(filled)
    assert missing == []
    for shown in ("Angebot A-2026-17", "24.12.2026", "1.250,00 €", "890,50 €", "2.140,50 €"):
        assert shown in text
    assert "Muster &amp; Söhne GmbH" in text
    # One item and no note: nothing is missing, no empty row appears.
    given = _replayed("offer-from-word", ORDER, RELEASED).configs["fill"]["input"]
    text = _text(fill(example, given["data"])[0])
    assert text.count("1.250,00 €") == 2  # noqa: PLR2004 - the item and the total
    assert ">2<" not in text


@pytest.mark.parametrize("template", ["offer-from-word", "offer-with-sources"])
def test_a_draft_changed_after_it_was_presented_is_not_released(template: str) -> None:
    other = {
        "presented": {"output": {"artifact": _file("art_3", "other")}},
        "changed": {"output": {}},
    }
    data, results = (ORDER, RELEASED) if template == "offer-from-word" else (ASKED, WRITTEN)
    done = _replayed(template, data, results | other)
    assert done.steps[-1].endswith("same/default/changed")
    if template == "offer-with-sources":
        # The version for the customer is checked as well as the one with sources.
        other["presented_customer"] = other.pop("presented")
        done = _replayed(template, data, results | other)
        assert done.steps[-1].endswith("same/default/changed")
    refused = {"release": {"output": {"decision": "reject"}}, "rejected": {"output": {}}}
    done = _replayed(template, data, results | refused)
    assert done.steps[-1].endswith("route/default/rejected")


ASKED = {
    "nummer": "A-2026-17",
    "kunde": "Muster GmbH",
    "datum": "2026-12-24",
    "thema": "Wartung des Firmennetzes",
}
PASSAGES = [
    {
        "id": 1,
        "payload": {
            "title": "Rahmenvertrag",
            "text": "Die Mindestlaufzeit der Wartung beträgt 24 Monate.",
        },
        "page_start": 3,
        "page_end": 3,
    }
]
WRITING = {
    "leistung": [
        {
            "text": "Die Wartung läuft 24 Monate.",
            "quotes": ["Mindestlaufzeit der Wartung beträgt 24 Monate"],
        }
    ],
    "vorgehen": [],
}
CHECKED = cite(WRITING, PASSAGES, order=["leistung", "vorgehen"], unsupported="mark")
WRITTEN = RELEASED | {
    "search": {"output": {"structured": {"count": 1, "results": PASSAGES}}},
    "text": {"output": {"text": "", "data": WRITING, "model": "local-small"}},
    "check": {"output": CHECKED},
    "draft": {
        "output": {
            "path": "entwuerfe/angebot-A-2026-17-mit-quellen.docx",
            "link": "entwuerfe/angebot-A-2026-17-mit-quellen.docx",
        }
    },
    "file": {"output": {"path": "freigegeben/angebot-A-2026-17-mit-quellen.docx"}},
    "fill_customer": {"output": {"artifact": _file("art_4", "c"), "missing": []}},
    "draft_customer": {
        "output": {
            "path": "entwuerfe/angebot-A-2026-17.docx",
            "link": "entwuerfe/angebot-A-2026-17.docx",
        }
    },
    "presented_customer": {"output": {"artifact": _file("art_5", "c")}},
    "file_customer": {"output": {"path": "freigegeben/angebot-A-2026-17.docx"}},
}


def test_the_offer_with_sources_fills_the_example_and_names_the_gap() -> None:
    done = _replayed("offer-with-sources", ASKED, WRITTEN)
    assert done.outcome == "succeeded"
    assert done.steps[-1] == "write/route[0]/same[0]/released"
    assert done.configs["write/check"]["input"]["passages"] == PASSAGES
    given = done.configs["write/fill"]["input"]
    example = (EXAMPLES / "angebot-mit-quellen.docx").read_bytes()
    # The list of sources stands inside of the part for the check.
    assert _wanted(example) | {"quellen"} == set(given["data"])
    text = _text(fill(example, given["data"], language=given["language"])[0])
    for shown in (
        "Die Wartung läuft 24 Monate. [1]",
        "[kein belegter Inhalt]",
        "Rahmenvertrag, S. 3",
        ">Quellen<",
    ):
        assert shown in text


def test_the_customer_gets_the_proven_text_without_sources_and_marks() -> None:
    writing = {
        **WRITING,
        "leistung": [*WRITING["leistung"], {"text": "Wir sind die Besten.", "quotes": []}],
    }
    checked = cite(writing, PASSAGES, order=["leistung", "vorgehen"], unsupported="mark")
    done = _replayed("offer-with-sources", ASKED, WRITTEN | {"check": {"output": checked}})
    given = done.configs["write/fill_customer"]["input"]
    example = (EXAMPLES / "angebot-mit-quellen.docx").read_bytes()
    filled, missing = fill(example, given["data"], language=given["language"])
    text = _text(filled)
    assert missing == []
    for shown in ("Angebot A-2026-17", "Leistungsumfang", "Die Wartung läuft 24 Monate.<"):
        assert shown in text
    # No number, no mark, no source and no heading with nothing below it.
    for internal in ("[", "{{", "Besten", "Beleg", "Quellen", "Rahmenvertrag", "Vorgehen"):
        assert internal not in text, internal
    # Whoever releases sees both files and what the customer does not get.
    details = done.configs["write/release"]["details"]
    assert details["Für den Kunden"] == "entwuerfe/angebot-A-2026-17.docx"
    assert details["Zum Prüfen, mit Quellen"].endswith("-mit-quellen.docx")
    assert details["Absätze ohne Beleg, beim Kunden weggelassen"] == "1"
    # The file with the plain name is the one to send.
    moved = done.configs["write/route[0]/same[0]/file_customer"]["input"]
    assert moved["to"] == "freigegeben/angebot-A-2026-17.docx"


def test_the_offer_with_sources_writes_nothing_without_a_source() -> None:
    none = {
        "search": {"output": {"structured": {"count": 0, "results": []}}},
        "nothing": {"output": {}},
    }
    done = _replayed("offer-with-sources", ASKED, none)
    assert done.steps == ["search", "write/any[0]/nothing"]
    assert done.output == {"outcome": "skipped"}
    unproven = {"check": {"output": CHECKED | {"supported": 0}}, "empty": {"output": {}}}
    done = _replayed("offer-with-sources", ASKED, WRITTEN | unproven)
    assert done.steps[-1] == "write/proven[0]/empty"
    assert done.output == {"outcome": "skipped"}


def test_an_item_has_text_and_price_or_neither() -> None:
    spec = load(guided_start.from_template("offer-from-word", answers("offer-from-word"))).data[
        "spec"
    ]
    schema = spec["triggers"][0]["input_schema"]
    assert all(f["kind"] != "other" for f in forms.fields(schema))
    assert forms.field_errors(schema, ORDER) == []
    assert forms.field_errors(schema, ORDER | {"leistung_2": "Schulung"}) == [
        {"field": "preis_2", "rule": "required"}
    ]
    assert forms.field_errors(schema, ORDER | {"leistung_2": "", "preis_2": 10}) == [
        {"field": "leistung_2", "rule": "required"}
    ]


def test_standalone_locks_the_templates_whose_blocks_are_missing() -> None:
    """Standalone: built-in blocks only, no model gateway."""
    entries = block_catalogue.entries([], [], model_gateway=False)
    locked = {e["template"]: e.get("locked") for e in guided_start.gallery(entries)}
    assert locked["request-approval-filing"] is None
    assert locked["leave-request"] is None
    assert locked["invoice-check"] is None
    assert locked["weekly-overview"] == {
        "block": "schedule/cron@1",
        "reason": {
            "de": "Nicht verfügbar: Zu festen Zeiten ist in dieser Installation nicht vorhanden.",
            "en": "Not available: At fixed times is not present in this installation.",
        },
    }
    tagging = locked["document-tagging"]
    assert tagging is not None
    assert tagging["reason"]["de"] == (
        "Nicht verfügbar: Archiv: Dokument hinzugefügt ist in dieser Installation nicht vorhanden."
    )


def test_a_locked_block_of_the_catalogue_locks_with_its_own_reason() -> None:
    providers = [_accepted(ARCHIVE), _accepted(schedule.MANIFEST)]
    entries = block_catalogue.entries(providers, [], model_gateway=False)
    locked = {e["template"]: e.get("locked") for e in guided_start.gallery(entries)}
    assert locked["weekly-overview"] is None
    assert locked["document-tagging"] == {
        "block": "llm@1",
        "reason": {
            "de": "Sprachmodell ist in dieser Installation nicht eingerichtet.",
            "en": "No language model is set up in this installation.",
        },
    }
    providers += [_accepted(m) for m in (files.MANIFEST, docs.MANIFEST, SEARCH)]
    open_ = block_catalogue.entries(providers, [], model_gateway=True)
    assert all("locked" not in e for e in guided_start.gallery(open_))


def test_a_template_refuses_unknown_and_bad_answers() -> None:
    cases: list[tuple[Any, dict[str, Any], str]] = [
        ("no-such", START | ACCOUNT, "FLOW-API-NOT-FOUND"),
        ("leave-request", START | ACCOUNT, "FLOW-API-INVALID-REQUEST"),
        ("leave-request", START, "FLOW-API-INVALID-REQUEST"),
        ("weekly-overview", START, "FLOW-SCHEDULE-NO-SA"),
        ("leave-request", answers("leave-request") | {"extra": 1}, "FLOW-API-INVALID-REQUEST"),
        (
            "leave-request",
            answers("leave-request") | {"name": "Bad Name"},
            "FLOW-API-INVALID-REQUEST",
        ),
        (
            "leave-request",
            answers("leave-request") | {"folder": "/demo"},
            "FLOW-API-INVALID-REQUEST",
        ),
        (
            "leave-request",
            answers("leave-request") | {"title": "x" * 121},
            "FLOW-API-INVALID-REQUEST",
        ),
        ("leave-request", answers("leave-request") | {"title": "a\nb"}, "FLOW-API-INVALID-REQUEST"),
        (
            "leave-request",
            answers("leave-request") | {"service_account": "root"},
            "FLOW-API-INVALID-REQUEST",
        ),
    ]
    for template, body, code in cases:
        with pytest.raises(StartError) as caught:
            guided_start.from_template(template, body)
        assert caught.value.code == code, (template, body)


def test_a_title_stays_text_in_the_definition() -> None:
    title = "Antrag: \"x\" 'y' # - [a] {b}: c"
    text = guided_start.from_template("leave-request", answers("leave-request") | {"title": title})
    assert load(text).data["metadata"]["title"] == title
    planned(text)
    with pytest.raises(StartError) as caught:
        guided_start.from_template("leave-request", START | ACCOUNT | {"title": "${env.x}"})
    assert caught.value.detail == "title holds an expression"


# -- guided start (FLO-11-A2) ----------------------------------------------------------

LEAVE: dict[str, Any] = {
    "trigger": "form",
    "fields": [
        {"key": "from", "label": "Von", "type": "date", "required": True},
        {"key": "to", "label": "Bis", "type": "date", "required": True},
        {"key": "reason", "label": "Grund", "type": "text"},
    ],
    "approver": {"kind": "person", "subject": "P-ben"},
    "result": {"kind": "group", "subject": "hr"},
}


def test_the_guided_way_ends_in_a_valid_draft_with_trigger_step_and_approval() -> None:
    text = guided_start.guided(LEAVE, START | ACCOUNT)
    planned(text)
    spec = load(text).data["spec"]
    (trigger,) = spec["triggers"]
    assert trigger["type"] == "form@1"
    assert trigger["input_schema"]["required"] == ["from", "to"]
    assert trigger["input_schema"]["properties"]["from"] == {
        "title": "Von",
        "type": "string",
        "format": "date",
    }
    assert [s["type"] for s in spec["steps"]] == ["approval@1", "notify@1"]
    assert spec["steps"][0]["assignees"] == {"persons": ["P-ben"]}
    # The deciding person sees what was asked for (probe installation, no. 7).
    details = spec["steps"][0]["details"]
    assert details["Von"] == "${trigger.data.from}"
    assert set(details.values()) == {
        f"${{trigger.data.{k}}}" for k in trigger["input_schema"]["properties"]
    }
    # "Eine Person aus einer Gruppe" names a group, never a role (FL-02, FLO-30).
    assert spec["steps"][1]["to"] == {"groups": ["hr"]}


def test_two_fields_of_one_label_stay_apart_in_the_details() -> None:
    fields = [
        {"key": "a", "label": "Datum", "type": "date"},
        {"key": "b", "label": "Datum", "type": "date"},
    ]
    answers = {**LEAVE, "fields": fields}
    spec = load(guided_start.guided(answers, START | ACCOUNT)).data["spec"]
    assert spec["steps"][0]["details"] == {
        "Datum": "${trigger.data.a}",
        "Datum (b)": "${trigger.data.b}",
    }


def test_the_guided_approver_from_a_group_is_a_group() -> None:
    answers = LEAVE | {"approver": {"kind": "group", "subject": "team-lead"}}
    spec = load(guided_start.guided(answers, START | ACCOUNT)).data["spec"]
    assert spec["steps"][0]["assignees"] == {"groups": ["team-lead"]}


@pytest.mark.parametrize(
    "answers",
    [
        {
            "trigger": "manual",
            "approver": {"kind": "none"},
            "result": {"kind": "person", "subject": "P-a"},
        },
        {
            "trigger": "schedule",
            "schedule": "weekly",
            "approver": {"kind": "group", "subject": "team-lead"},
            "result": {"kind": "group", "subject": "team"},
        },
        {
            "trigger": "form",
            "fields": [{"key": "amount", "label": "Betrag", "type": "number", "required": False}],
            "approver": {"kind": "none"},
            "result": {"kind": "group", "subject": "office"},
        },
    ],
)
def test_every_choice_of_the_guided_way_is_a_valid_draft(answers: dict[str, Any]) -> None:
    waits = answers["trigger"] == "schedule" or answers["approver"]["kind"] != "none"
    text = guided_start.guided(answers, START | (ACCOUNT if waits else {}))
    planned(text)
    run_as = load(text).data["spec"]["run_as"]
    assert run_as == (
        {"mode": "service", "identity": "svc-flow-demo"} if waits else {"mode": "caller"}
    )


def test_the_guided_way_refuses_what_it_does_not_offer() -> None:
    no_sa = {**LEAVE, "trigger": "schedule", "schedule": "daily"}
    no_sa.pop("fields")
    cases: list[tuple[dict[str, Any], dict[str, Any], str]] = [
        (no_sa, START, "FLOW-SCHEDULE-NO-SA"),
        (LEAVE, START, "FLOW-API-INVALID-REQUEST"),
        ({**LEAVE, "trigger": "event"}, START | ACCOUNT, "FLOW-API-INVALID-REQUEST"),
        ({**LEAVE, "extra": True}, START | ACCOUNT, "FLOW-API-INVALID-REQUEST"),
        ({**LEAVE, "fields": []}, START | ACCOUNT, "FLOW-API-INVALID-REQUEST"),
        (
            {**LEAVE, "fields": [LEAVE["fields"][0]] * 2},
            START | ACCOUNT,
            "FLOW-API-INVALID-REQUEST",
        ),
        (
            {**LEAVE, "fields": [{"key": "Von", "label": "Von", "type": "date"}]},
            START | ACCOUNT,
            "FLOW-API-INVALID-REQUEST",
        ),
        (
            {**LEAVE, "fields": [{"key": "a", "label": "A", "type": "file"}]},
            START | ACCOUNT,
            "FLOW-API-INVALID-REQUEST",
        ),
        (
            {
                **LEAVE,
                "fields": [{"key": f"f{i}", "label": "F", "type": "text"} for i in range(11)],
            },
            START | ACCOUNT,
            "FLOW-API-INVALID-REQUEST",
        ),
        (
            {**LEAVE, "approver": {"kind": "person", "subject": "a b"}},
            START | ACCOUNT,
            "FLOW-API-INVALID-REQUEST",
        ),
        (
            {**LEAVE, "approver": {"kind": "none", "subject": "x"}},
            START | ACCOUNT,
            "FLOW-API-INVALID-REQUEST",
        ),
        ({**LEAVE, "result": {"kind": "none"}}, START | ACCOUNT, "FLOW-API-INVALID-REQUEST"),
        ({**LEAVE, "schedule": "weekly"}, START | ACCOUNT, "FLOW-API-INVALID-REQUEST"),
    ]
    for answers, body, code in cases:
        with pytest.raises(StartError) as caught:
            guided_start.guided(answers, body)
        assert caught.value.code == code, answers


def test_a_request_names_exactly_one_way() -> None:
    bodies: list[Any] = [{}, START, {"template": "leave-request", "guided": LEAVE} | START, []]
    for body in bodies:
        with pytest.raises(StartError) as caught:
            guided_start.definition(body)
        assert caught.value.code == "FLOW-API-INVALID-REQUEST"
    text = guided_start.definition({"template": "leave-request"} | answers("leave-request"))
    assert load(text).data["metadata"]["name"] == "first-flow"
    text = guided_start.definition({"guided": LEAVE} | START | ACCOUNT)
    assert load(text).data["spec"]["triggers"][0]["type"] == "form@1"


# -- event of an integration (FLO-11-A2, modul-flow 1.2) -----------------------------------

LINKED = block_catalogue.entries(
    [_accepted(ARCHIVE), _accepted(schedule.MANIFEST), _accepted(files.MANIFEST)],
    [
        {
            "provider": ARCHIVE["metadata"]["name"],
            "addon": "paperless-documents",
            "state": "active",
            "approved_declaration": PAPERLESS,
            "held": (),
        }
    ],
)
ADDED: dict[str, Any] = {
    "trigger": "event",
    "event": {"type": "paperless_documents/document_added@1"},
    "approver": {"kind": "none"},
    "result": {"kind": "group", "subject": "office"},
}


def test_the_guided_way_offers_the_event_triggers_of_the_integrations() -> None:
    offered = guided_start.event_triggers(LINKED)
    # Link triggers only: schedule and file triggers are not "something new in <integration>".
    assert set(offered) == {"paperless_documents/document_added@1"}
    locked = [{**e, "locked": {"reason": {"de": "x", "en": "x"}}} for e in LINKED]
    assert guided_start.event_triggers(locked) == {}


def test_an_event_of_an_integration_ends_in_a_valid_draft_under_a_service_account() -> None:
    text = guided_start.guided(ADDED, START | ACCOUNT, LINKED)
    planned(text)
    spec = load(text).data["spec"]
    assert spec["triggers"] == [{"id": "start", "type": "paperless_documents/document_added@1"}]
    assert spec["run_as"] == {"mode": "service", "identity": "svc-flow-demo"}
    with pytest.raises(StartError) as caught:
        guided_start.guided(ADDED, START, LINKED)
    assert caught.value.code == "FLOW-EVENT-NO-SA"


def test_the_required_settings_of_an_event_are_closed_and_typed() -> None:
    entry = guided_start.event_triggers(LINKED)["paperless_documents/document_added@1"]
    schema = {
        "type": "object",
        "required": ["tag"],
        "properties": {
            "tag": {"type": "string", "maxLength": 20},
            "limit": {"type": "integer", "minimum": 1, "maximum": 5},
            "kind": {"enum": ["invoice", "letter"]},
            "only_new": {"type": "boolean"},
            "filter": {"type": "object"},
        },
    }
    entries = [{**entry, "config_schema": schema}]
    answers = {**ADDED, "event": {**ADDED["event"], "config": {"tag": "Rechnung", "limit": 2}}}
    text = guided_start.guided(answers, START | ACCOUNT, entries)
    (trigger,) = load(text).data["spec"]["triggers"]
    assert trigger["config"] == {"tag": "Rechnung", "limit": 2}
    refused: list[Any] = [
        {"type": "paperless_documents/document_added@1"},
        {"type": "paperless_documents/document_added@1", "config": {"tag": "x", "other": 1}},
        {"type": "paperless_documents/document_added@1", "config": {"tag": "x" * 21}},
        {"type": "paperless_documents/document_added@1", "config": {"tag": "${env.x}"}},
        {"type": "paperless_documents/document_added@1", "config": {"tag": "x", "limit": 9}},
        {"type": "paperless_documents/document_added@1", "config": {"tag": "x", "limit": 1.5}},
        {"type": "paperless_documents/document_added@1", "config": {"tag": "x", "kind": "memo"}},
        {"type": "paperless_documents/document_added@1", "config": {"tag": "x", "only_new": "yes"}},
        {"type": "paperless_documents/document_added@1", "config": {"tag": "x", "filter": {}}},
        {"type": "schedule/cron@1"},
        {"type": "paperless_documents/document_added@1", "extra": True},
        "paperless_documents/document_added@1",
    ]
    for event in refused:
        with pytest.raises(StartError) as caught:
            guided_start.guided({**ADDED, "event": event}, START | ACCOUNT, entries)
        assert caught.value.code == "FLOW-API-INVALID-REQUEST", event
    with pytest.raises(StartError):
        guided_start.guided({**LEAVE, "event": ADDED["event"]}, START | ACCOUNT, entries)
