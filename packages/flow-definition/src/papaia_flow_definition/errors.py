"""Validation findings with stable codes and positions (FA-14, FA-30)."""

from __future__ import annotations

from dataclasses import asdict, dataclass


@dataclass(frozen=True)
class Issue:
    """One finding. ``path`` is a JSON Pointer into the definition; ``line`` and
    ``column`` are 1-based positions in the YAML text."""

    code: str
    path: str
    line: int
    column: int
    message: str

    def to_dict(self) -> dict[str, object]:
        return asdict(self)


class DefinitionError(Exception):
    """Raised when a definition cannot be read at all (YAML level)."""

    def __init__(self, issue: Issue) -> None:
        super().__init__(f"{issue.code}: {issue.message} (line {issue.line})")
        self.issue = issue
