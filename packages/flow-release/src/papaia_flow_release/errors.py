"""Findings of the release checks."""

from __future__ import annotations

from dataclasses import asdict, dataclass


@dataclass(frozen=True)
class ReleaseIssue:
    """``path`` is a JSON Pointer into the definition."""

    code: str
    path: str
    message: str

    def to_dict(self) -> dict[str, str]:
        return asdict(self)
