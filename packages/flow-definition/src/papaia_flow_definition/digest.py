"""Definition digest (AR-10) and behaviour digest (AR-66).

Canonical form: the strictly parsed data as JSON with sorted keys, no
whitespace, UTF-8 without escaping. Comments, key order, quoting and layout of
the YAML text are not part of it. The digest is ``sha256:<hex>`` over the
canonical form.

The behaviour digest is the digest of the canonical form without the fields
listed in :data:`papaia_flow_definition.schema.NON_BEHAVIOURAL`; that list is
part of the JSON Schema and closed.
"""

from __future__ import annotations

import copy
import hashlib
import json
from typing import Any

from papaia_flow_definition.schema import NON_BEHAVIOURAL
from papaia_flow_definition.walk import iter_steps, iter_triggers


def canonical_json(data: Any) -> bytes:
    return json.dumps(
        data, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False
    ).encode("utf-8")


def _sha(data: Any) -> str:
    return "sha256:" + hashlib.sha256(canonical_json(data)).hexdigest()


def definition_digest(data: Any) -> str:
    return _sha(data)


def _drop(node: Any, relative: str) -> None:
    parts = relative.strip("/").split("/")
    for part in parts[:-1]:
        if not isinstance(node, dict) or part not in node:
            return
        node = node[part]
    if isinstance(node, dict):
        node.pop(parts[-1], None)


def behaviour_view(data: Any) -> Any:
    """The data without non-behavioural fields."""
    reduced = copy.deepcopy(data)
    steps = iter_steps(reduced)
    triggers = iter_triggers(reduced)
    for entry in NON_BEHAVIOURAL:
        scope, _, relative = entry.rpartition(":")
        if scope == "step":
            for ref in steps:
                _drop(ref.step, relative)
        elif scope == "trigger":
            for trigger, _pointer in triggers:
                _drop(trigger, relative)
        else:
            _drop(reduced, relative)
    return reduced


def behaviour_digest(data: Any) -> str:
    return _sha(behaviour_view(data))
