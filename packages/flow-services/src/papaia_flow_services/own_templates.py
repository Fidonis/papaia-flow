"""Own templates of the installation (ADR 0189).

A template is the signed bundle of the active version of a workflow, saved
by an admin of its folder and offered to every author in the gallery. A
draft made from it is the root definition under the new name, folder and
title, without the test data of its steps (ADR 0185); it goes the way of
every draft.
"""

from __future__ import annotations

import copy
import json
from collections.abc import Mapping
from typing import Any

import asyncpg
import yaml

from papaia_flow_definition.strict_yaml import load
from papaia_flow_definition.walk import iter_steps

TITLE_MAX = 120
DESCRIPTION_MAX = 500
# Templates shown in the gallery; older ones are not listed.
LISTED_MAX = 200
TEST_DATA = "test_output"


class TemplateTakenError(Exception):
    """The same bundle is a template already."""


def without_test_data(data: Mapping[str, Any]) -> dict[str, Any]:
    """``data`` without the test data of its steps."""
    out: dict[str, Any] = json.loads(json.dumps(copy.deepcopy(dict(data))))
    for ref in iter_steps(out):
        ui = ref.step.get("ui")
        if isinstance(ui, dict) and TEST_DATA in ui:
            del ui[TEST_DATA]
            if not ui:
                del ref.step["ui"]
    return out


def draft_text(definition: str, metadata: Mapping[str, str]) -> str:
    """The definition of a draft from a template: name, folder and title of
    ``metadata``, the rest as in the template, without test data."""
    data = without_test_data(load(definition).data)
    data["metadata"] = {**data.get("metadata", {}), **metadata}
    return yaml.safe_dump(data, sort_keys=False, allow_unicode=True, width=1000)


def root_definition(document: Mapping[str, Any]) -> str:
    """The definition of the workflow itself in a bundle document."""
    root = next(d for d in document["content"]["definitions"] if d["role"] == "root")
    return str(root["definition"])


async def save(  # noqa: PLR0913 - the facts of one template
    pool: asyncpg.Pool,
    *,
    title: str,
    description: str,
    folder: str,
    workflow: str,
    version: str,
    saved_by: str,
    bundle: str,
    bundle_digest: str,
) -> int:
    try:
        ident: int = await pool.fetchval(
            "INSERT INTO flow_api.templates (title, description, folder, workflow, version,"
            " saved_by, bundle, bundle_digest) VALUES ($1, $2, $3, $4, $5, $6, $7, $8)"
            " RETURNING id",
            title,
            description,
            folder,
            workflow,
            version,
            saved_by,
            bundle,
            bundle_digest,
        )
    except asyncpg.UniqueViolationError as exc:
        raise TemplateTakenError(bundle_digest) from exc
    return ident


async def listed(pool: asyncpg.Pool) -> list[dict[str, Any]]:
    rows = await pool.fetch(
        "SELECT id, title, description, folder, workflow, version, saved_by, bundle"
        " FROM flow_api.templates ORDER BY id DESC LIMIT $1",
        LISTED_MAX,
    )
    return [dict(r) for r in rows]


async def one(pool: asyncpg.Pool, ident: int) -> dict[str, Any] | None:
    row = await pool.fetchrow("SELECT * FROM flow_api.templates WHERE id = $1", ident)
    return None if row is None else dict(row)


async def remove(pool: asyncpg.Pool, ident: int) -> None:
    await pool.execute("DELETE FROM flow_api.templates WHERE id = $1", ident)
