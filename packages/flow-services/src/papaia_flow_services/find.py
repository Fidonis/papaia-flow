"""``find_workflows`` v2: the find contract shared with papaia Studio's
``find_apps`` (roadmap item 13, ADR 0070, KM-11).

The knowledge map holds one delegating entry for Flow; the caller asks this
tool with their own token. The answer is compared with the caller's rights
before it is built: only workflows the caller may see are described.

Shared with ``find_apps`` (format ``papaia.find/1``):

* input ``purpose`` (3 to 500 characters after collapsing white space) and
  ``limit`` (1 to 25, default 10);
* output ``{format, items, note}``; every item has ``name``, ``purpose``,
  ``team``, ``link`` and ``score`` (0 to 1, three decimals).

Flow adds the author's ``title`` and ``labels`` and the KM-11 labels per item:
``invocation`` (trigger types), ``asynchronous``, ``approval_step``,
``input_schema``, and ``may_start``.
"""

from __future__ import annotations

import re
from typing import Any, Final

FORMAT: Final = "papaia.find/1"
FIND_MAX: Final = 25
FIND_DEFAULT: Final = 10
PURPOSE_MIN: Final = 3
PURPOSE_MAX: Final = 500
NOTE: Final = (
    "Only workflows you may see are compared. Start one with run_workflow if may_start is"
    " true; otherwise ask the team of its folder."
)
# Trigger types whose input schema a caller fills in, most direct first.
_INPUT_TRIGGERS: Final = ("mcp", "manual", "api", "form")
_WORD = re.compile(r"\w+")
_TERM_MIN: Final = 3
_STEM_MIN: Final = 4


class FindError(ValueError):
    """A request outside the contract bounds."""


def _type(step: Any) -> str:
    raw = step.get("type") if isinstance(step, dict) else None
    return raw.split("@", 1)[0] if isinstance(raw, str) else ""


def _has_approval(node: Any) -> bool:
    if isinstance(node, dict):
        if _type(node) == "approval":
            return True
        return any(_has_approval(v) for v in node.values())
    if isinstance(node, list):
        return any(_has_approval(v) for v in node)
    return False


def describe(data: dict[str, Any], *, may_start: bool) -> dict[str, Any]:
    """One item of the answer, from a parsed definition. Nothing internal
    (digests, identities, authors) is taken over."""
    meta = data.get("metadata", {})
    spec = data.get("spec", {})
    triggers = [t for t in spec.get("triggers", []) if isinstance(t, dict)]
    kinds: list[str] = []
    for t in triggers:
        kind = _type(t)
        if kind and kind not in kinds:
            kinds.append(kind)
    schema = None
    for wanted in _INPUT_TRIGGERS:
        hit = next((t for t in triggers if _type(t) == wanted and "input_schema" in t), None)
        if hit is not None:
            schema = hit["input_schema"]
            break
    return {
        "name": meta.get("name"),
        "title": meta.get("title"),
        "purpose": meta.get("description"),
        "team": meta.get("folder"),
        "labels": meta.get("labels") or {},
        # No person-facing page of a workflow exists yet; the shared
        # contract allows ``null``.
        "link": None,
        "invocation": kinds,
        # A run is started and then read with get_run; no call waits for the end.
        "asynchronous": True,
        "approval_step": _has_approval(spec.get("steps", [])),
        "input_schema": schema,
        "may_start": may_start,
    }


def check(purpose: str, limit: int) -> str:
    """The cleaned purpose; raises :class:`FindError` outside the bounds."""
    cleaned = " ".join(str(purpose).split())
    if not PURPOSE_MIN <= len(cleaned) <= PURPOSE_MAX:
        raise FindError(f"Describe the purpose in {PURPOSE_MIN} to {PURPOSE_MAX} characters.")
    if not 1 <= limit <= FIND_MAX:
        raise FindError(f"The limit must be between 1 and {FIND_MAX}.")
    return cleaned


def _haystack(item: dict[str, Any]) -> list[str]:
    labels = item.get("labels") or {}
    parts = (item["name"], item["title"], item["purpose"], *labels.values())
    text = " ".join(str(v) for v in parts if v)
    return _WORD.findall(text.replace("-", " ").replace("_", " ").lower())


def _matches(term: str, words: list[str]) -> bool:
    # A stem catches plural and inflected forms and parts of compound words
    # ("purchases" finds "purchase", "freigabe" finds "bestellfreigabe").
    stem = term[: max(_STEM_MIN, len(term) - 2)]
    return any(stem in w for w in words)


def rank(items: list[dict[str, Any]], purpose: str, limit: int) -> list[dict[str, Any]]:
    """Items that match the purpose, best first, with ``score``."""
    cleaned = check(purpose, limit)
    terms = list(dict.fromkeys(t for t in _WORD.findall(cleaned.lower()) if len(t) >= _TERM_MIN))
    if not terms:
        return []
    scored = []
    for item in items:
        hits = sum(1 for t in terms if _matches(t, _haystack(item)))
        if hits:
            out = dict(item)
            out["score"] = round(hits / len(terms), 3)
            scored.append(out)
    scored.sort(key=lambda i: (-i["score"], str(i["name"])))
    return scored[:limit]
