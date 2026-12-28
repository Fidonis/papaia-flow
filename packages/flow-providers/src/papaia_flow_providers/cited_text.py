"""Text with sources that are really there (ADR 0217).

A language model that writes from passages of a knowledge base names its
sources, and it can name one that does not say so, or none. This module joins
the paragraphs of such an answer to a text with numbered sources and checks
every quotation behind them. It compares text only; no model is involved, so
the same input always gives the same output.

The answer holds, per section of the document, a list of paragraphs, each with
the words of the passages it rests on::

    {"scope": [{"text": "The contract runs two years.",
                "quotes": ["minimum term of 24 months"]}]}

The model does not say which passage a quotation is from: it is looked for in
all of them, so a wrong number cannot occur. A paragraph is supported when it
has a quotation of some length, every quotation was found, and every figure the paragraph
writes in digits (an amount, a term, a date) stands in one of the passages
found, written the same way. That proves the words and figures exist in the
source, not that the paragraph follows from them; a person decides that.

What does not count as a difference between a quotation and a passage: case,
white space, quotation marks, the kind of dash, ligatures, soft hyphens and
emphasis marks. Everything else does, numbers and negations above all. Words
may be left out with ``...`` or ``[...]``; the parts then follow each other
closely.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from typing import Any

from papaia_flow_sdk import ActionFailure

LANGUAGES = ("de", "en")
# What happens to a paragraph without support; the first is the default.
UNSUPPORTED = ("error", "mark", "drop")
PASSAGES_MAX = 200
PASSAGES_MAX_CHARS = 2_000_000
SECTIONS_MAX = 50
PARAGRAPHS_MAX = 500
QUOTES_MAX = 10
TEXT_MAX_CHARS = 20_000
QUOTE_MAX_CHARS = 2_000
TITLE_MAX_CHARS = 300
# Fewer words stand in almost any text and prove nothing.
QUOTE_MIN_WORDS = 4
PART_MIN_WORDS = 2
# Characters that may be left out between two parts of a quotation.
GAP_MAX = 600

_NO_SOURCE = {"de": "[ohne Beleg]", "en": "[no source]"}
_EMPTY = {"de": "[kein belegter Inhalt]", "en": "[nothing proven]"}
_PAGE = {"de": "S.", "en": "p."}
_UNTITLED = {"de": "Dokument ohne Titel", "en": "Untitled document"}

_ELISION = re.compile(r"\[\s*(?:\.{3}|…)\s*\]|\(\s*(?:\.{3}|…)\s*\)|\.{3,}|…")
# Reference numbers the model wrote itself; only checked ones are printed.
_OWN_NUMBER = re.compile(r"\s?\[\d{1,3}(?:\s?[,;–-]\s?\d{1,3})*\]")
_FIGURE = re.compile(r"\d+(?:[.,:/-]\d+)*")
_BLANK_LINES = re.compile(r"\n\s*\n")
_DROPPED = dict.fromkeys(map(ord, "\"'`´“”„‟‘’‚‛«»‹›*­\u200b‌‍⁠﻿"))
_DASHES = dict.fromkeys(map(ord, "‐‑‒–—―−"), "-")
_TABLE: dict[int, str | None] = {**_DROPPED, **_DASHES}


@dataclass(frozen=True)
class _Passage:
    text: str
    title: str
    source: str
    pages: tuple[int, int] | None
    collection: str

    @property
    def key(self) -> tuple[str, str, str, tuple[int, int] | None]:
        return self.collection, self.source, self.title, self.pages


def _bad(message: str) -> ActionFailure:
    return ActionFailure("invalid_input", message)


def normalise(text: str) -> str:
    """``text`` reduced to what has to agree between a quotation and its source."""
    folded = unicodedata.normalize("NFKC", text.translate(_TABLE)).casefold()
    return " ".join(folded.translate(_TABLE).split())


def _parts(quote: str) -> list[str]:
    """The normalised parts of a quotation, split where words were left out."""
    return [p for p in (normalise(raw) for raw in _ELISION.split(quote)) if p]


def _proves(quote: str) -> bool:
    """Whether a quotation is long enough to prove something."""
    words = [len(part.split()) for part in _parts(quote)]
    return sum(words) >= QUOTE_MIN_WORDS and (len(words) == 1 or min(words) >= PART_MIN_WORDS)


def _figures(text: str) -> list[str]:
    return list(dict.fromkeys(_FIGURE.findall(normalise(text))))


def _whole_words(text: str, start: int, end: int) -> bool:
    before = start == 0 or not (text[start - 1].isalnum() and text[start].isalnum())
    return before and (end == len(text) or not (text[end - 1].isalnum() and text[end].isalnum()))


def _find(text: str, part: str, start: int, stop: int) -> int:
    at = text.find(part, start, stop)
    while at >= 0 and not _whole_words(text, at, at + len(part)):
        at = text.find(part, at + 1, stop)
    return at


def _contains(text: str, parts: list[str]) -> bool:
    """Whether the parts stand in ``text`` in order, at most GAP_MAX apart."""
    first = _find(text, parts[0], 0, len(text))
    while first >= 0:
        end = first + len(parts[0])
        for part in parts[1:]:
            at = _find(text, part, end, min(len(text), end + GAP_MAX + len(part)))
            if at < 0:
                break
            end = at + len(part)
        else:
            return True
        first = _find(text, parts[0], first + 1, len(text))
    return False


# -- input --------------------------------------------------------------------


def _line(value: Any) -> str:
    return " ".join(value.split())[:TITLE_MAX_CHARS] if isinstance(value, str) else ""


def _page(hit: dict[str, Any], payload: dict[str, Any], name: str) -> int | None:
    value = hit.get(name, payload.get(name))
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _passages(value: Any, language: str) -> list[_Passage]:
    """The hits of a search: ``{payload: {text, title, source}, page_start, page_end}``,
    or the same fields without ``payload``."""
    if not isinstance(value, list) or len(value) > PASSAGES_MAX:
        raise _bad(f"passages is a list of at most {PASSAGES_MAX}")
    out: list[_Passage] = []
    size = 0
    for number, hit in enumerate(value, 1):
        payload = hit.get("payload", hit) if isinstance(hit, dict) else None
        text = payload.get("text") if isinstance(payload, dict) else None
        if not isinstance(hit, dict) or not isinstance(payload, dict) or not isinstance(text, str):
            raise _bad(f"passage {number} has no text")
        size += len(text)
        if size > PASSAGES_MAX_CHARS:
            raise _bad(f"passages hold more than {PASSAGES_MAX_CHARS} characters")
        source = _line(payload.get("source"))
        first, last = _page(hit, payload, "page_start"), _page(hit, payload, "page_end")
        out.append(
            _Passage(
                text=normalise(text),
                title=_line(payload.get("title"))
                or source.rstrip("/").rsplit("/", 1)[-1]
                or _UNTITLED[language],
                source=source,
                pages=None if first is None else (first, first if last is None else last),
                collection=_line(hit.get("collection")),
            )
        )
    return out


def _paragraph(value: Any, where: str) -> tuple[str, list[str]]:
    text = value.get("text") if isinstance(value, dict) else None
    if not isinstance(text, str) or len(text) > TEXT_MAX_CHARS:
        raise _bad(f"{where}: text is required, at most {TEXT_MAX_CHARS} characters")
    quotes = value.get("quotes", [])
    if (
        not isinstance(quotes, list)
        or len(quotes) > QUOTES_MAX
        or not all(isinstance(q, str) and len(q) <= QUOTE_MAX_CHARS for q in quotes)
    ):
        raise _bad(
            f"{where}: quotes is a list of at most {QUOTES_MAX} texts"
            f" of at most {QUOTE_MAX_CHARS} characters"
        )
    return _BLANK_LINES.sub("\n", _OWN_NUMBER.sub("", text)).strip(), quotes


def _ordered(sections: dict[str, Any], order: Any) -> dict[str, Any]:
    """The sections as they follow each other in the document. An object has
    no order of its own: a model or a store may hand its fields on in another."""
    if order is None:
        return sections
    if (
        not isinstance(order, list)
        or not all(isinstance(name, str) for name in order)
        or len(set(order)) != len(order)
        or set(order) != set(sections)
    ):
        raise _bad("order names every section once")
    return {name: sections[name] for name in order}


def _sections(value: Any, order: Any) -> dict[str, list[tuple[str, list[str]]]]:
    if not isinstance(value, dict) or not value or len(value) > SECTIONS_MAX:
        raise _bad(f"sections is an object of 1 to {SECTIONS_MAX} lists of paragraphs")
    out: dict[str, list[tuple[str, list[str]]]] = {}
    total = 0
    for name, paragraphs in _ordered(value, order).items():
        if not isinstance(paragraphs, list):
            raise _bad(f"section {name!r} is a list of paragraphs")
        total += len(paragraphs)
        if total > PARAGRAPHS_MAX:
            raise _bad(f"more than {PARAGRAPHS_MAX} paragraphs")
        out[str(name)] = [
            _paragraph(p, f"section {name!r}, paragraph {i}") for i, p in enumerate(paragraphs, 1)
        ]
    return out


# -- result -------------------------------------------------------------------


def _pages(pages: tuple[int, int] | None, language: str) -> str:
    if pages is None:
        return ""
    first, last = pages
    return f"{_PAGE[language]} {first}" + (f"–{last}" if last > first else "")


class _Sources:
    """The sources in the order they are first cited."""

    def __init__(self, passages: list[_Passage], language: str) -> None:
        self._passages = passages
        self._language = language
        self._numbers: dict[tuple[str, str, str, tuple[int, int] | None], int] = {}
        self.listed: list[dict[str, Any]] = []

    def find(self, quote: str) -> _Passage | None:
        """The first passage, the best hit, that holds the quotation."""
        parts = _parts(quote)
        if not parts:
            return None
        return next((p for p in self._passages if _contains(p.text, parts)), None)

    def number(self, passage: _Passage) -> int:
        if passage.key not in self._numbers:
            self._numbers[passage.key] = len(self.listed) + 1
            pages = _pages(passage.pages, self._language)
            self.listed.append(
                {
                    "number": len(self.listed) + 1,
                    "title": passage.title,
                    "pages": pages,
                    "label": f"{passage.title}, {pages}" if pages else passage.title,
                    "source": passage.source,
                }
            )
        return self._numbers[passage.key]


def cite(
    sections: Any,
    passages: Any,
    *,
    order: Any = None,
    language: str = "de",
    unsupported: str = "error",
) -> dict[str, Any]:
    """The texts per section with source numbers, the sources, and every
    paragraph without support with the quotations and figures not found.

    ``plain`` holds the same sections for a reader outside: the supported
    paragraphs alone, without numbers and marks, whatever ``unsupported`` says.
    A section without one is empty."""
    if language not in LANGUAGES:
        raise _bad("unknown language")
    if unsupported not in UNSUPPORTED:
        raise _bad("unsupported is error, mark or drop")
    sources = _Sources(_passages(passages, language), language)
    texts: dict[str, str] = {}
    plain: dict[str, str] = {}
    open_: list[dict[str, Any]] = []
    count = 0
    for name, paragraphs in _sections(sections, order).items():
        written: list[str] = []
        supported: list[str] = []
        for position, (text, quotes) in enumerate(paragraphs, 1):
            if not text:
                continue
            count += 1
            found = [(quote, sources.find(quote)) for quote in quotes]
            missing = [quote for quote, passage in found if passage is None]
            known = {f for _, p in found if p is not None for f in _figures(p.text)}
            figures = [f for f in _figures(text) if f not in known]
            if any(_proves(q) for q in quotes) and not missing and not figures:
                numbers = dict.fromkeys(sources.number(p) for _, p in found if p is not None)
                written.append(text + " " + "".join(f"[{n}]" for n in numbers))
                supported.append(text)
                continue
            open_.append(
                {
                    "section": name,
                    "paragraph": position,
                    "text": text,
                    "not_found": missing,
                    "figures": figures,
                }
            )
            if unsupported == "mark":
                written.append(f"{text} {_NO_SOURCE[language]}")
        if not written and unsupported == "mark":
            # A heading with nothing below it is overlooked.
            written.append(_EMPTY[language])
        texts[name] = "\n\n".join(written)
        plain[name] = "\n\n".join(supported)
    if open_ and unsupported == "error":
        places = ", ".join(f"{o['section']} {o['paragraph']}" for o in open_[:20])
        raise _bad(f"{len(open_)} of {count} paragraphs have no proven source: {places}")
    return {
        "texts": texts,
        "plain": plain,
        "sources": sources.listed,
        "unsupported": open_,
        "supported": count - len(open_),
        "paragraphs": count,
    }
