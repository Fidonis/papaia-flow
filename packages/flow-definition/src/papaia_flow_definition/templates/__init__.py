"""Templates of the reference cases R1 to R8, A1 to A12 and X1 (FA-03, FA-29).

Each template is a directory ``<case>-<name>`` with the definition
``workflow.yaml`` and the regression file ``regression.yaml`` (format
``flow.regression/1``, replayed by ``papaia_flow_interpreter.regression``).
Connections, roles and identities in a template are placeholders that an
installation replaces; nothing in them names a host or holds a secret (AR-12).
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).parent


@dataclass(frozen=True)
class Template:
    case: str  # R1 to R8, A1 to A12, X1
    directory: str
    workflow: str
    regression: dict[str, Any]


def templates() -> list[Template]:
    """All templates, ordered by directory name."""
    out = []
    for directory in sorted(p for p in ROOT.iterdir() if (p / "workflow.yaml").is_file()):
        out.append(
            Template(
                case=directory.name.split("-", 1)[0].upper(),
                directory=directory.name,
                workflow=(directory / "workflow.yaml").read_text("utf-8"),
                regression=yaml.safe_load((directory / "regression.yaml").read_text("utf-8")),
            )
        )
    return out
