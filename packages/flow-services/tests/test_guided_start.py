"""Guided start and template gallery (FL-02; FLO-11-A2, FLO-11-A3).

Every template of the gallery, taken with its blocks present, and every
answer of the guided start give a definition that passes the check of this
installation: a valid draft. A template whose block is missing is locked
with the reason. Needs no database; the API part is in ``test_start_api``.
"""

from __future__ import annotations

from typing import Any

import pytest
from test_event_identity import PAPERLESS

from papaia_flow_contract import link
from papaia_flow_definition.strict_yaml import load
from papaia_flow_providers import files, schedule, standins
from papaia_flow_release.environment import Environment
from papaia_flow_release.routes import policy_from
from papaia_flow_services import block_catalogue, guided_start, workflows
from papaia_flow_services.guided_start import StartError

ROUTES = {
    "preset": "midsize",
    "models": [{"alias": "local-small", "location": "local", "max_class": "professional_secret"}],
}
ENV = Environment("dev", values={"default_model": "local-small"}, model_routes=policy_from(ROUTES))
# The archive under the link name the platform gives it: catalog entry
# `paperless.documents` (papaia-addons paperless) is the link
# `paperless-documents`, its types are `paperless_documents/...`.
ARCHIVE = link.manifest_of("paperless-documents", "2.1.0", PAPERLESS)
# Every block a template may use: the shipped providers and the archive link.
FULL = workflows.registry_of([files.MANIFEST, schedule.MANIFEST, standins.MANIFEST, ARCHIVE])
START = {"name": "first-flow", "folder": "demo", "title": "Erster Ablauf"}
ACCOUNT = {"service_account": "svc-flow-demo"}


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
    ):
        assert wanted in titles
    for entry in guided_start.gallery([]):
        assert entry["title"]["en"] and entry["description"]["de"] and entry["description"]["en"]


@pytest.mark.parametrize("template", [t.ident for t in guided_start.GALLERY])
def test_template_creates_valid_draft(template: str) -> None:
    """Ticket test: every template, taken, is a valid draft with its blocks present."""
    text = guided_start.from_template(template, START | ACCOUNT)
    planned(text)
    meta = load(text).data["metadata"]
    assert (meta["name"], meta["folder"], meta["title"]) == ("first-flow", "demo", "Erster Ablauf")
    assert load(text).data["spec"]["run_as"] == {"mode": "service", "identity": "svc-flow-demo"}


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
    open_ = block_catalogue.entries(providers, [], model_gateway=True)
    assert all("locked" not in e for e in guided_start.gallery(open_))


def test_a_template_refuses_unknown_and_bad_answers() -> None:
    cases: list[tuple[Any, dict[str, Any], str]] = [
        ("no-such", START | ACCOUNT, "FLOW-API-NOT-FOUND"),
        ("leave-request", START, "FLOW-API-INVALID-REQUEST"),
        ("weekly-overview", START, "FLOW-SCHEDULE-NO-SA"),
        ("leave-request", START | ACCOUNT | {"extra": 1}, "FLOW-API-INVALID-REQUEST"),
        ("leave-request", START | ACCOUNT | {"name": "Bad Name"}, "FLOW-API-INVALID-REQUEST"),
        ("leave-request", START | ACCOUNT | {"folder": "/demo"}, "FLOW-API-INVALID-REQUEST"),
        ("leave-request", START | ACCOUNT | {"title": "x" * 121}, "FLOW-API-INVALID-REQUEST"),
        ("leave-request", START | ACCOUNT | {"title": "a\nb"}, "FLOW-API-INVALID-REQUEST"),
        ("leave-request", START | {"service_account": "root"}, "FLOW-API-INVALID-REQUEST"),
    ]
    for template, body, code in cases:
        with pytest.raises(StartError) as caught:
            guided_start.from_template(template, body)
        assert caught.value.code == code, (template, body)


def test_a_title_stays_text_in_the_definition() -> None:
    title = "Antrag: \"x\" 'y' # - [a] {b}: c"
    text = guided_start.from_template("leave-request", START | ACCOUNT | {"title": title})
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
    # "Eine Person aus einer Gruppe" names a group, never a role (FL-02, FLO-30).
    assert spec["steps"][1]["to"] == {"groups": ["hr"]}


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
    text = guided_start.definition({"template": "leave-request"} | START | ACCOUNT)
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
