"""Sources of a text a model wrote (ADR 0217): a quotation counts only when
its words stand in a passage; everything else is refused, marked or dropped."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

from papaia_flow_providers import cited_text, docs
from papaia_flow_providers.cited_text import cite
from papaia_flow_sdk import ActionFailure

TERM = "The minimum term is 24 months. It is extended by 12 months unless notice is given."


def hit(text: str, title: str | None = "Contract", page: int | None = 3, **more: Any) -> Any:
    out: dict[str, Any] = {
        "id": 1,
        "score": 0.5,
        "collection": "sales",
        "payload": {"text": text, "title": title, "source": "contracts/frame.pdf"},
        **more,
    }
    if page is not None:
        out |= {"page_start": page, "page_end": page}
    return out


def one(quote: str, passages: list[Any] | None = None, **options: Any) -> dict[str, Any]:
    sections = {"scope": [{"text": "It runs two years.", "quotes": [quote]}]}
    options.setdefault("unsupported", "mark")
    return cite(sections, [hit(TERM)] if passages is None else passages, **options)


def test_a_found_quotation_gives_a_numbered_source_with_its_page() -> None:
    assert one("minimum term is 24 months", language="en") == {
        "texts": {"scope": "It runs two years. [1]"},
        "plain": {"scope": "It runs two years."},
        "sources": [
            {
                "number": 1,
                "title": "Contract",
                "pages": "p. 3",
                "label": "Contract, p. 3",
                "source": "contracts/frame.pdf",
            }
        ],
        "unsupported": [],
        "supported": 1,
        "paragraphs": 1,
    }


@pytest.mark.parametrize(
    "quote",
    [
        "MINIMUM  term\nis 24 months",
        "“minimum term is 24 months”",
        "**minimum term** is 24 months",
        "mini­mum term is 24 months",
        "The minimum term ... extended by 12 months",
        "The minimum term […] extended by 12 months",
    ],
)
def test_the_way_of_writing_does_not_matter(quote: str) -> None:
    assert one(quote)["supported"] == 1


@pytest.mark.parametrize(
    "quote",
    [
        "minimum term is 36 months",  # another number
        "minimum term is not 24 months",  # a negation
        "minimum term is 24 month",  # half a word
        "extended by 12 months ... The minimum term",  # another order
        "...",
        "",
    ],
)
def test_other_words_are_no_source(quote: str) -> None:
    result = one(quote)
    assert result["texts"] == {"scope": "It runs two years. [ohne Beleg]"}
    assert result["sources"] == []
    assert result["unsupported"] == [
        {
            "section": "scope",
            "paragraph": 1,
            "text": "It runs two years.",
            "not_found": [quote],
            "figures": [],
        }
    ]


def test_parts_of_a_quotation_stand_close_together() -> None:
    near = "The minimum term is long. " + "x " * 200 + "It is extended by a year."
    far = "The minimum term is long. " + "x " * 400 + "It is extended by a year."
    quote = "The minimum term ... extended by a year"
    assert one(quote, [hit(near)])["supported"] == 1
    assert one(quote, [hit(far)])["supported"] == 0


def test_one_wrong_quotation_makes_the_paragraph_unsupported() -> None:
    sections = {"s": [{"text": "T", "quotes": ["minimum term is 24 months", "free of any charge"]}]}
    result = cite(sections, [hit(TERM)], unsupported="mark")
    assert result["supported"] == 0
    assert result["sources"] == []
    assert result["unsupported"][0]["not_found"] == ["free of any charge"]


@pytest.mark.parametrize("quote", ["24 months", "The ... months ... notice is given"])
def test_a_short_quotation_proves_nothing_alone_but_does_no_harm(quote: str) -> None:
    alone = one(quote)
    assert alone["supported"] == 0
    assert alone["unsupported"][0]["not_found"] == []
    both = {"s": [{"text": "T.", "quotes": [quote, "minimum term is 24 months"]}]}
    assert cite(both, [hit(TERM)])["texts"] == {"s": "T. [1]"}
    invented = {"s": [{"text": "T.", "quotes": ["for free", "minimum term is 24 months"]}]}
    assert cite(invented, [hit(TERM)], unsupported="mark")["supported"] == 0


def test_a_paragraph_without_quotations_is_unsupported() -> None:
    result = cite({"s": [{"text": "We are the best."}]}, [hit(TERM)], unsupported="mark")
    assert result["texts"] == {"s": "We are the best. [ohne Beleg]"}


@pytest.mark.parametrize(
    ("text", "figures"),
    [
        ("It runs 24 months and then 12 more.", []),
        ("It runs 36 months.", ["36"]),
        ("It costs 1.250,00 euros over 24 months.", ["1.250,00"]),
        ("It ends on 2026-12-31.", ["2026-12-31"]),
        ("It runs 2 months.", ["2"]),  # not the 2 of 24
    ],
)
def test_a_figure_has_to_stand_in_the_cited_passage(text: str, figures: list[str]) -> None:
    """A true quotation does not carry a wrong figure next to it."""
    sections = {"s": [{"text": text, "quotes": ["minimum term is 24 months"]}]}
    other = hit("Another contract costs 1.250,00 euros over 36 months until 2026-12-31.", "Other")
    result = cite(sections, [hit(TERM), other], unsupported="mark")
    assert [o["figures"] for o in result["unsupported"]] == ([figures] if figures else [])


def test_unsupported_paragraphs_stop_the_step_by_default() -> None:
    fine = {"text": "Fine.", "quotes": ["minimum term is 24 months"]}
    sections = {"scope": [fine, {"text": "?"}]}
    with pytest.raises(ActionFailure, match=r"1 of 2 paragraphs .* scope 2") as failure:
        cite(sections, [hit(TERM)])
    assert failure.value.error_class == "invalid_input"


def test_dropped_paragraphs_are_still_reported() -> None:
    sections = {"s": [{"text": "Good.", "quotes": ["minimum term is 24 months"]}, {"text": "Bad."}]}
    result = cite(sections, [hit(TERM)], unsupported="drop")
    assert result["texts"] == {"s": "Good. [1]"}
    assert [o["text"] for o in result["unsupported"]] == ["Bad."]


def test_sources_are_numbered_once_across_sections() -> None:
    passages = [hit(TERM), hit("Work is done on site by two people.", "Handbook", 8)]
    sections = {
        "a": [{"text": "A.", "quotes": ["Work is done on site"]}],
        "b": [
            {"text": "B.", "quotes": ["minimum term is 24 months", "on site by two people"]},
            {"text": "C.", "quotes": ["extended by 12 months unless"]},
        ],
    }
    result = cite(sections, passages)
    assert result["texts"] == {"a": "A. [1]", "b": "B. [2][1]\n\nC. [2]"}
    assert [s["label"] for s in result["sources"]] == ["Handbook, S. 8", "Contract, S. 3"]


def test_the_order_of_the_document_decides_the_numbers() -> None:
    passages = [hit(TERM), hit("Work is done on site by two people.", "Handbook", 8)]
    sections = {
        "approach": [{"text": "A.", "quotes": ["Work is done on site"]}],
        "scope": [{"text": "S.", "quotes": ["minimum term is 24 months"]}],
    }
    result = cite(sections, passages, order=["scope", "approach"])
    assert result["texts"] == {"scope": "S. [1]", "approach": "A. [2]"}
    for wrong in (["scope"], ["scope", "scope"], ["scope", "approach", "x"], "scope", [1, 2]):
        with pytest.raises(ActionFailure, match="order names every section once"):
            cite(sections, passages, order=wrong)


def test_numbers_the_model_wrote_itself_are_removed() -> None:
    sections = {"s": [{"text": "True [7]. Also [1, 2] true.\n\nEnd", "quotes": [TERM]}]}
    assert cite(sections, [hit(TERM)])["texts"] == {"s": "True. Also true.\nEnd [1]"}


def test_titles_and_pages_fall_back() -> None:
    def label(passage: Any, language: str = "de") -> str:
        result = one("minimum term is 24 months", [passage], language=language)
        return str(result["sources"][0]["label"])

    assert label(hit(TERM, title=None, page=None)) == "frame.pdf"
    assert label({**hit(TERM), "page_end": 5}) == "Contract, S. 3–5"
    assert label({"text": TERM}) == "Dokument ohne Titel"
    assert label({"text": TERM}, "en") == "Untitled document"
    assert label({"text": TERM, "title": "Flat\n title", "page_start": 2}) == "Flat title, S. 2"


def test_an_empty_section_stays_empty() -> None:
    sections = {"scope": [], "approach": [{"text": "  "}]}
    for unsupported in ("error", "drop"):
        result = cite(sections, [], unsupported=unsupported)
        assert result["texts"] == {"scope": "", "approach": ""}
        assert result["paragraphs"] == 0


def test_mark_makes_an_empty_section_visible() -> None:
    sections = {"scope": [], "approach": [{"text": "  "}]}
    result = cite(sections, [], unsupported="mark")
    assert set(result["texts"].values()) == {"[kein belegter Inhalt]"}
    assert result["supported"] == 0
    english = cite(sections, [], unsupported="mark", language="en")
    assert set(english["texts"].values()) == {"[nothing proven]"}


@pytest.mark.parametrize("unsupported", ["mark", "drop"])
def test_the_plain_texts_hold_the_proven_paragraphs_alone(unsupported: str) -> None:
    sections = {
        "scope": [
            {"text": "It runs two years. [7]", "quotes": ["minimum term is 24 months"]},
            {"text": "We are the best.", "quotes": []},
            {"text": "It runs 36 months.", "quotes": ["minimum term is 24 months"]},
            {"text": "It ends by itself.", "quotes": ["minimum term is 24 months"]},
        ],
        "approach": [{"text": "We are fast.", "quotes": []}],
    }
    result = cite(sections, [hit(TERM)], unsupported=unsupported)
    assert result["plain"] == {
        "scope": "It runs two years.\n\nIt ends by itself.",
        "approach": "",
    }


@pytest.mark.parametrize(
    ("sections", "passages", "message"),
    [
        (None, [], "sections is an object"),
        ({}, [], "sections is an object"),
        ({"s": "text"}, [], "list of paragraphs"),
        ({"s": ["text"]}, [], "text is required"),
        ({"s": [{"text": "x" * (cited_text.TEXT_MAX_CHARS + 1)}]}, [], "text is required"),
        ({"s": [{"text": "x", "quotes": "y"}]}, [], "quotes is a list"),
        ({"s": [{"text": "x", "quotes": [1]}]}, [], "quotes is a list"),
        ({"s": [{"text": "x"}] * (cited_text.PARAGRAPHS_MAX + 1)}, [], "paragraphs"),
        ({"s": []}, None, "passages is a list"),
        ({"s": []}, [{"payload": {}}], "passage 1 has no text"),
        ({"s": []}, ["x"], "passage 1 has no text"),
        ({"s": []}, [{"text": "x"}] * (cited_text.PASSAGES_MAX + 1), "passages is a list"),
        ({"s": []}, [{"text": "x" * (cited_text.PASSAGES_MAX_CHARS + 1)}], "characters"),
    ],
)
def test_input_of_another_shape_is_refused(sections: Any, passages: Any, message: str) -> None:
    with pytest.raises(ActionFailure, match=message) as failure:
        cite(sections, passages)
    assert failure.value.error_class == "invalid_input"


def test_the_action_takes_the_declared_input() -> None:
    data = {
        "sections": {"s": [{"text": "T.", "quotes": ["minimum term is 24 months"]}]},
        "passages": [hit(TERM)],
    }
    assert asyncio.run(docs.check_sources(data))["texts"] == {"s": "T. [1]"}
    for wrong in ({"language": "fr"}, {"unsupported": "hide"}):
        with pytest.raises(ActionFailure, match="unknown language|unsupported is"):
            asyncio.run(docs.check_sources(data | wrong))
