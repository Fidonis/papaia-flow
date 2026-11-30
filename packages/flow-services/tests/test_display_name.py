"""Display name of the assistant module in Flow's German texts (PLT-27, E-14).

The glossary entry Nr. 45 of the kit fixes the display name "Assistant" in
German and English and lists "Assistenz" (and "Assistent") as replaced. The
word check of ``make lint`` reads only the console's catalog export; these
tests run the same entry over every German text Flow ships: the error
catalogue, the console's messages, the console app's texts, the text export
and the notification texts. Each of these sources also keeps the same keys in
German and English.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path

import pytest
import yaml
from papaia_kit.ui.glossary import load_glossary
from papaia_kit.ui.words import find_replaced

from papaia_flow_services import notifications, problems

REPO = Path(__file__).resolve().parents[3]
SERVICES = REPO / "packages" / "flow-services" / "src" / "papaia_flow_services"
DISPLAY_NAME_NR = 45


def _entry_id() -> str:
    return next(e.id for e in load_glossary().entries if e.nr == DISPLAY_NAME_NR)


def _old_names(text: str) -> list[str]:
    """Words of ``text`` that glossary entry Nr. 45 lists as replaced in German."""
    entry = _entry_id()
    return [hit.match for hit in find_replaced(text, "message", ["de"]) if hit.entry == entry]


def _catalogue(lang: str) -> dict[str, str]:
    return {
        f"{code}.{field}": text
        for code, entry in problems.catalogue(lang).items()
        for field, text in entry.items()
    }


def _console_messages(lang: str) -> dict[str, str]:
    path = SERVICES / "messages" / f"console.{lang}.yaml"
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    assert data["lang"] == lang
    return {key: str(text) for key, text in data["texts"].items()}


def _console_app(lang: str) -> dict[str, str]:
    path = REPO / "apps" / "console" / "src" / "i18n" / f"{lang}.json"
    return {key: str(text) for key, text in json.loads(path.read_text(encoding="utf-8")).items()}


def _export(lang: str) -> dict[str, str]:
    path = REPO / "i18n" / "export" / f"{lang}.json"
    return {e["key"]: e["text"] for e in json.loads(path.read_text(encoding="utf-8"))}


def _notifications(lang: str) -> dict[str, str]:
    return {
        f"{kind}.{part}": text
        for kind, texts in notifications.TEXTS.items()
        for part, text in zip(("subject", "text"), texts[lang], strict=True)
    }


SOURCES = {
    "error catalogue": _catalogue,
    "console messages": _console_messages,
    "console app": _console_app,
    "text export": _export,
    "notifications": _notifications,
}


def _german_texts() -> Iterator[tuple[str, str, str]]:
    for name, read in SOURCES.items():
        for key, text in read("de").items():
            yield name, key, text


def test_entry_45_is_the_display_name_assistant() -> None:
    entry = next(e for e in load_glossary().entries if e.nr == DISPLAY_NAME_NR)
    assert entry.de.term == "Assistant"
    assert entry.en.term == "Assistant"


@pytest.mark.parametrize(
    ("text", "found"),
    [
        ("Chat- und Assistenz-Anwendungen erhalten sie nie.", ["Assistenz"]),
        ("Die Assistenz antwortet nicht.", ["Assistenz"]),
        ("Chat- und Assistant-Anwendungen erhalten sie nie.", []),
        ("Gespräch mit Assistant", []),
        ("Der Client assist-api bleibt technisch benannt.", []),
    ],
)
def test_the_check_finds_the_old_display_name(text: str, found: list[str]) -> None:
    assert _old_names(text) == found


def test_no_german_text_of_flow_names_the_old_display_name() -> None:
    """Ä-51: no German text of Flow names the assistant module "Assistenz"."""
    hits = [
        f"{name} {key}: {word}" for name, key, text in _german_texts() for word in _old_names(text)
    ]
    assert hits == []


def test_the_approval_scope_cause_names_assistant() -> None:
    cause = problems.describe("FLOW-APPROVAL-SCOPE-REQUIRED", "de")["cause"]
    assert "Chat- und Assistant-Anwendungen erhalten sie nie." in cause
    english = problems.describe("FLOW-APPROVAL-SCOPE-REQUIRED", "en")["cause"]
    assert english.endswith("Chat and assistant clients never get it.")


@pytest.mark.parametrize("name", sorted(SOURCES))
def test_german_and_english_have_the_same_keys(name: str) -> None:
    read = SOURCES[name]
    german, english = read("de"), read("en")
    assert german
    assert set(german) == set(english)
