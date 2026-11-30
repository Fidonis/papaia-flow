"""Released children for the check of the sources of an answer (ADR 0121,
amendments).

A workflow that answers its webhook caller takes data only from sources at
or below the class of the answer, subflows included with their own sources.
The release analysis reads a child's definition from
``Environment.definitions``; this module fills it from the deployments of
the installation before a plan, for definitions with an ``answer@1`` step
only, at most :data:`SUBFLOW_SOURCE_DEPTH` levels deep. A child that is not
found stays unknown and is refused by the analysis.
"""

from __future__ import annotations

import dataclasses
from typing import Any

import asyncpg

from papaia_flow_definition.errors import DefinitionError
from papaia_flow_definition.strict_yaml import load
from papaia_flow_definition.walk import iter_steps
from papaia_flow_release.capabilities import SUBFLOW_SOURCE_DEPTH
from papaia_flow_release.environment import Environment

ANSWER_STEP = "answer@1"


def _children(text: str, env: Environment) -> set[str]:
    """Definition digests of the subflows ``text`` calls."""
    try:
        data = load(text).data
    except DefinitionError:
        return set()
    out: set[str] = set()
    for ref in iter_steps(data):
        step: dict[str, Any] = ref.step
        if str(step.get("type", "")).split("@", 1)[0] != "subflow":
            continue
        digest = step.get("digest")
        if not isinstance(digest, str):
            digest = env.subflows.get((str(step.get("workflow")), str(step.get("channel"))))
        if isinstance(digest, str):
            out.add(digest)
    return out


async def environment_for(pool: asyncpg.Pool, env: Environment, text: str) -> Environment:
    """``env`` with the definitions of the children of ``text``, when
    ``text`` answers a caller; else ``env`` as it is."""
    if ANSWER_STEP not in text:
        return env
    found: dict[str, str] = dict(env.definitions)
    level = _children(text, env)
    for _ in range(SUBFLOW_SOURCE_DEPTH):
        wanted = sorted(level - set(found))
        if not wanted:
            break
        rows = await pool.fetch(
            "SELECT DISTINCT ON (definition_digest) definition_digest, definition"
            " FROM flow_api.deployments WHERE definition_digest = ANY($1::text[])"
            " ORDER BY definition_digest, id",
            wanted,
        )
        level = set()
        for row in rows:
            found[row["definition_digest"]] = row["definition"]
            level |= _children(row["definition"], env)
    return dataclasses.replace(env, definitions=found)
