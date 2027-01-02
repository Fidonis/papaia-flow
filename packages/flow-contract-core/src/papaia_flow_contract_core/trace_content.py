"""The content of a span in debug, judged before it is kept (ADR 0242).

Content leaves Flow here, so a text is judged when it is put into a span
(:func:`judge`) and the whole span once more right before it is sent
(:meth:`Content.withheld`). What may not be shown is replaced by the notice of
the trace contract, which names its level; the text itself is gone then.

A text has the data class of where it came from (:class:`Origin`); None is a
class nobody knows, and such a text is replaced. ``before``: it is, or may be,
from before the release of debug.

``papaia.data_class`` names the highest class of what is still shown or, with
nothing left, of what was replaced. It is left out when one of those is not
known. ``papaia.redaction.reason`` names the first reason that applies.
"""

from __future__ import annotations

from collections.abc import Collection, Mapping
from dataclasses import dataclass

CLASSES = (
    "public",
    "internal",
    "partner_contact",
    "personal",
    "employee",
    "confidential",
    "special",
    "professional_secret",
)
# A release of debug in Flow shows nothing above it.
MAX_CLASS = "internal"

INPUT, OUTPUT = "gen_ai.input.messages", "gen_ai.output.messages"
ARGUMENTS, RESULT = "gen_ai.tool.call.arguments", "gen_ai.tool.call.result"
FIELDS = frozenset({INPUT, OUTPUT, ARGUMENTS, RESULT})
DATA_CLASS, REASON = "papaia.data_class", "papaia.redaction.reason"
# Characters of one field; a longer one is no field of the contract.
LIMIT = 65_536

EXCLUDED, HALTED, NO_RELEASE, TOO_HIGH = "excluded", "halted", "no_release", "data_class"

_NOTICE = (
    "Hier ist etwas passiert. Der Inhalt wird wegen der Vertraulichkeitsstufe „{level}“ nicht"
    " angezeigt."
)
_LEVELS = {
    "public": "öffentlich",
    "internal": "intern",
    "partner_contact": "Geschäftskontakt",
    "personal": "persönlich",
    "employee": "Beschäftigtendaten",
    "confidential": "vertraulich",
    "special": "besondere Kategorie",
    "professional_secret": "Berufsgeheimnis",
}


def notice(data_class: str | None) -> str:
    return _NOTICE.format(level=_LEVELS.get(data_class or "", "unbekannt"))


def known(value: object) -> str | None:
    """A class of the scale, else None."""
    return value if isinstance(value, str) and value in CLASSES else None


def highest(classes: Collection[str | None]) -> str | None:
    """The highest of ``classes``; None when one is not known or there is none."""
    found = [known(c) for c in classes]
    if not found or None in found:
        return None
    return max((c for c in found if c is not None), key=CLASSES.index)


@dataclass(frozen=True)
class Origin:
    data_class: str | None
    before: bool = False


NOT_KNOWN = Origin(None, before=True)


def _refused(origin: Origin) -> str:
    if origin.before:
        return NO_RELEASE
    data_class = known(origin.data_class)
    if data_class is None or CLASSES.index(data_class) > CLASSES.index(MAX_CLASS):
        return TOO_HIGH
    return ""


@dataclass(frozen=True)
class Content:
    """The content fields of a span as they may be sent. ``level``: the highest
    class of all of it, also of what is replaced."""

    fields: Mapping[str, str]
    data_class: str | None
    reason: str
    level: str | None

    @property
    def size(self) -> int:
        """Bytes, as an upper bound of the characters that need more than one."""
        return sum(len(text.encode("utf-8", "replace")) for text in self.fields.values())

    def withheld(self, reason: str) -> Content:
        """Nothing of it: every field is the notice."""
        gone = dict.fromkeys(self.fields, notice(self.level))
        return Content(gone, self.level, reason, self.level)

    @property
    def attributes(self) -> dict[str, str]:
        rest = {DATA_CLASS: self.data_class or "", REASON: self.reason}
        return {**self.fields, **{key: value for key, value in rest.items() if value}}


def judge(
    texts: Mapping[str, tuple[str, Origin]], replaced: Collection[str] = ()
) -> Content | None:
    """The content of a span from its fields and where each came from.
    ``replaced``: fields in which a part is a notice already."""
    if not texts:
        return None
    if not texts.keys() <= FIELDS:
        raise ValueError("not a content field of the trace contract")
    refused = {key: _refused(origin) for key, (_, origin) in texts.items()}
    classes = {key: known(origin.data_class) for key, (_, origin) in texts.items()}
    level = highest(list(classes.values()))
    shown = [classes[key] for key, why in refused.items() if not why]
    fields = {
        key: text if not refused[key] else notice(classes[key] if shown else level)
        for key, (text, _) in texts.items()
    }
    reasons = set(refused.values()) | ({TOO_HIGH} if set(replaced) & texts.keys() else set())
    reason = next((r for r in (NO_RELEASE, TOO_HIGH) if r in reasons), "")
    return Content(fields, highest(shown) if shown else level, reason, level)
