"""The installation's co-determination policy (ADR 0073).

``FLOW_CODETERMINATION_FILE`` names a TOML file with one table
``[codetermination]`` in the form of the ``works_council`` block of a papaia
Studio preset (``enabled``, ``allowed``, ``case_by_case``, ``forbidden``).
Without the variable the installation has no works council; Studio's
mandatory forbidden purposes apply anyway. A file that cannot be read or that
breaks a rule stops the service at start.
"""

from __future__ import annotations

import tomllib
from collections.abc import Mapping
from pathlib import Path

from papaia_flow_definition.compliance import Codetermination, PolicyError

ENV = "FLOW_CODETERMINATION_FILE"


def codetermination_from(env: Mapping[str, str]) -> Codetermination:
    path = env.get(ENV, "").strip()
    if not path:
        return Codetermination()
    try:
        raw = tomllib.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError) as exc:
        raise PolicyError(f"{ENV}: {exc}") from exc
    unknown = set(raw) - {"codetermination"}
    if unknown or not isinstance(raw.get("codetermination"), dict):
        raise PolicyError(f"{ENV}: exactly one table [codetermination] expected")
    return Codetermination.from_mapping(raw["codetermination"])
