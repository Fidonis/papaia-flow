"""Redaction of the values of secret form fields (FLO-53-A6).

A field of a form (``form@1``, FLO-10) whose property in the ``input_schema``
carries ``writeOnly: true`` is "geheim": the run works with its value, but
no view of the run shows it afterwards. The API redacts the value wherever
it shows a run - the run view (input, output, the outputs and errors of the
steps), the journal and the audit trail of the run - however a step passed
it on: every string that holds the value has it replaced by :data:`MARK`.

A value shorter than :data:`SUBSTRING_MIN` characters is redacted only where
it is the whole string; a part of another text is left, since such a short
value would blank out unrelated text (and it is no secret worth the name).
"""

from __future__ import annotations

from collections.abc import Collection, Mapping
from typing import Any, Final

MARK: Final = "[geheim]"
SUBSTRING_MIN: Final = 4


def secret_values(start: Any, names: Collection[str]) -> set[str]:
    """The values of the fields ``names`` in the trigger data of a run start."""
    if not names or not isinstance(start, Mapping):
        return set()
    data = start.get("data")
    if not isinstance(data, Mapping):
        return set()
    out = set()
    for name in names:
        value = data.get(name)
        if isinstance(value, bool) or not isinstance(value, str | int | float):
            continue
        text = str(value)
        if text:
            out.add(text)
    return out


def _text(text: str, values: Collection[str]) -> str:
    if text in values:
        return MARK
    for value in values:
        if len(value) >= SUBSTRING_MIN and value in text:
            text = text.replace(value, MARK)
    return text


def _walk(value: Any, values: Collection[str]) -> Any:
    if isinstance(value, str):
        return _text(value, values)
    if isinstance(value, bool) or value is None:
        return value
    if isinstance(value, int | float):
        return MARK if str(value) in values else value
    if isinstance(value, Mapping):
        return {k: _walk(v, values) for k, v in value.items()}
    if isinstance(value, list | tuple):
        return [_walk(v, values) for v in value]
    return value


def redact(value: Any, values: Collection[str]) -> Any:
    """A copy of ``value`` with every secret of ``values`` replaced by
    :data:`MARK`; keys of mappings are names, never values, and stay."""
    if not values:
        return value
    # The longest first: a value inside another one does not split it.
    ordered = sorted(values, key=len, reverse=True)
    return _walk(value, ordered)
