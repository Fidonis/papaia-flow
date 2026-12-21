"""The texts of the block catalogue pass the word check (FLO-02-A3).

``make check-console-ui`` checks the console's text export; the titles and
help texts of the blocks come from flow-api's catalogue instead. The console's
fixture is that catalogue as flow-api serves it (``scripts/catalogue_fixture.py
--check`` keeps it current), so its texts are checked here with the same
glossary: a title is a label, a help text running text. A value in
quotes is a literal of the definition, not a word, and is left out.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterator
from pathlib import Path
from typing import Any

from papaia_kit.ui.words import find_replaced

FIXTURE = Path(__file__).resolve().parents[3] / "apps/console/test/fixtures/catalogue.json"
LABELS = {"title", "x-title"}
TEXTS = {"description", "x-description", "help"}
QUOTED = re.compile("\u201c[^\u201d]*\u201d|\u201e[^\u201c]*\u201c")


def texts(node: Any, path: str = "") -> Iterator[tuple[str, str, str, str]]:
    """(path, kind, language, text) of every German and English text."""
    if isinstance(node, dict):
        for key, value in node.items():
            kind = "label" if key in LABELS else "text" if key in TEXTS else ""
            if kind and isinstance(value, dict):
                for lang in ("de", "en"):
                    if isinstance(value.get(lang), str):
                        yield f"{path}/{key}", kind, lang, value[lang]
            else:
                yield from texts(value, f"{path}/{key}")
    elif isinstance(node, list):
        for i, value in enumerate(node):
            yield from texts(value, f"{path}/{i}")


def test_every_text_of_the_block_catalogue_passes_the_word_check() -> None:
    found = list(texts(json.loads(FIXTURE.read_text(encoding="utf-8"))))
    assert len(found) > 100
    hits = [
        f"{path} ({lang}): {hit.match!r} in {text!r}"
        for path, kind, lang, text in found
        for hit in find_replaced(QUOTED.sub("", text), kind, [lang])
    ]
    assert hits == []
